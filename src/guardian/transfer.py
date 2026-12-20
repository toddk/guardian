"""One-time live database transfer inside an offline, verified release image."""
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path


def import_live(source: Path, destination: Path) -> None:
    """Copy a stopped clone's SQLite files, replay its WAL on a private copy only."""
    if destination.is_symlink() or any(destination.iterdir()):
        raise RuntimeError("managed data directory must be empty")
    name = "live.sqlite3"
    with tempfile.TemporaryDirectory(dir=destination) as work:
        db = Path(work) / name
        # The source mount is read-only. SQLite may need a writable SHM file
        # even for a read, so never open the original directly.
        for suffix in ("", "-wal", "-journal"):
            path = source / (name + suffix)
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise RuntimeError("invalid database file")
            if not suffix or path.exists():
                shutil.copyfile(path, Path(work) / path.name)
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            if conn.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise RuntimeError("could not consolidate live database")
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError("database integrity check failed")
            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("database references are inconsistent")
            revision, = conn.execute("SELECT version_num FROM alembic_version").fetchall()
            if revision[0] not in {"001", "002", "003", "004", "005", "006", "007"}:
                raise RuntimeError("unsupported database revision")
            conn.execute("SELECT id,display_name FROM devices LIMIT 0")
            conn.execute("SELECT id,timestamp FROM probe_results LIMIT 0")
            conn.execute("SELECT job FROM collectors LIMIT 0")
        db.chmod(0o600)
        with db.open("rb") as handle:
            os.fsync(handle.fileno())
        os.link(db, destination / name)  # Atomically refuse replacement.


if __name__ == "__main__":
    import_live(Path("/source"), Path("/app/data"))
