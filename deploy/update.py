"""Host-side Guardian updater. Python 3.11+, no application imports."""
import errno
import fcntl
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path("/var/lib/guardian")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
SIDECARS = ("-wal", "-shm", "-journal")


class DeploymentError(RuntimeError):
    """Operator-safe diagnostics. Never include data or underlying exception text."""


def sync_path(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def checksum(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def verify_snapshot(path: Path, expected: str | None = None) -> None:
    """Only accept standalone Guardian databases, including older WAL-mode snapshots."""
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        raise DeploymentError("required snapshot missing or unsafe")
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise DeploymentError("snapshot requires journal recovery")
    if expected is not None and checksum(path) != expected:
        raise DeploymentError("database does not match the saved snapshot")
    with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if (db.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                or db.execute("PRAGMA foreign_key_check").fetchone()):
            raise DeploymentError("backup verification failed")
        # An empty or unrelated SQLite file can also pass quick_check.
        tables = {
            "001": ("devices", "device_observations", "probe_results", "collectors"),
            "002": ("network_events", "incidents", "rule_state", "baselines", "hourly_metrics"),
            "003": ("jobs", "agent_runs", "tool_executions"),
            "004": ("device_changes", "device_checks"),
            "005": ("services", "service_devices", "service_checks", "service_changes"),
            "006": ("administrator", "admin_events"),
            "007": (),
        }
        revisions = db.execute("SELECT version_num FROM alembic_version").fetchall()
        if len(revisions) != 1 or revisions[0][0] not in tables:
            raise DeploymentError("unsupported backup revision")
        if revisions[0][0] == "007":
            db.execute("SELECT category FROM devices LIMIT 0")
            db.execute("SELECT category FROM device_changes LIMIT 0")
            db.execute("SELECT linked_at FROM service_devices LIMIT 0")
        for revision, names in tables.items():
            for table in names:
                db.execute(f"SELECT 1 FROM {table} LIMIT 0")
            if revision == revisions[0][0]:
                break


def notify(message: str) -> bool:
    print(message, flush=True)
    url = os.getenv("GUARDIAN_NTFY_URL")
    if not url:
        return False
    try:
        dest = urlsplit(url)
        if (not url.isascii() or not url.isprintable() or " " in url
                or dest.scheme != "https" or not dest.hostname or dest.username is not None
                or "?" in url or "#" in url or dest.port == 0
                or not re.fullmatch(r"/[A-Za-z0-9_-]+", dest.path)):
            raise ValueError("invalid ntfy URL")
        headers = {}
        token = os.getenv("GUARDIAN_NTFY_TOKEN")
        if token:
            if not token.isascii() or not token.isprintable() or " " in token:
                raise ValueError("invalid ntfy token")
            headers["Authorization"] = "Bearer " + token
        with closing(http.client.HTTPSConnection(dest.hostname, dest.port, timeout=8)) as conn:
            conn.request("POST", dest.path, message.encode(), headers)
            if conn.getresponse().status // 100 != 2:
                raise http.client.HTTPException("notification failed")
        return True
    except (ValueError, OSError, http.client.HTTPException):
        print("ntfy notification failed", file=sys.stderr)
        return False


def command(*args: str, image: str = "", timeout: int = 180) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GUARDIAN_", "OPENAI_"))}
    env["GUARDIAN_IMAGE"] = image
    # Compose diagnostics can quote lines from credential files.
    return subprocess.check_output(args, text=True, stderr=subprocess.PIPE,
                                   timeout=timeout, env=env).strip()


def live_clone(project: str) -> tuple[list[str], str]:
    """Identify the exact running clone without reading its credentials or running checkout code."""
    if not re.fullmatch("[a-z0-9][a-z0-9_-]*", project) or project == "guardian-managed":
        raise ValueError("invalid clone project")
    volume = f"{project}_guardian-data"
    containers = []
    for service in ("api", "worker"):
        container = command("docker", "ps", "--quiet", "--no-trunc", "--filter",
                            f"label=com.docker.compose.project={project}", "--filter",
                            f"label=com.docker.compose.service={service}")
        if not re.fullmatch("[a-f0-9]{64}", container):
            raise DeploymentError(f"expected one running clone {service}")
        mounts = json.loads(command("docker", "inspect", "--format", "{{json .Mounts}}", container))
        if not any(m["Destination"] == "/app/data" and m["Type"] == "volume"
                   and m["Name"] == volume for m in mounts):
            raise DeploymentError("unexpected clone data volume")
        if not any(m["Destination"] == "/app/config.yaml" and m["Type"] == "bind"
                   and m["Source"] == "/etc/guardian/live.yaml" and not m["RW"] for m in mounts):
            raise DeploymentError("expected the read-only live configuration")
        names = command("docker", "inspect", "--format",
                        '{{range .Config.Env}}{{println (index (split . "=") 0)}}{{end}}', container)
        if ({"GUARDIAN_ADMIN_TOKEN", "OPENAI_API_KEY"} & set(names.splitlines())
                and os.getenv("GUARDIAN_AGENT_ENV") != "1"):
            raise DeploymentError("set GUARDIAN_AGENT_ENV=1 to preserve credential files")
        containers.append(container)
    if set(volume_users(volume)) != set(containers):
        raise DeploymentError("unexpected clone volume users")
    return containers, volume


def volume_users(volume: str) -> list[str]:
    return command("docker", "ps", "--quiet", "--no-trunc",
                   "--filter", f"volume={volume}").splitlines()


def check_first_install(project: str) -> None:
    """Refuse a second stack before starting a worker or recording a release."""
    if volume_users(f"{project}_guardian-data"):
        raise DeploymentError(
            "Guardian clone volume in use. For a live migration leave the clone running "
            "and start guardian-adopt.service first."
        )
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", 8000))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            raise DeploymentError(
                "127.0.0.1:8000 is in use. Check the port owner and use guardian-adopt.service "
                "if it is a live Guardian clone."
            ) from exc


class Deployment:
    def __init__(self, root: Path, repo: str, mode: str):
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+", repo) or mode not in ("fixture", "live"):
            raise ValueError("invalid repository or mode")
        self.root = root
        self.repo = repo
        self.registry = "ghcr.io/" + repo.lower()
        self.mode = mode
        self.stage = "setup"
        self.available: int | None = None
        self.outcome = "unchanged"
        self.data = root / "data"
        self.file = root / "state.json"
        self.state = json.loads(self.file.read_text()) if self.file.exists() else {
            "mode": mode, "repo": repo, "current": None, "highest": 0,
        }
        if (mode, repo) != (self.state["mode"], self.state["repo"]):
            raise DeploymentError("deployment mode or repository changed")

        # Status is advisory. Never use the check history for deployment decisions.
        self.checks: list[dict] = []
        try:
            previous = json.loads((root / "status" / "status.json").read_text())
            if isinstance(previous, dict) and isinstance(previous.get("checks"), list):
                self.checks = previous["checks"][:20]
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        temp = self.file.with_suffix(".tmp")
        with temp.open("w") as out:
            json.dump(self.state, out)
            out.flush()
            os.fsync(out.fileno())
        temp.replace(self.file)
        sync_path(self.root)
        self.publish_status()

    def publish_status(self) -> None:
        """Only non-sensitive metadata crosses the read-only API mount."""
        directory = self.root / "status"
        if not directory.is_dir():
            return
        try:
            backups = [d.stat().st_mtime for d in self.root.iterdir()
                       if re.fullmatch(r"(backup-[0-9]+|manual-[0-9]+-[0-9]+)", d.name)
                       and (d / f"{self.mode}.sqlite3").is_file()
                       and (not d.name.startswith("manual-") or (d / "release.json").is_file())]
            status = {"run": (self.state["current"] or {}).get("run"),
                      "pending": bool(self.state.get("pending")), "failed": bool(self.state.get("failed")),
                      "last_backup": max(backups, default=None), "recorded": time.time()}
            status["checks"] = self.checks
            temp = directory / "status.tmp"
            temp.write_text(json.dumps(status))
            temp.chmod(0o644)
            temp.replace(directory / "status.json")
        except OSError:
            print("Could not refresh dashboard deployment status", file=sys.stderr)

    def compose(self, release: dict, *args: str, timeout: int = 180) -> str:
        files = ["-f", "compose.yaml"]
        if self.mode == "live":
            files.extend(["-f", "live.yaml"])
            if os.getenv("GUARDIAN_AGENT_ENV") == "1":
                files.extend(["-f", "agent.yaml"])
        return command("docker", "compose", *files, *args, image=release["image"], timeout=timeout)

    def candidate(self) -> dict | None:
        self.stage = "registry"
        digest = command("skopeo", "inspect", "--no-tags", "--format", "{{.Digest}}",
                         f"docker://{self.registry}:stable")
        if not DIGEST.fullmatch(digest):
            raise ValueError("invalid registry digest")
        image = self.registry + "@" + digest
        if image == (self.state["current"] or {}).get("image"):
            self.available = self.state["current"]["run"]
            return None
        if image == self.state.get("failed"):
            self.outcome = "quarantined"
            return None
        identity = f"https://github.com/{self.repo}/.github/workflows/ci.yml@refs/heads/main"
        self.stage = "signature"
        command("cosign", "verify", "--certificate-identity", identity,
                "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com", image)
        self.stage = "download"
        command("docker", "pull", "--platform", "linux/arm64", image, timeout=480)
        self.stage = "metadata"
        info = json.loads(command("docker", "image", "inspect", image))[0]
        labels = info["Config"]["Labels"]
        revision = labels["org.opencontainers.image.revision"]
        run = int(labels["guardian.run"])
        if (info["Architecture"] != "arm64" or info["Os"] != "linux"
                or not re.fullmatch("[a-f0-9]{40}", revision) or run <= self.state["highest"]):
            raise ValueError("wrong platform, invalid revision or replayed release")
        return {"image": image, "revision": revision, "run": run}

    def preflight(self, release: dict) -> None:
        command("docker", "run", "--rm", "--pull=never", "--network", "none", "--read-only",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--tmpfs", "/app/data:uid=10001,gid=10001", release["image"],
                "python", "-m", "guardian.smoke")
        if self.mode == "live":
            if not Path("/etc/guardian/live.yaml").is_file():
                raise DeploymentError("live configuration missing")
            self.compose(release, "run", "--rm", "--no-deps", "migrate", "python", "-c",
                         "from guardian.config import load; c=load(); "
                         "raise SystemExit(c.mode!='live' or str(c.data_dir)!='data')")

    def snapshot(self, target: Path) -> None:
        # SQLite backup includes committed WAL pages even during online backups.
        db = self.data / f"{self.mode}.sqlite3"
        if (db.is_symlink() or self.data.is_symlink()
                or any(Path(str(db) + suffix).is_symlink() for suffix in SIDECARS)):
            raise DeploymentError("unsafe data path")
        target.mkdir(mode=0o700)
        if not db.exists():
            if self.state["current"]:
                raise DeploymentError("active database missing")
            return
        backup = target / db.name
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as src, \
                closing(sqlite3.connect(backup)) as dst:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
        backup.chmod(0o600)
        verify_snapshot(backup)
        # Persist the file and its directory entry before the journal can refer to it.
        sync_path(backup)
        sync_path(target)

    def restore(self, target: Path, expected: str | None = None) -> None:
        db = self.data / f"{self.mode}.sqlite3"
        backup = target / db.name
        if self.data.is_symlink() or target.is_symlink() or not target.is_dir():
            raise DeploymentError("required snapshot missing")
        with tempfile.TemporaryDirectory(dir=self.root) as work:
            temp = Path(work) / db.name
            if self.state["current"] or backup.exists() or backup.is_symlink():
                verify_snapshot(backup, expected)
                shutil.copyfile(backup, temp)
                if expected is not None and checksum(temp) != expected:
                    raise DeploymentError("restored copy does not match the saved snapshot")
                temp.chmod(0o600)
                os.chown(temp, 10001, 10001)
                sync_path(temp)
            # Writers are stopped. Never replay pages from the discarded database.
            for suffix in SIDECARS:
                Path(str(db) + suffix).unlink(missing_ok=True)
            if temp.exists():
                temp.replace(db)
            else:
                db.unlink(missing_ok=True)
            sync_path(self.data)

    def start(self, release: dict) -> None:
        self.compose(release, "run", "--rm", "--no-deps", "migrate")
        since = str(time.time())
        self.compose(release, "up", "-d", "--no-deps", "--force-recreate", "api", "worker")
        deadline = time.monotonic() + 100
        while True:
            try:
                self.compose(release, "exec", "-T", "api", "python", "-m",
                             "guardian.smoke", self.mode, since, str(release["run"]), timeout=15)
                return
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                if time.monotonic() >= deadline:
                    raise DeploymentError("release failed readiness") from None
                time.sleep(4)

    def recover(self) -> None:
        pending = self.state["pending"]
        failed = pending["release"]
        previous = self.state["current"]
        self.compose(failed, "down", "--remove-orphans")
        if "clone" in pending:
            # Preserve any partial import for diagnosis. Never replace the original volume.
            if self.data.exists() and any(self.data.iterdir()):
                quarantine = self.root / f"failed-import-{failed['run']}-{time.time_ns()}"
                self.data.rename(quarantine)
            if not self.data.exists():
                self.data.mkdir(mode=0o700)
            os.chown(self.data, 10001, 10001)
            command("docker", "start", *pending["clone"])
            self.state["needs_adoption"] = True
            self.state.pop("pending")
            self.save()
            notify("Guardian migration failed, original containers restarted")
            return
        if pending["snapshot"]:
            self.restore(self.root / pending["snapshot"], pending.get("sha256"))
        if previous:
            if not (self.data / f"{self.mode}.sqlite3").is_file():
                raise DeploymentError("refusing to restart without previous database")
            self.start(previous)
        self.state.pop("pending")
        if pending.get("manual_restore"):
            self.save()
            notify(f"Guardian backup restored (run {previous['run']})")
            return
        self.state["failed"] = failed["image"]
        self.save()
        outcome = "previous version restored" if previous else "first install stopped"
        notify(f"Guardian {failed['revision'][:12]} failed, {outcome}")

    def rollback(self) -> None:
        """Explicit operator recovery after a release passed its initial health check."""
        previous = self.state.get("previous")
        if "pending" in self.state or not previous:
            raise DeploymentError("no safe manual rollback available")
        command("docker", "image", "inspect", previous["image"])
        expected = self.state.get("backup_sha256")  # Older host updaters saved no checksum.
        verify_snapshot(self.root / self.state["backup"] / f"{self.mode}.sqlite3", expected)
        self.state["pending"] = {"release": self.state["current"], "snapshot": self.state["backup"],
                                 "sha256": expected}
        self.state.update(current=previous, previous=None)
        self.save()
        self.recover()

    def backup_current(self) -> Path:
        current = self.state["current"]
        if "pending" in self.state or not current:
            raise DeploymentError("no stable release to back up")
        target = self.root / f"manual-{current['run']}-{time.time_ns()}"
        self.snapshot(target)
        metadata = {"release": current, "sha256": checksum(target / f"{self.mode}.sqlite3")}
        manifest = target / "release.json"
        manifest.write_text(json.dumps(metadata))
        manifest.chmod(0o600)
        sync_path(manifest)
        sync_path(target)
        sync_path(self.root)
        self.publish_status()
        return target

    def restore_current(self, name: str) -> None:
        current = self.state["current"]
        target = self.root / name
        manifest = target / "release.json"
        if ("pending" in self.state or not current or not re.fullmatch(r"manual-[0-9]+-[0-9]+", name)
                or target.is_symlink() or manifest.is_symlink() or not manifest.is_file()):
            raise DeploymentError("expected a backup of the current release")
        metadata = json.loads(manifest.read_text())
        if metadata["release"] != current or not isinstance(metadata["sha256"], str):
            raise DeploymentError("expected a backup of the current release")
        verify_snapshot(target / f"{self.mode}.sqlite3", metadata["sha256"])
        command("docker", "image", "inspect", current["image"])
        self.state["pending"] = {"release": current, "snapshot": name, "manual_restore": True,
                                 "sha256": metadata["sha256"]}
        self.save()
        self.recover()

    def prepare_adoption_data(self) -> None:
        """A failed first install can leave just the worker's empty lock file."""
        if self.data.is_symlink():
            raise DeploymentError("unsafe data path")
        entries = list(self.data.iterdir())
        if not entries:
            return
        lock = self.data / "live.lock"
        if not self.state.get("failed") or entries != [lock] or not stat.S_ISREG(lock.lstat().st_mode):
            raise DeploymentError("managed data directory must be empty")
        with os.fdopen(os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            info = os.fstat(handle.fileno())
            if info.st_size or info.st_nlink != 1 or not os.path.samestat(info, lock.lstat()):
                raise DeploymentError("unexpected managed worker lock")
            lock.rename(self.root / f"failed-install-{self.state['highest']}-{time.time_ns()}.lock")

    def adopt_live(self, project: str) -> None:
        """One-time cutover. Record recovery instructions before stopping either writer."""
        if self.mode != "live" or self.state["current"] or "pending" in self.state:
            raise DeploymentError("adoption requires an uninitialized live deployment")
        containers, volume = live_clone(project)
        release = self.candidate()
        if not release:
            raise DeploymentError("stable failed an earlier install. Publish a new main run before adoption.")
        self.prepare_adoption_data()
        self.preflight(release)
        # A still-published 3.6 image may pass its smoke test but lack the importer.
        self.compose(release, "run", "--rm", "--no-deps", "migrate", "python", "-c",
                     "from guardian.transfer import import_live")
        if live_clone(project) != (containers, volume) or any(self.data.iterdir()):
            raise DeploymentError("deployment changed during preflight")
        self.state["pending"] = {"release": release, "clone": containers}
        self.save()
        try:
            command("docker", "stop", "--timeout", "30", *containers)
            if volume_users(volume):
                raise DeploymentError("clone volume is still in use")
            command("docker", "run", "--rm", "--pull=never", "--network", "none",
                    "--read-only", "--user", "10001:10001", "--cap-drop", "ALL",
                    "--security-opt", "no-new-privileges",
                    "--mount", f"type=volume,src={volume},dst=/source,readonly,volume-nocopy",
                    "--mount", f"type=bind,src={self.data},dst=/app/data",
                    release["image"], "python", "-m", "guardian.transfer", timeout=600)
            db = self.data / "live.sqlite3"
            if not db.is_file() or db.is_symlink() or not db.stat().st_size:
                raise DeploymentError("imported database missing")
            self.start(release)
        except Exception:
            self.recover()
            raise
        self.state.pop("pending")
        self.state.pop("needs_adoption", None)
        self.state.update(current=release, highest=release["run"], adopted_from=project)
        self.save()
        notify(f"Guardian moved to signed release {release['revision'][:12]} (run {release['run']})")

    def update(self) -> None:
        self.stage, self.available, self.outcome = "setup", None, "unchanged"
        started = time.time()
        reason = None
        try:
            self.install_update()
        except Exception as exc:
            self.outcome = "failed"
            reason = "error"
            if isinstance(exc, subprocess.TimeoutExpired):
                reason = "timeout"
            elif isinstance(exc, subprocess.CalledProcessError):
                diagnostic = str(exc.stderr or "").lower()
                if "lookup " in diagnostic or "no such host" in diagnostic:
                    reason = "dns"
                elif "no signatures found" in diagnostic:
                    reason = "missing_signature"
                elif "timed out" in diagnostic or "timeout" in diagnostic:
                    reason = "timeout"
            raise
        finally:
            self.checks.insert(0, {"started": started, "finished": time.time(),
                                   "stage": self.stage, "outcome": self.outcome,
                                   "available": self.available, "reason": reason})
            del self.checks[20:]
            self.publish_status()

    def install_update(self) -> None:
        if "pending" in self.state:
            self.stage = "recovery"
            self.recover()
            self.outcome = "recovered"
            return
        if self.state.get("needs_adoption"):
            raise DeploymentError("retry the clone migration before enabling updates")
        if not self.state["current"]:
            check_first_install(os.getenv("GUARDIAN_CLONE_PROJECT", "guardian"))
        release = self.candidate()
        if not release:
            return
        self.available = release["run"]
        self.stage = "preflight"
        self.preflight(release)
        previous = self.state["current"]
        if previous:
            if not (self.data / f"{self.mode}.sqlite3").is_file():
                raise DeploymentError("active database missing")
            command("docker", "image", "inspect", previous["image"])
        self.stage = "backup"
        self.state["pending"] = {"release": release, "snapshot": None}
        self.state["highest"] = release["run"]
        self.save()
        try:
            self.compose(release, "down", "--remove-orphans")
            target = self.root / f"backup-{release['run']}"
            self.snapshot(target)
            db = target / f"{self.mode}.sqlite3"
            digest = checksum(db) if db.is_file() else None
            self.state["pending"]["sha256"] = digest
            self.state["pending"]["snapshot"] = target.name
            self.save()
            self.stage = "startup"
            self.start(release)
        except Exception:
            original = self.stage
            self.stage = "recovery"
            self.recover()
            self.stage = original
            raise
        self.stage = "commit"
        del self.state["pending"]
        retired = self.state.get("previous")
        self.state.update(current=release, previous=previous, backup=target.name,
                          backup_sha256=digest, failed=None)
        self.save()
        self.outcome = "installed"
        self.stage = "cleanup"
        notify(f"Guardian deployed {self.repo} {release['revision'][:12]} (run {release['run']})")
        if retired:
            try:
                command("docker", "image", "rm", retired["image"])
            except subprocess.CalledProcessError:
                print("Retired image still in use", file=sys.stderr)
        backups = sorted(self.root.glob("backup-[0-9]*"), key=lambda p: int(p.name[7:]))
        for old in backups[:-3]:
            shutil.rmtree(old)


def main() -> None:
    if sys.argv[1:] == ["--test-notification"]:
        if not notify("Guardian update notification test"):
            raise SystemExit("Check the private ntfy settings.")
        return
    with (ROOT / "update.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        updater = Deployment(ROOT, os.environ["GUARDIAN_REPO"], os.getenv("GUARDIAN_MODE", "fixture"))
        if sys.argv[1:] == ["--backup"]:
            print(updater.backup_current())
        elif len(sys.argv) == 3 and sys.argv[1] == "--restore-backup-and-discard-new-data":
            updater.restore_current(sys.argv[2])
        elif sys.argv[1:] == ["--restore-previous-and-discard-new-data"]:
            updater.rollback()
        elif sys.argv[1:] == ["--adopt-live"]:
            updater.adopt_live(os.getenv("GUARDIAN_CLONE_PROJECT", "guardian"))
        elif len(sys.argv) == 1:
            updater.update()
        else:
            raise ValueError("unknown option")


def cli() -> None:
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - redact errors at the CLI boundary
        notify(f"Guardian update requires attention ({type(exc).__name__}). Check the system journal.")
        # Do not print arbitrary exception text, command arguments or environment values.
        if isinstance(exc, DeploymentError):
            print(exc, file=sys.stderr)
        elif isinstance(exc, subprocess.CalledProcessError):
            print(f"Deployment command exited with status {exc.returncode}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    cli()
