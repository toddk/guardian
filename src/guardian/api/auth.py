import os
import secrets

from fastapi import HTTPException, Request


def admin_token() -> str:
    token = os.getenv("GUARDIAN_ADMIN_TOKEN", "")
    return token if len(token) >= 32 and token.isascii() else ""


def authorize(request: Request, token: str) -> None:
    if not token:
        raise HTTPException(403, "management_disabled")
    supplied = request.headers.get("authorization", "").encode()
    if not secrets.compare_digest(supplied, f"Bearer {token}".encode()):
        raise HTTPException(401, "unauthorized")
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.headers['host']}":
        raise HTTPException(403, "invalid_origin")
