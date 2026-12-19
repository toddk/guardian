import errno
import fcntl
import json
import sqlite3
from contextlib import closing
from unittest.mock import MagicMock, Mock

import pytest
from alembic import command
from alembic.config import Config

from deploy import update
from guardian.storage import database
from guardian.transfer import import_live

IDS = ["a" * 64, "b" * 64]
VOLUME = "guardian_guardian-data"
RELEASE = {"image": "registry/repo@sha256:" + "c"*64, "revision": "d"*40, "run": 44}


@pytest.fixture
def source(tmp_path):
    directory = tmp_path / "volume"
    directory.mkdir()
    engine = database(directory / "live.sqlite3")
    config = Config("alembic.ini")
    config.attributes["engine"] = engine
    command.upgrade(config, "head")
    engine.dispose()
    return directory


def test_wal_import_keeps_history_and_original(source, tmp_path):
    destination = tmp_path / "managed"
    destination.mkdir()
    with closing(sqlite3.connect(source / "live.sqlite3")) as db:
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("""
            INSERT INTO devices(display_name,first_seen,last_seen,interface,mac,label,monitored)
            VALUES('Bike',1,2,'demo0','02:00:00:00:00:ab','Gym',1)
        """)
        db.execute("INSERT INTO device_checks VALUES(1,1,3,'192.0.2.1','ok',NULL)")
        db.commit()
        assert (source / "live.sqlite3-wal").stat().st_size
        before = {file.name: file.read_bytes() for file in source.iterdir()}
        import_live(source, destination)
        assert before == {file.name: file.read_bytes() for file in source.iterdir()}
    with closing(sqlite3.connect(destination / "live.sqlite3")) as result:
        assert result.execute("SELECT label,monitored FROM devices").fetchall() == [("Gym", 1)]
        assert result.execute("SELECT status FROM device_checks").fetchall() == [("ok",)]
        assert result.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    with pytest.raises(RuntimeError, match="empty"):
        import_live(source, destination)


@pytest.mark.parametrize("invalid", ["missing", "corrupt", "link", "other", "version"])
def test_invalid_database_never_installed(invalid, source, tmp_path):
    target = tmp_path / "managed"
    target.mkdir()
    path = source / "live.sqlite3"
    if invalid == "version":
        with closing(sqlite3.connect(path)) as db:
            db.execute("UPDATE alembic_version SET version_num='future'")
            db.commit()
    else:
        path.unlink()
        if invalid == "corrupt":
            path.write_bytes(b"broken")
        if invalid == "link":
            path.symlink_to(tmp_path / "elsewhere")
        if invalid == "other":
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE unrelated(id INTEGER)")
    with pytest.raises((OSError, RuntimeError, sqlite3.Error)):
        import_live(source, target)
    assert not list(target.iterdir())


@pytest.fixture
def host(tmp_path, source, monkeypatch):
    root = tmp_path / "host"
    root.mkdir()
    deploy = update.Deployment(root, "owner/repo", "live")
    deploy.data.mkdir()
    monkeypatch.setattr(update, "notify", Mock())
    monkeypatch.setattr(update.os, "chown", Mock())
    monkeypatch.setattr(update.Deployment, "candidate", Mock(return_value=RELEASE))
    monkeypatch.setattr(update.Deployment, "preflight", Mock())
    monkeypatch.setattr(update.Deployment, "start", Mock())
    monkeypatch.setattr(update.Deployment, "compose", Mock())
    monkeypatch.setattr(update, "live_clone", Mock(return_value=(IDS, VOLUME)))
    monkeypatch.setattr(update, "volume_users", Mock(return_value=[]))

    def docker(*args, **kwargs):
        if args[1] == "stop":
            assert json.loads(deploy.file.read_text())["pending"]["clone"] == IDS
        if args[1] == "run":
            assert f"type=volume,src={VOLUME},dst=/source,readonly,volume-nocopy" in args
            assert args[-4:] == (RELEASE["image"], "python", "-m", "guardian.transfer")
            assert "none" in args and "10001:10001" in args
            import_live(source, deploy.data)
        return ""

    monkeypatch.setattr(update, "command", Mock(side_effect=docker))
    return deploy


def test_update_refuses_running_clone_before_recording_release(host, monkeypatch):
    monkeypatch.setenv("GUARDIAN_CLONE_PROJECT", "pi")
    update.volume_users.return_value = IDS
    with pytest.raises(RuntimeError, match="guardian-adopt.service"):
        host.update()
    update.volume_users.assert_called_once_with("pi_guardian-data")
    host.candidate.assert_not_called()
    host.compose.assert_not_called()
    assert not host.file.exists()
    # The same signed release is still eligible for the correct service.
    update.volume_users.return_value = []
    host.adopt_live("pi")
    assert host.state["current"] == RELEASE


def test_first_install_checks_loopback_before_deploying(host, monkeypatch):
    probe = MagicMock()
    monkeypatch.setattr(update.socket, "socket", Mock(return_value=probe))
    bind = probe.__enter__.return_value.bind
    bind.side_effect = OSError(errno.EADDRINUSE, "busy")
    with pytest.raises(RuntimeError, match="127.0.0.1:8000"):
        host.update()
    bind.assert_called_once_with(("127.0.0.1", 8000))
    host.candidate.assert_not_called()
    assert not host.file.exists()
    bind.side_effect = None
    host.update()
    assert host.state["current"] == RELEASE


