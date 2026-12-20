"""Run interactively in the API container. No network-accessible code generator."""
import hashlib
import secrets
import sys
import time

from sqlalchemy import Engine, text

from guardian.config import load
from guardian.preferences import audit
from guardian.storage import database


def issue(engine: Engine, recover: bool = False) -> str:
    code = secrets.token_urlsafe(24)
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        enrolled = db.scalar(text("SELECT verifier IS NOT NULL FROM administrator WHERE id=1"))
        if enrolled and not recover:
            raise SystemExit("Already enrolled. Use --recover to authorize a password reset.")
        db.execute(text("UPDATE administrator SET proof=:proof, expires=:expires WHERE id=1"),
                   {"proof": hashlib.sha256(code.encode()).digest(), "expires": time.time()+600})
        audit(db, "recovery_code" if enrolled else "enrollment_code")
    return code


if __name__ == "__main__":
    if not sys.stdout.isatty() or sys.argv[1:] not in ([], ["--recover"]):
        raise SystemExit("Run python -m guardian.enroll [--recover] in a private terminal.")
    print("One-time code valid for ten minutes")
    print(issue(database(load().database), bool(sys.argv[1:])))
