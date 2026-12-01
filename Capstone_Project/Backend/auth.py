"""
Login + access control.

  - POST /auth/login checks the password in Postgres (pgcrypto bcrypt) and returns a signed token.
  - Every other endpoint takes `user: CurrentUser`; requests without a valid token get 401.
  - ADMIN sees every portfolio. ANALYST sees only the portfolios in portfolio_assignments.

The token is a standard JWT (HS256), signed with Python's own hmac module, so no extra
package is needed. Set AUTH_SECRET in Backend/.env; without it a random secret is made at
start-up (everyone is logged out whenever the backend restarts).
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Annotated

from dotenv import load_dotenv
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

load_dotenv()

TOKEN_TTL_SECONDS = int(os.getenv("AUTH_TOKEN_TTL_HOURS", "12")) * 3600
_SECRET = os.getenv("AUTH_SECRET") or secrets.token_urlsafe(48)
if not os.getenv("AUTH_SECRET"):
    print("⚠️  AUTH_SECRET is not set in .env - using a random one; logins end when the backend restarts.")


# ---------- token (JWT, HS256) ----------

def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(message: str) -> str:
    return _b64(hmac.new(_SECRET.encode(), message.encode(), hashlib.sha256).digest())


def create_token(user: dict) -> str:
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    now = int(time.time())
    payload = _b64(json.dumps({
        "sub": str(user["user_id"]),
        "username": user["username"],
        "role": user["role"],
        "iat": now,
        "exp": now + TOKEN_TTL_SECONDS,
    }).encode())
    return f"{header}.{payload}.{_sign(f'{header}.{payload}')}"


def decode_token(token: str) -> dict:
    """Returns the payload, or raises 401 if the token is forged, broken or expired."""
    try:
        header, payload, signature = token.split(".")
        if not hmac.compare_digest(signature, _sign(f"{header}.{payload}")):
            raise ValueError("bad signature")
        data = json.loads(_unb64(payload))
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid login token - please sign in again")
    if data.get("exp", 0) < time.time():
        raise HTTPException(status_code=401, detail="Your session has expired - please sign in again")
    return data


# ---------- FastAPI dependencies ----------

_bearer = HTTPBearer(auto_error=False)


def get_current_user(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> dict:
    """The signed-in user, re-read from the database on every request, so a user who is
    deactivated (or whose portfolios are reassigned) is affected immediately.
    Returns {user_id, username, full_name, role, portfolio_ids}; portfolio_ids is None for ADMIN (= all)."""
    if creds is None:
        raise HTTPException(status_code=401, detail="Please sign in")
    data = decode_token(creds.credentials)

    from app import get_db_connection   # imported here to avoid a circular import
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT user_id, username, full_name, role, is_active
            FROM app_users WHERE user_id = %s;
        """, (int(data["sub"]),))
        user = cur.fetchone()
        if not user or not user["is_active"]:
            raise HTTPException(status_code=401, detail="This account is no longer active")

        portfolio_ids = None
        if user["role"] != "ADMIN":
            cur.execute("SELECT portfolio_id FROM portfolio_assignments WHERE user_id = %s ORDER BY 1;",
                        (user["user_id"],))
            portfolio_ids = [r["portfolio_id"] for r in cur.fetchall()]
    finally:
        cur.close()
        conn.close()

    return {
        "user_id": user["user_id"],
        "username": user["username"],
        "full_name": user["full_name"],
        "role": user["role"],
        "portfolio_ids": portfolio_ids,
    }


CurrentUser = Annotated[dict, Depends(get_current_user)]


def require_admin(user: CurrentUser) -> dict:
    if user["role"] != "ADMIN":
        raise HTTPException(status_code=403, detail="Only an admin can do this")
    return user


AdminUser = Annotated[dict, Depends(require_admin)]


# ---------- access checks ----------

def is_admin(user: dict) -> bool:
    return user["role"] == "ADMIN"


def can_access(user: dict, portfolio_id: int | None) -> bool:
    return is_admin(user) or (portfolio_id is not None and portfolio_id in user["portfolio_ids"])


def check_portfolio_access(user: dict, portfolio_id: int) -> None:
    """403 when an analyst opens a portfolio that isn't assigned to them."""
    if not can_access(user, portfolio_id):
        raise HTTPException(status_code=403, detail="This portfolio is not assigned to you")


def scope(user: dict) -> list[int] | None:
    """For SQL filters: None = no filter (admin), otherwise the allowed portfolio ids.
    Use as:  WHERE (%(ids)s::int[] IS NULL OR portfolio_id = ANY(%(ids)s))"""
    return user["portfolio_ids"]
