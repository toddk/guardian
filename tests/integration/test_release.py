import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from deploy import update
from guardian.smoke import offline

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