def test_adopt_after_older_updater_failed_first_install(host):
    failed = dict(RELEASE, image="old-image", run=43)
    (host.root / "backup-43").mkdir()
    host.state.update(highest=43, pending={"release": failed, "snapshot": "backup-43"})
    (host.data / "live.sqlite3").touch()
    lock = host.data / "live.lock"
    lock.touch()
    host.recover()
    host = update.Deployment(host.root, host.repo, host.mode)
    assert host.state["highest"] == 43 and host.state["failed"] == "old-image"
    host.candidate.side_effect = [None, RELEASE]
    with pytest.raises(RuntimeError, match="new main run"):
        host.adopt_live("guardian")
    update.command.assert_not_called()
    assert lock.exists()
    host.adopt_live("guardian")
    assert host.state["current"] == RELEASE and host.state["highest"] == 44
    assert len(list(host.root.glob("failed-install-43-*.lock"))) == 1
    assert (host.data / "live.sqlite3").is_file()


@pytest.mark.parametrize("case", ["unknown", "busy", "content", "database", "symlink"])
def test_adoption_preserves_unexpected_data_and_active_locks(host, case):
    lock = host.data / "live.lock"
    if case != "unknown":
        host.state.update(failed="old-image", highest=43)
    if case == "symlink":
        lock.symlink_to(host.root / "other")
        (host.root / "other").touch()
    if case == "database":
        (host.data / "live.sqlite3").touch()
    with lock.open("a") as worker:
        if case == "busy":
            fcntl.flock(worker, fcntl.LOCK_EX)
        if case == "content":
            worker.write("keep")
            worker.flush()
        before = {p: p.read_bytes() for p in host.data.iterdir()}
        with pytest.raises((RuntimeError, BlockingIOError)):
            host.adopt_live("guardian")
        assert before == {p: p.read_bytes() for p in host.data.iterdir()}
    update.command.assert_not_called()
    host.compose.assert_not_called()


def test_successful_cutover(host):
    host.adopt_live("guardian")
    state = json.loads(host.file.read_text())
    assert state["current"] == RELEASE and state["highest"] == 44
    assert state["adopted_from"] == "guardian" and "pending" not in state
    assert (host.data / "live.sqlite3").is_file()
    host.start.assert_called_once_with(RELEASE)
    with pytest.raises(RuntimeError, match="uninitialized"):
        host.adopt_live("guardian")


@pytest.mark.parametrize("case", ["signature", "preflight", "changed", "occupied", "fixture"])
def test_cutover_refusal_leaves_clone_running(case, host):
    if case == "signature":
        host.candidate.side_effect = ValueError("invalid signature")
    elif case == "preflight":
        host.preflight.side_effect = RuntimeError("preflight")
    elif case == "changed":
        update.live_clone.side_effect = [(IDS, VOLUME), (["other"], VOLUME)]
    elif case == "fixture":
        host.mode = "fixture"
    else:
        (host.data / "live.sqlite3").touch()
    with pytest.raises((RuntimeError, ValueError)):
        host.adopt_live("guardian")
    update.command.assert_not_called()
    assert not host.file.exists()


@pytest.mark.parametrize("interrupted", [False, True])
def test_adoption_recovery_restarts_clone_and_blocks_empty_install(interrupted, host):
    host.start.side_effect = KeyboardInterrupt if interrupted else RuntimeError("unhealthy")
    with pytest.raises(KeyboardInterrupt if interrupted else RuntimeError):
        host.adopt_live("guardian")
    if interrupted:
        host = update.Deployment(host.root, host.repo, host.mode)
        host.update()
    update.command.assert_called_with("docker", "start", *IDS)
    assert not list(host.data.iterdir())
    assert len(list(host.root.glob("failed-import-44-*/live.sqlite3"))) == 1
    assert "pending" not in host.state and host.state["current"] is None
    with pytest.raises(RuntimeError, match="retry"):
        host.update()
    host.candidate.assert_called_once()


def test_repeated_failed_attempts_keep_both_copies(host):
    host.start.side_effect = RuntimeError("unhealthy")
    for _ in range(2):
        with pytest.raises(RuntimeError, match="unhealthy"):
            host.adopt_live("guardian")
    assert len(list(host.root.glob("failed-import-44-*/live.sqlite3"))) == 2
    assert "pending" not in host.state
    update.command.assert_called_with("docker", "start", *IDS)


def test_clone_identity_mounts_and_credentials(monkeypatch):
    mounts = [{"Destination": "/app/config.yaml", "Source": "/etc/guardian/live.yaml",
               "Type": "bind", "RW": False},
              {"Destination": "/app/data", "Type": "volume", "Name": VOLUME}]
    runner = Mock()
    monkeypatch.setattr(update, "command", runner)
    monkeypatch.delenv("GUARDIAN_AGENT_ENV", raising=False)
    runner.side_effect = [IDS[0], json.dumps(mounts), "GUARDIAN_ADMIN_TOKEN"]
    with pytest.raises(RuntimeError, match="GUARDIAN_AGENT_ENV"):
        update.live_clone("guardian")
    monkeypatch.setenv("GUARDIAN_AGENT_ENV", "1")
    answers = [IDS[0], json.dumps(mounts), "GUARDIAN_ADMIN_TOKEN", IDS[1], json.dumps(mounts), ""]
    runner.side_effect = answers + ["\n".join(IDS)]
    assert update.live_clone("guardian") == (IDS, VOLUME)
    runner.side_effect = answers + ["\n".join([*IDS, "foreign"])]
    with pytest.raises(RuntimeError, match="volume users"):
        update.live_clone("guardian")
    runner.side_effect = [IDS[0], json.dumps(mounts[1:])]
    with pytest.raises(RuntimeError, match="configuration"):
        update.live_clone("guardian")
    with pytest.raises(ValueError):
        update.live_clone("guardian-managed")
