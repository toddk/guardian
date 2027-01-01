"""Owner-only settings and local enrollment."""
import hashlib
import json
import secrets
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Engine, text

from guardian.adapters import REGISTRY, Descriptor
from guardian.adapters.runtime import forget
from guardian.api.auth import Sessions, cookie, derive, same_origin, signed_in
from guardian.config import Settings
from guardian.preferences import GENERAL, LIVE, apply, audit, network, options, stored

Password = Annotated[str, Field(min_length=15, max_length=128, repr=False)]


class Access(BaseModel):
    enrolled: bool
    signed_in: bool


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    password: Password


class Enrollment(Login):
    code: str = Field(min_length=1, max_length=256, repr=False)


class Rotate(Login):
    replacement: Password


class Update(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    changes: dict[str, str | int | float | bool | list[str]]
    password: str = Field(default="", max_length=128, repr=False)
    authorize_integrations: bool = False
    authorize_network: bool = False
    authorize_cloud: bool = False
    authorize_ollama: bool = False
    authorize_muse: bool = False
    confirm_expiry: bool = False


class Event(BaseModel):
    occurred: datetime
    action: str
    fields: list[str]


class UpdateCheck(BaseModel):
    started: datetime
    finished: datetime
    available: int | None
    outcome: Literal["installed", "unchanged", "failed", "quarantined", "recovered"]
    stage: Literal["setup", "registry", "signature", "download", "metadata", "preflight",
                   "backup", "startup", "recovery", "commit", "cleanup"]
    reason: Literal["error", "dns", "timeout", "missing_signature"] | None


class Deployment(BaseModel):
    checks: list[UpdateCheck] = Field(default_factory=list, max_length=20)
    run: int | None
    pending: bool
    failed: bool
    last_backup: datetime | None
    recorded: datetime


class Panel(BaseModel):
    integrations: list[Descriptor]
    revision: int
    values: dict[str, Any]
    gateway: str | None
    resolver: str | None
    interface: str | None
    used_bytes: int
    free_bytes: int
    deployment: Deployment | None
    events: list[Event]


def deployment(path: Path = Path("/run/guardian/status.json")) -> Deployment | None:
    try:
        return Deployment.model_validate_json(path.read_bytes())
    except (OSError, ValidationError):
        return None


def verify(password: str, salt: bytes | None, verifier: bytes | None) -> None:
    if not salt or not verifier or not secrets.compare_digest(derive(password, salt), verifier):
        raise HTTPException(401, "invalid_credentials")


def register_admin(app: FastAPI, store: Engine, base: Settings, token: str) -> None:
    sessions = Sessions(store)
    app.state.sessions = sessions

    def authenticate(request: Request, response: Response, data: Login) -> None:
        same_origin(request)
        with sessions.lock:
            sessions.throttle()
            with store.connect() as db:
                account = db.execute(text("SELECT * FROM administrator WHERE id=1")).one()
            previous = account.salt
            salt = previous
            if isinstance(data, Enrollment):
                owner = (not previous and token and
                         secrets.compare_digest(data.code.encode(), token.encode()))
                proof = hashlib.sha256(data.code.encode()).digest()
                if not owner and not (account.proof and account.expires > time.time()
                                      and secrets.compare_digest(proof, account.proof)):
                    raise HTTPException(401, "invalid_credentials")
                password = data.password
                action = "recovered" if previous else "enrolled"
            else:
                verify(data.password, previous, account.verifier)
                password = data.replacement if isinstance(data, Rotate) else ""
                action = "password_changed" if password else "login"
            if password:
                if not password.strip() or (token and secrets.compare_digest(
                        password.encode(), token.encode())) or (
                        isinstance(data, Enrollment) and password == data.code):
                    raise HTTPException(422, "choose_a_different_password")
                salt = secrets.token_bytes(16)
                verifier = derive(password, salt)
            with store.begin() as db:
                db.exec_driver_sql("BEGIN IMMEDIATE")
                current = db.execute(text("SELECT salt,proof FROM administrator WHERE id=1")).one()
                if current.salt != previous or current.proof != account.proof:
                    raise HTTPException(409, "credentials_changed")
                if password:
                    db.execute(text("""
                        UPDATE administrator SET salt=:salt,verifier=:verifier,
                            proof=NULL,expires=NULL WHERE id=1
                    """), {"salt": salt, "verifier": verifier})
                audit(db, action)
            if password:
                sessions.sessions.clear()
            sessions.start(request, response, salt)

    @app.get("/api/v1/admin/session")
    def session(request: Request) -> Access:
        with store.connect() as db:
            enrolled = bool(db.scalar(text("SELECT verifier IS NOT NULL FROM administrator WHERE id=1")))
        return Access(enrolled=enrolled, signed_in=signed_in(request))

    @app.get("/api/v1/admin/verify", status_code=204)
    def verify_session() -> None:
        """The global read guard checks the session before Caddy receives 204."""

    @app.post("/api/v1/admin/enroll", status_code=204)
    def enroll(request: Request, response: Response, data: Enrollment) -> None:
        authenticate(request, response, data)

    @app.post("/api/v1/admin/login", status_code=204)
    def login(request: Request, response: Response, data: Login) -> None:
        authenticate(request, response, data)

    @app.post("/api/v1/admin/password", status_code=204)
    def password(request: Request, response: Response, data: Rotate) -> None:
        if not signed_in(request):
            raise HTTPException(401, "login_required")
        authenticate(request, response, data)

    @app.post("/api/v1/admin/logout", status_code=204)
    def logout(request: Request, response: Response) -> None:
        same_origin(request)
        with sessions.lock:
            if sessions.sessions.pop(request.cookies.get(cookie(request), ""), None):
                with store.begin() as db:
                    audit(db, "logout")
        response.delete_cookie(cookie(request), secure=cookie(request).startswith("__Host-"),
                               httponly=True, samesite="strict")

    @app.get("/api/v1/admin/settings")
    def settings(request: Request, response: Response) -> Panel:
        if not signed_in(request):
            raise HTTPException(401, "login_required")
        response.headers["Cache-Control"] = "no-store"
        with store.connect() as db:
            row = db.execute(text("SELECT revision,overrides FROM administrator WHERE id=1")).one()
            config = apply(base, stored(base, row.overrides))
            size = db.execute(text("PRAGMA page_size")).scalar_one()
            pages = db.execute(text("PRAGMA page_count")).scalar_one()
            events = [Event(occurred=e.occurred, action=e.action, fields=json.loads(e.fields))
                      for e in db.execute(text("SELECT * FROM admin_events ORDER BY id DESC LIMIT 20"))]
        return Panel(integrations=[adapter.descriptor for adapter in REGISTRY.values()],
                     revision=row.revision, values=options(config), events=events,
                     gateway=str(config.live.gateway) if config.live else None,
                     resolver=str(config.live.resolver) if config.live else None,
                     interface=config.live.interface if config.live else None,
                     used_bytes=size*pages, free_bytes=shutil.disk_usage(
                         Path(store.url.database or ".").parent).free, deployment=deployment())

    @app.post("/api/v1/admin/settings", status_code=204)
    def update(request: Request, data: Update) -> None:
        same_origin(request)
        with sessions.lock:
            if not signed_in(request):
                raise HTTPException(401, "login_required")
            with store.connect() as db:
                row = db.execute(text("SELECT * FROM administrator WHERE id=1")).one()
            if data.revision != row.revision:
                raise HTTPException(409, "settings_changed")
            previous = stored(base, row.overrides)
            before = options(apply(base, previous))
            try:
                config = apply(base, {**previous, **data.changes})
            except (ValueError, TypeError, OSError):
                raise HTTPException(422, "invalid_settings") from None
            after = options(config)
            changed = {k for k in before if after[k] != before[k]}
            if not changed:
                return
            if changed - set(GENERAL):
                sessions.throttle()
                verify(data.password, row.salt, row.verifier)
            if set(after["integrations"]) - set(before["integrations"]) and not data.authorize_integrations:
                raise HTTPException(403, "confirm_integrations")
            if (config.live and changed.intersection((*LIVE, "agent_active_probes"))
                    and not data.authorize_network):
                raise HTTPException(403, "confirm_network")
            if (config.agent_provider == "ollama"
                    and any(k.startswith(("agent_", "ollama_")) for k in changed)
                    and not data.authorize_ollama):
                raise HTTPException(403, "confirm_ollama")
            if (config.agent_provider == "muse"
                    and any(k.startswith(("agent_", "muse_")) for k in changed)
                    and not data.authorize_muse):
                raise HTTPException(403, "confirm_muse")
            if (config.agent_provider == "openai" and any(k.startswith("agent_") for k in changed)
                    and not data.authorize_cloud):
                raise HTTPException(403, "confirm_cloud")
            if (any(k.endswith("_days") and after[k] < before[k] for k in changed)
                    and not data.confirm_expiry):
                raise HTTPException(403, "confirm_expiry")
            defaults = options(base)
            overrides = {k: v for k, v in after.items() if defaults[k] != v}
            if config.agent_provider == "ollama":
                # Pin the destination even when it happens to match a YAML default.
                overrides.update(agent_provider="ollama", ollama_host=config.ollama_host,
                                 ollama_model=config.ollama_model)
            if config.agent_provider == "muse":
                overrides.update(agent_provider="muse", muse_host=config.muse_host,
                                 muse_model=config.muse_model)
            if config.live and config.live.restriction_control:
                overrides.update(allowed_hosts=after["allowed_hosts"])
            overrides["_network"] = network(base)
            with store.begin() as db:
                revision = db.scalar(text("""
                    UPDATE administrator SET overrides=:raw,revision=revision+1
                    WHERE id=1 AND revision=:revision AND salt=:salt RETURNING revision
                """), {"revision": data.revision, "raw": json.dumps(overrides), "salt": row.salt})
                if revision is None:
                    raise HTTPException(409, "settings_changed")
                if changed.intersection({"agent_provider", "ollama_host", "ollama_model",
                                         "muse_host", "muse_model"}):
                    db.execute(text("""
                        UPDATE jobs SET status='cancelled'
                        WHERE provider IN ('ollama','muse') AND status IN ('queued','deferred')
                    """))
                for key in set(after["integrations"]) ^ set(before["integrations"]):
                    forget(db, key)
                audit(db, "settings_changed", sorted(changed))
