"""Host-side Guardian updater. Python 3.11+, no application imports."""
import errno
import fcntl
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
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path("/var/lib/guardian")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")


def notify(message: str) -> None:
    print(message, flush=True)
    url = os.getenv("GUARDIAN_NTFY_URL")
    if not url:
        return
    try:
        dest = urlsplit(url)
        if (dest.scheme != "https" or not dest.hostname or dest.username
                or not re.fullmatch(r"/[A-Za-z0-9_-]+", dest.path)):
            raise ValueError("invalid ntfy URL")
        headers = {}
        token = os.getenv("GUARDIAN_NTFY_TOKEN")
        if token:
            headers["Authorization"] = "Bearer " + token
        with closing(http.client.HTTPSConnection(dest.hostname, dest.port, timeout=8)) as conn:
            conn.request("POST", dest.path, message.encode(), headers)
            if conn.getresponse().status // 100 != 2:
                raise http.client.HTTPException("notification failed")
    except (ValueError, OSError, http.client.HTTPException):
        print("ntfy notification failed", file=sys.stderr)


def command(*args: str, image: str = "", timeout: int = 180) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GUARDIAN_")}
    env["GUARDIAN_IMAGE"] = image
    return subprocess.check_output(args, text=True, timeout=timeout, env=env).strip()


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
            raise RuntimeError(f"expected one running clone {service}")
        mounts = json.loads(command("docker", "inspect", "--format", "{{json .Mounts}}", container))
        if not any(m["Destination"] == "/app/data" and m["Type"] == "volume"
                   and m["Name"] == volume for m in mounts):
            raise RuntimeError("unexpected clone data volume")
        if not any(m["Destination"] == "/app/config.yaml" and m["Type"] == "bind"
                   and m["Source"] == "/etc/guardian/live.yaml" and not m["RW"] for m in mounts):
            raise RuntimeError("expected the read-only live configuration")
        names = command("docker", "inspect", "--format",
                        '{{range .Config.Env}}{{println (index (split . "=") 0)}}{{end}}', container)
        if ({"GUARDIAN_ADMIN_TOKEN", "OPENAI_API_KEY"} & set(names.splitlines())
                and os.getenv("GUARDIAN_AGENT_ENV") != "1"):
            raise RuntimeError("set GUARDIAN_AGENT_ENV=1 to preserve credential files")
        containers.append(container)
    if set(volume_users(volume)) != set(containers):
        raise RuntimeError("unexpected clone volume users")
    return containers, volume


def volume_users(volume: str) -> list[str]:
    return command("docker", "ps", "--quiet", "--no-trunc",
                   "--filter", f"volume={volume}").splitlines()


