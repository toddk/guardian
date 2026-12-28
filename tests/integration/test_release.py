import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest
from alembic import command
from alembic.config import Config

from deploy import update
from guardian.api.admin import deployment
from guardian.smoke import offline
from guardian.storage import database

START = update.Deployment.start
OLD = {"image": "previous", "revision": "a"*40, "run": 1}
NEW = {"image": "candidate", "revision": "b"*40, "run": 2}


@pytest.mark.anyio
async def test_offline_smoke(tmp_path):
    if not Path("frontend/dist/index.html").exists():
        pytest.skip("build the frontend before the release smoke test")
    await offline(tmp_path)
    with pytest.raises(RuntimeError):
        await offline(tmp_path)


@pytest.fixture
def host(tmp_path, monkeypatch):
    updater = update.Deployment(tmp_path, "owner/repo", "fixture")
    updater.data.mkdir()
    updater.state.update(current=OLD, highest=1)
    updater.save()
    engine = database(updater.data / "fixture.sqlite3")
    config = Config("alembic.ini")
    config.attributes["engine"] = engine
    command.upgrade(config, "head")
    engine.dispose()
    with closing(sqlite3.connect(updater.data / "fixture.sqlite3")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE original(id INTEGER)")
        db.execute("INSERT INTO original VALUES (42)")
        db.commit()
    monkeypatch.setattr(update.os, "chown", Mock())
    monkeypatch.setattr(update, "notify", Mock())
    monkeypatch.setattr(update, "command", Mock())
    monkeypatch.setattr(update.Deployment, "compose", Mock())
    monkeypatch.setattr(update.Deployment, "candidate", Mock(return_value=NEW))
    monkeypatch.setattr(update.Deployment, "preflight", Mock())
    monkeypatch.setattr(update.Deployment, "start", Mock())
    return updater


def damage(host):
    with closing(sqlite3.connect(host.data / "fixture.sqlite3")) as db:
        db.execute("DROP TABLE original")
    (host.data / "fixture.sqlite3-wal").write_bytes(b"stale")


def assert_original(host):
    assert not (host.data / "fixture.sqlite3-wal").exists()
    with closing(sqlite3.connect(host.data / "fixture.sqlite3")) as db:
        assert db.execute("SELECT * FROM original").fetchall() == [(42,)]
    assert host.state["current"] == OLD and "pending" not in host.state
    assert host.state["failed"] == NEW["image"]


def test_success_and_backup(host):
    host.update()
    assert host.state["current"] == NEW and host.state["previous"] == OLD
    assert (host.root / host.state["backup"] / "fixture.sqlite3").is_file()
    host.start.assert_called_once_with(NEW)


def test_preflight_cannot_stop_service(host):
    host.preflight.side_effect = RuntimeError
    with pytest.raises(RuntimeError):
        host.update()
    host.compose.assert_not_called()
    assert host.state["current"] == OLD


def test_migration_rollback(host):
    def launch(release):
        if release == NEW:
            damage(host)
            raise RuntimeError("migration failed")

    host.start.side_effect = launch
    with pytest.raises(RuntimeError, match="migration failed"):
        host.update()
    assert_original(host)
    assert host.start.call_args.args == (OLD,)


@pytest.mark.parametrize("case", ["empty", "foreign", "symlink", "wal", "orphan", "missing_table"])
def test_bad_snapshot_refused_before_shutdown(host, case):
    host.update()
    # Exercise schema and integrity checks on legacy snapshots without a digest.
    host.state.pop("backup_sha256")
    host.compose.reset_mock()
    backup = host.root / host.state["backup"] / "fixture.sqlite3"
    if case in ("empty", "foreign", "symlink"):
        backup.unlink()
        if case == "symlink":
            backup.symlink_to(host.data / backup.name)
        elif case == "empty":
            backup.touch()
        else:
            with closing(sqlite3.connect(backup)) as db:
                db.execute("CREATE TABLE unrelated(id INTEGER)")
    elif case == "wal":
        Path(str(backup) + "-wal").write_bytes(b"leftover pages")
    else:
        with closing(sqlite3.connect(backup)) as db:
            if case == "orphan":
                db.execute("PRAGMA foreign_keys=OFF")
                db.execute("INSERT INTO device_checks VALUES(1,99,3,'192.0.2.2','ok',NULL)")
                db.commit()
            else:
                db.execute("DROP TABLE hourly_metrics")
    with pytest.raises((update.DeploymentError, sqlite3.DatabaseError)):
        host.rollback()
    host.compose.assert_not_called()
    assert host.state["current"] == NEW and "pending" not in host.state


@pytest.mark.parametrize("manual", [False, True])
def test_reject_changed_but_valid_database_before_stopping(host, manual):
    host.update()
    backup = host.backup_current() if manual else host.root / host.state["backup"]
    host.compose.reset_mock()
    with closing(sqlite3.connect(backup / "fixture.sqlite3")) as db:
        db.execute("UPDATE original SET id=99")
        db.commit()
    with pytest.raises(update.DeploymentError, match="does not match"):
        if manual:
            host.restore_current(backup.name)
        else:
            host.rollback()
    host.compose.assert_not_called()
    assert "pending" not in host.state


def test_resume_interrupted_manual_restore(host):
    backup = host.backup_current()
    damage(host)
    host.start.side_effect = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        host.restore_current(backup.name)
    host.start.side_effect = None
    restarted = update.Deployment(host.root, host.repo, host.mode)
    restarted.update()
    host.candidate.assert_not_called()
    assert "pending" not in restarted.state and "failed" not in restarted.state
    with closing(sqlite3.connect(host.data / "fixture.sqlite3")) as db:
        assert db.execute("SELECT * FROM original").fetchall() == [(42,)]


def test_failed_copy_leaves_current_database_and_journals_intact(host, monkeypatch):
    manual = host.backup_current()
    current = host.data / "fixture.sqlite3"
    before = current.read_bytes()
    wal = Path(str(current) + "-wal")
    wal.write_bytes(b"current pages")
    monkeypatch.setattr(update.shutil, "copyfile", lambda src, dst: dst.write_bytes(b"partial"))
    with pytest.raises(update.DeploymentError, match="restored copy"):
        host.restore_current(manual.name)
    assert current.read_bytes() == before and wal.read_bytes() == b"current pages"
    assert update.Deployment(host.root, host.repo, host.mode).state["pending"]["manual_restore"]
    host.start.assert_not_called()


def test_manual_backup_isolated_from_rotation_and_pending_release(host):
    manual = host.backup_current()
    with pytest.raises(update.DeploymentError):
        host.restore_current("../" + manual.name)
    host.candidate.side_effect = [dict(NEW, run=n, image=str(n)) for n in (8, 9, 10, 11)]
    for _ in range(4):
        host.update()
    assert sorted(p.name for p in host.root.glob("backup-*")) == ["backup-10", "backup-11", "backup-9"]
    assert manual.is_dir()
    host.state["pending"] = {}
    with pytest.raises(update.DeploymentError):
        host.backup_current()


def test_interrupted_deploy_recovers_before_network(host):
    host.start.side_effect = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        host.update()
    damage(host)
    host.start.side_effect = None
    restarted = update.Deployment(host.root, host.repo, host.mode)
    restarted.update()
    assert_original(restarted)
    assert host.candidate.call_count == 1


def test_failed_restore_keeps_recovery_journal(host):
    host.start.side_effect = RuntimeError
    with pytest.raises(RuntimeError):
        host.update()
    restarted = update.Deployment(host.root, host.repo, host.mode)
    assert restarted.state["pending"]["snapshot"]


def test_manual_rollback_preserves_high_water_mark(host):
    host.update()
    damage(host)
    host.rollback()
    assert_original(host)
    assert host.state["highest"] == 2
    with pytest.raises(RuntimeError):
        host.rollback()


def test_missing_database_stops_upgrade_before_migration(host):
    (host.data / "fixture.sqlite3").unlink()
    with pytest.raises(RuntimeError, match="database missing"):
        host.update()
    host.start.assert_not_called()
    host.compose.assert_not_called()


def test_corrupt_backup_preserves_existing_data(host):
    directory = host.root / "backup-1"
    directory.mkdir()
    (directory / "fixture.sqlite3").write_bytes(b"invalid database")
    with pytest.raises(sqlite3.DatabaseError):
        host.restore(directory)
    with closing(sqlite3.connect(host.data / "fixture.sqlite3")) as db:
        assert db.execute("SELECT * FROM original").fetchall() == [(42,)]


def test_readiness_timeout_restores_previous_version(host, monkeypatch):
    import subprocess

    # Use the real start sequence but simulate Docker and the host clock.
    monkeypatch.setattr(update.Deployment, "start", START)
    monkeypatch.setattr(update.time, "monotonic", Mock(side_effect=[0, 101, 102]))

    def compose(release, action, *args, **kwargs):
        if release == NEW and action == "exec":
            damage(host)
            raise subprocess.CalledProcessError(1, "check")

    host.compose.side_effect = compose
    with pytest.raises(RuntimeError, match="readiness"):
        host.update()
    assert host.compose.call_args.args[:2] == (OLD, "exec")
    assert_original(host)


def test_host_reports_checks_across_restarts_without_command_output(host):
    directory = host.root / "status"
    directory.mkdir()
    host.update()
    host = update.Deployment(host.root, host.repo, host.mode)
    host.candidate.side_effect = subprocess.CalledProcessError(
        1, "secret", stderr="private signed URL lookup ghcr.io: timeout")
    with pytest.raises(subprocess.CalledProcessError):
        host.update()
    path = directory / "status.json"
    checks = deployment(path).checks
    assert [check.outcome for check in checks] == ["failed", "installed"]
    assert checks[0].reason == "dns" and checks[0].available is None
    assert checks[1].available == NEW["run"]
    assert "private" not in path.read_text() and "secret" not in path.read_text()
    host.candidate.side_effect = None
    host.candidate.return_value = None
    for _ in range(22):
        host.update()
    assert len(deployment(path).checks) == 20
