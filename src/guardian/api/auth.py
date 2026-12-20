import hashlib
import os
import secrets
import threading
import time
from collections import deque

from fastapi import HTTPException, Request, Response
from sqlalchemy import Engine, text

TTL = 8 * 3600


def derive(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=64*1024**2)


def secure(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-guardian-https") == "1"


def cookie(request: Request) -> str:
    return "__Host-guardian" if secure(request) else "guardian_local"


def same_origin(request: Request) -> None:
    expected = f"{request.url.scheme}://{request.headers['host']}"
    if (request.headers.get("origin") != expected
            or request.headers.get("x-guardian-action") != "dashboard"):
        raise HTTPException(403, "invalid_origin")


class Sessions:
    """One API process. Restart invalidates all sessions, including after restore."""
    def __init__(self, engine: Engine):
        self.engine = engine
        self.sessions: dict[str, tuple[float, bytes]] = {}
        self.lock = threading.RLock()
        self.attempts: deque[float] = deque()

    def throttle(self) -> None:
        # Bound both password work and concurrent memory use under the same lock.
        now = time.monotonic()
        while self.attempts and self.attempts[0] <= now-60:
            self.attempts.popleft()
        if len(self.attempts) >= 8:
            raise HTTPException(429, "try_again_later")
        self.attempts.append(now)

    def signed_in(self, request: Request) -> bool:
        key = request.cookies.get(cookie(request), "")
        if not key:
            return False
        with self.lock:
            session = self.sessions.get(key)
            if not session or session[0] <= time.monotonic():
                self.sessions.pop(key, None)
                return False
            with self.engine.connect() as db:
                return bool(session[1] == db.scalar(text("SELECT salt FROM administrator WHERE id=1")))

    def start(self, request: Request, response: Response, salt: bytes) -> None:
        self.sessions.pop(request.cookies.get(cookie(request), ""), None)
        while len(self.sessions) >= 16:
            del self.sessions[next(iter(self.sessions))]
        session = secrets.token_urlsafe(32)
        self.sessions[session] = (time.monotonic()+TTL, salt)
        response.set_cookie(cookie(request), session, max_age=TTL, httponly=True,
                            secure=secure(request), samesite="strict")
        response.headers["Cache-Control"] = "no-store"


def signed_in(request: Request) -> bool:
    return bool(request.app.state.sessions.signed_in(request))


def admin_token() -> str:
    token = os.getenv("GUARDIAN_ADMIN_TOKEN", "")
    return token if len(token) >= 32 and token.isascii() else ""


def authorize(request: Request, token: str) -> None:
    if signed_in(request):
        same_origin(request)
        return
    if not token:
        raise HTTPException(403, "management_disabled")
    supplied = request.headers.get("authorization", "").encode()
    if not secrets.compare_digest(supplied, f"Bearer {token}".encode()):
        raise HTTPException(401, "unauthorized")
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.headers['host']}":
        raise HTTPException(403, "invalid_origin")


def require_read(request: Request, response: Response) -> None:
    """All dashboard reads require an owner session, including on loopback."""
    response.headers["Cache-Control"] = "no-store"
    if request.method not in {"GET", "HEAD"}:
        # Write handlers check the session and origin or a legacy API credential.
        return
    if request.url.path in {"/healthz", "/readyz", "/releasez", "/api/v1/admin/session"}:
        return
    if not signed_in(request):
        raise HTTPException(401, "login_required")