def check_first_install(project: str) -> None:
    """Refuse a second stack before starting a worker or recording a release."""
    if volume_users(f"{project}_guardian-data"):
        raise RuntimeError(
            "Guardian clone volume in use. For a live migration leave the clone running "
            "and start guardian-adopt.service first."
        )
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", 8000))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            raise RuntimeError(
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
        self.data = root / "data"
        self.file = root / "state.json"
        self.state = json.loads(self.file.read_text()) if self.file.exists() else {
            "mode": mode, "repo": repo, "current": None, "highest": 0,
        }
        if (mode, repo) != (self.state["mode"], self.state["repo"]):
            raise RuntimeError("deployment mode or repository changed")

    def save(self) -> None:
        temp = self.file.with_suffix(".tmp")
        with temp.open("w") as out:
            json.dump(self.state, out)
            out.flush()
            os.fsync(out.fileno())
        temp.replace(self.file)
        fd = os.open(self.root, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def compose(self, release: dict, *args: str, timeout: int = 180) -> str:
        files = ["-f", "compose.yaml"]
        if self.mode == "live":
            files.extend(["-f", "live.yaml"])
            if os.getenv("GUARDIAN_AGENT_ENV") == "1":
                files.extend(["-f", "agent.yaml"])
        return command("docker", "compose", *files, *args, image=release["image"], timeout=timeout)

    def candidate(self) -> dict | None:
        digest = command("skopeo", "inspect", "--no-tags", "--format", "{{.Digest}}",
                         f"docker://{self.registry}:stable")
        if not DIGEST.fullmatch(digest):
            raise ValueError("invalid registry digest")
        image = self.registry + "@" + digest
        if image == (self.state["current"] or {}).get("image") or image == self.state.get("failed"):
            return None
        identity = f"https://github.com/{self.repo}/.github/workflows/ci.yml@refs/heads/main"
        command("cosign", "verify", "--certificate-identity", identity,
                "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com", image)
        command("docker", "pull", "--platform", "linux/arm64", image, timeout=480)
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
                raise RuntimeError("live configuration missing")
            self.compose(release, "run", "--rm", "--no-deps", "migrate", "python", "-c",
                         "from guardian.config import load; c=load(); "
                         "raise SystemExit(c.mode!='live' or str(c.data_dir)!='data')")

    def snapshot(self, target: Path) -> None:
        # All writers have stopped. Save a consistent SQLite copy, including WAL pages.
        target.mkdir(mode=0o700)
        db = self.data / f"{self.mode}.sqlite3"
        if db.is_symlink() or self.data.is_symlink():
            raise RuntimeError("unsafe data path")
        if not db.exists():
            if self.state["current"]:
                raise RuntimeError("active database missing")
            return
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as src, \
                closing(sqlite3.connect(target / db.name)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise RuntimeError("backup verification failed")

    def restore(self, target: Path) -> None:
        db = self.data / f"{self.mode}.sqlite3"
        backup = target / db.name
        if not target.is_dir() or (self.state["current"] and not backup.is_file()):
            raise RuntimeError("required snapshot missing")
        temp = self.root / "restore.tmp"
        if backup.exists():
            with closing(sqlite3.connect(f"file:{backup}?mode=ro", uri=True)) as check:
                if check.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise RuntimeError("damaged backup")
            shutil.copyfile(backup, temp)
            os.chown(temp, 10001, 10001)
        # Never reuse WAL, SHM or journal pages from a different schema.
        for suffix in ("-wal", "-shm", "-journal"):
            Path(str(db) + suffix).unlink(missing_ok=True)
        if backup.exists():
            temp.replace(db)
        else:
            db.unlink(missing_ok=True)

    def start(self, release: dict) -> None:
        self.compose(release, "run", "--rm", "--no-deps", "migrate")
        since = str(time.time())
        self.compose(release, "up", "-d", "--no-deps", "--force-recreate", "api", "worker")
        deadline = time.monotonic() + 100
        while True:
            try:
                self.compose(release, "exec", "-T", "api", "python", "-m",
                             "guardian.smoke", self.mode, since, timeout=15)
                return
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                if time.monotonic() >= deadline:
                    raise RuntimeError("release failed readiness") from None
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
            self.restore(self.root / pending["snapshot"])
        if previous:
            if not (self.data / f"{self.mode}.sqlite3").is_file():
                raise RuntimeError("refusing to restart without previous database")
            self.start(previous)
        self.state.pop("pending")
        self.state["failed"] = failed["image"]
        self.save()
        outcome = "previous version restored" if previous else "first install stopped"
        notify(f"Guardian {failed['revision'][:12]} failed, {outcome}")

    def rollback(self) -> None:
        """Explicit operator recovery after a release passed its initial health check."""
        previous = self.state.get("previous")
        if "pending" in self.state or not previous:
            raise RuntimeError("no safe manual rollback available")
        command("docker", "image", "inspect", previous["image"])
        if not (self.root / self.state["backup"] / f"{self.mode}.sqlite3").is_file():
            raise RuntimeError("rollback snapshot missing")
        self.state["pending"] = {"release": self.state["current"], "snapshot": self.state["backup"]}
        self.state.update(current=previous, previous=None)
        self.save()
        self.recover()

    def prepare_adoption_data(self) -> None:
        """A failed first install can leave just the worker's empty lock file."""
        if self.data.is_symlink():
            raise RuntimeError("unsafe data path")
        entries = list(self.data.iterdir())
        if not entries:
            return
        lock = self.data / "live.lock"
        if not self.state.get("failed") or entries != [lock] or not stat.S_ISREG(lock.lstat().st_mode):
            raise RuntimeError("managed data directory must be empty")
        with os.fdopen(os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            info = os.fstat(handle.fileno())
            if info.st_size or info.st_nlink != 1 or not os.path.samestat(info, lock.lstat()):
                raise RuntimeError("unexpected managed worker lock")
            lock.rename(self.root / f"failed-install-{self.state['highest']}-{time.time_ns()}.lock")

    def adopt_live(self, project: str) -> None:
        """One-time cutover. Record recovery instructions before stopping either writer."""
        if self.mode != "live" or self.state["current"] or "pending" in self.state:
            raise RuntimeError("adoption requires an uninitialized live deployment")
        containers, volume = live_clone(project)
        release = self.candidate()
        if not release:
            raise RuntimeError("stable failed an earlier install. Publish a new main run before adoption.")
        self.prepare_adoption_data()
        self.preflight(release)
        # A still-published 3.6 image may pass its smoke test but lack the importer.
        self.compose(release, "run", "--rm", "--no-deps", "migrate", "python", "-c",
                     "from guardian.transfer import import_live")
        if live_clone(project) != (containers, volume) or any(self.data.iterdir()):
            raise RuntimeError("deployment changed during preflight")
        self.state["pending"] = {"release": release, "clone": containers}
        self.save()
        try:
            command("docker", "stop", "--timeout", "30", *containers)
            if volume_users(volume):
                raise RuntimeError("clone volume is still in use")
            command("docker", "run", "--rm", "--pull=never", "--network", "none",
                    "--read-only", "--user", "10001:10001", "--cap-drop", "ALL",
                    "--security-opt", "no-new-privileges",
                    "--mount", f"type=volume,src={volume},dst=/source,readonly,volume-nocopy",
                    "--mount", f"type=bind,src={self.data},dst=/app/data",
                    release["image"], "python", "-m", "guardian.transfer", timeout=600)
            db = self.data / "live.sqlite3"
            if not db.is_file() or db.is_symlink() or not db.stat().st_size:
                raise RuntimeError("imported database missing")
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
        if "pending" in self.state:
            self.recover()
            return
        if self.state.get("needs_adoption"):
            raise RuntimeError("retry the clone migration before enabling updates")
        if not self.state["current"]:
            check_first_install(os.getenv("GUARDIAN_CLONE_PROJECT", "guardian"))
        release = self.candidate()
        if not release:
            return
        self.preflight(release)
        previous = self.state["current"]
        if previous:
            if not (self.data / f"{self.mode}.sqlite3").is_file():
                raise RuntimeError("active database missing")
            command("docker", "image", "inspect", previous["image"])
        self.state["pending"] = {"release": release, "snapshot": None}
        self.state["highest"] = release["run"]
        self.save()
        try:
            self.compose(release, "down", "--remove-orphans")
            target = self.root / f"backup-{release['run']}"
            self.snapshot(target)
            self.state["pending"]["snapshot"] = target.name
            self.save()
            self.start(release)
        except Exception:
            self.recover()
            raise
        del self.state["pending"]
        retired = self.state.get("previous")
        self.state.update(current=release, previous=previous, backup=target.name, failed=None)
        self.save()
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
    with (ROOT / "update.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        updater = Deployment(ROOT, os.environ["GUARDIAN_REPO"], os.getenv("GUARDIAN_MODE", "fixture"))
        if sys.argv[1:] == ["--restore-previous-and-discard-new-data"]:
            updater.rollback()
        elif sys.argv[1:] == ["--adopt-live"]:
            updater.adopt_live(os.getenv("GUARDIAN_CLONE_PROJECT", "guardian"))
        elif len(sys.argv) == 1:
            updater.update()
        else:
            raise ValueError("unknown option")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        notify(f"Guardian update requires attention ({type(exc).__name__}). Check the system journal.")
        raise
