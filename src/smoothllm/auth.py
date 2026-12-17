"""Authentication, browser cookie sessions, CSRF protection, and revocable API tokens.

Implements ADR-0001 Section 3 using Python stdlib only:
- PBKDF2-HMAC-SHA256 salted password hashes
- HttpOnly; Secure; SameSite=Strict session cookies stored hashed in SQLite
- Configurable idle session timeout (default 30 minutes, matching SmoothNAS/SmoothRouter)
- CSRF header verification (X-SmoothLLM-CSRF) for cookie-authenticated mutations
- Named, revocable SHA-256 hashed Bearer tokens alongside legacy static --auth-token
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
import uuid
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any

from smoothllm.state import StateStore, utc_now_iso

SESSION_COOKIE_NAME = "smoothllm_session"
CSRF_HEADER_NAME = "X-SmoothLLM-CSRF"
DEFAULT_SESSION_IDLE_SECONDS = 1800
_PBKDF2_ITERATIONS = 200_000


def hash_password(password: str, *, salt: bytes | None = None, iterations: int = _PBKDF2_ITERATIONS) -> str:
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    raw_salt = salt if salt is not None else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), raw_salt, iterations)
    return (
        f"pbkdf2_sha256${iterations}$"
        f"{base64.b64encode(raw_salt).decode('ascii')}$"
        f"{base64.b64encode(dk).decode('ascii')}"
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, iter_s, salt_b64, hash_b64 = encoded.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_s)
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected = base64.b64decode(hash_b64.encode("ascii"))
    except (ValueError, TypeError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def _sha256_hex(secret_val: str) -> str:
    return hashlib.sha256(secret_val.encode("utf-8")).hexdigest()


def parse_session_cookie(cookie_header: str | None) -> str | None:
    if not cookie_header:
        return None
    jar = SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return None
    morsel = jar.get(SESSION_COOKIE_NAME)
    if morsel is None or not morsel.value:
        return None
    return morsel.value


def build_session_cookie_header(
    session_token: str,
    *,
    max_age: int = DEFAULT_SESSION_IDLE_SECONDS,
    secure: bool = True,
) -> str:
    parts = [
        f"{SESSION_COOKIE_NAME}={session_token}",
        "Path=/",
        "HttpOnly",
        "SameSite=Strict",
        f"Max-Age={max(0, int(max_age))}",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


@dataclass(frozen=True)
class AuthPrincipal:
    authenticated: bool
    actor: str
    auth_method: str  # "none" | "static_bearer" | "api_token" | "session_cookie"
    role: str = "admin"
    csrf_token: str | None = None
    must_change_password: bool = False


class AuthManager:
    """Manages users, browser cookie sessions, and revocable API tokens in SQLite."""

    def __init__(
        self,
        store: StateStore,
        *,
        static_bearer_token: str | None = None,
        idle_timeout_seconds: int = DEFAULT_SESSION_IDLE_SECONDS,
    ) -> None:
        self.store = store
        self.static_bearer_token = static_bearer_token
        self.idle_timeout_seconds = max(60, int(idle_timeout_seconds))

    def has_users_or_tokens(self) -> bool:
        if self.static_bearer_token:
            return True
        with self.store._tx() as conn:
            u = conn.execute("SELECT 1 FROM auth_users LIMIT 1").fetchone()
            if u:
                return True
            t = conn.execute("SELECT 1 FROM api_tokens WHERE revoked_at IS NULL LIMIT 1").fetchone()
            return t is not None

    def create_or_update_user(
        self,
        username: str,
        password: str,
        *,
        role: str = "admin",
        must_change_password: bool = False,
    ) -> dict[str, Any]:
        clean_user = username.strip()
        if not clean_user:
            raise ValueError("username must be non-empty")
        pw_hash = hash_password(password)
        now = utc_now_iso()
        with self.store._tx() as conn:
            existing = conn.execute(
                "SELECT created_at FROM auth_users WHERE username = ?", (clean_user,)
            ).fetchone()
            created_at = str(existing["created_at"]) if existing else now
            conn.execute(
                """
                INSERT INTO auth_users (
                    username, password_hash, role, must_change_password, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(username) DO UPDATE SET
                    password_hash = excluded.password_hash,
                    role = excluded.role,
                    must_change_password = excluded.must_change_password,
                    updated_at = excluded.updated_at
                """,
                (clean_user, pw_hash, role, 1 if must_change_password else 0, created_at, now),
            )
        return {
            "username": clean_user,
            "role": role,
            "must_change_password": must_change_password,
        }

    def change_password(self, username: str, current_password: str, new_password: str) -> dict[str, Any]:
        with self.store._tx() as conn:
            row = conn.execute(
                "SELECT password_hash, role FROM auth_users WHERE username = ?", (username,)
            ).fetchone()
            if not row or not verify_password(current_password, str(row["password_hash"])):
                raise PermissionError("current password is incorrect")
            new_hash = hash_password(new_password)
            conn.execute(
                """
                UPDATE auth_users
                SET password_hash = ?, must_change_password = 0, updated_at = ?
                WHERE username = ?
                """,
                (new_hash, utc_now_iso(), username),
            )
            role = str(row["role"])
        return {"username": username, "role": role, "must_change_password": False}

    def login(self, username: str, password: str, *, now_ts: float | None = None) -> tuple[str, dict[str, Any]]:
        now = time.time() if now_ts is None else now_ts
        with self.store._tx() as conn:
            row = conn.execute(
                "SELECT username, password_hash, role, must_change_password FROM auth_users WHERE username = ?",
                (username.strip(),),
            ).fetchone()
            if not row or not verify_password(password, str(row["password_hash"])):
                raise PermissionError("invalid username or password")
            raw_session = secrets.token_urlsafe(32)
            csrf_token = secrets.token_urlsafe(24)
            expires_at = now + self.idle_timeout_seconds
            conn.execute(
                """
                INSERT INTO auth_sessions (
                    session_id_hash, username, csrf_token, created_at, last_seen_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (_sha256_hex(raw_session), str(row["username"]), csrf_token, now, now, expires_at),
            )
            payload = {
                "authenticated": True,
                "username": str(row["username"]),
                "role": str(row["role"]),
                "must_change_password": bool(row["must_change_password"]),
                "csrf_token": csrf_token,
                "idle_timeout_seconds": self.idle_timeout_seconds,
            }
        return raw_session, payload

    def logout(self, raw_session: str | None) -> None:
        if not raw_session:
            return
        with self.store._tx() as conn:
            conn.execute(
                "DELETE FROM auth_sessions WHERE session_id_hash = ?",
                (_sha256_hex(raw_session),),
            )

    def create_api_token(self, name: str, actor: str = "api") -> tuple[str, dict[str, Any]]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("token name must be non-empty")
        token_id = f"tok-{uuid.uuid4().hex[:12]}"
        raw_token = f"smllm_{secrets.token_urlsafe(32)}"
        now = utc_now_iso()
        with self.store._tx() as conn:
            conn.execute(
                """
                INSERT INTO api_tokens (id, name, token_hash, actor, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (token_id, clean_name, _sha256_hex(raw_token), actor, now),
            )
        return raw_token, {"id": token_id, "name": clean_name, "actor": actor, "created_at": now}

    def revoke_api_token(self, token_id: str) -> bool:
        with self.store._tx() as conn:
            cur = conn.execute(
                "UPDATE api_tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (utc_now_iso(), token_id),
            )
            return cur.rowcount > 0

    def authenticate_request(
        self,
        *,
        authorization_header: str | None,
        cookie_header: str | None,
        csrf_header: str | None,
        is_mutation: bool,
        now_ts: float | None = None,
    ) -> tuple[AuthPrincipal | None, int, str]:
        """Authenticate an HTTP request.

        Returns (principal, http_status, error_message).
        When auth succeeds, principal is non-None and http_status is 200.
        """
        now = time.time() if now_ts is None else now_ts

        # 1. Explicit Authorization: Bearer <token>
        if authorization_header:
            if not authorization_header.startswith("Bearer "):
                return None, 401, "missing bearer token"
            provided = authorization_header[len("Bearer ") :]
            if self.static_bearer_token and hmac.compare_digest(provided, self.static_bearer_token):
                return AuthPrincipal(authenticated=True, actor="bearer-admin", auth_method="static_bearer"), 200, ""
            token_hash = _sha256_hex(provided)
            with self.store._tx() as conn:
                row = conn.execute(
                    "SELECT id, name, actor, revoked_at FROM api_tokens WHERE token_hash = ?",
                    (token_hash,),
                ).fetchone()
                if row and row["revoked_at"] is None:
                    conn.execute(
                        "UPDATE api_tokens SET last_used_at = ? WHERE id = ?",
                        (utc_now_iso(), str(row["id"])),
                    )
                    return (
                        AuthPrincipal(
                            authenticated=True,
                            actor=f"token:{row['name']}",
                            auth_method="api_token",
                        ),
                        200,
                        "",
                    )
            return None, 403, "invalid bearer token"

        # 2. Browser session cookie
        raw_session = parse_session_cookie(cookie_header)
        if raw_session:
            sess_hash = _sha256_hex(raw_session)
            with self.store._tx() as conn:
                row = conn.execute(
                    """
                    SELECT s.username, s.csrf_token, s.expires_at, u.role, u.must_change_password
                    FROM auth_sessions s
                    JOIN auth_users u ON u.username = s.username
                    WHERE s.session_id_hash = ?
                    """,
                    (sess_hash,),
                ).fetchone()
                if not row:
                    return None, 401, "invalid or expired session"
                if float(row["expires_at"]) < now:
                    conn.execute("DELETE FROM auth_sessions WHERE session_id_hash = ?", (sess_hash,))
                    return None, 401, "session expired due to inactivity"
                if is_mutation:
                    expected_csrf = str(row["csrf_token"])
                    if not csrf_header or not hmac.compare_digest(csrf_header, expected_csrf):
                        return None, 403, f"missing or invalid {CSRF_HEADER_NAME} header"
                conn.execute(
                    "UPDATE auth_sessions SET last_seen_at = ?, expires_at = ? WHERE session_id_hash = ?",
                    (now, now + self.idle_timeout_seconds, sess_hash),
                )
                return (
                    AuthPrincipal(
                        authenticated=True,
                        actor=str(row["username"]),
                        auth_method="session_cookie",
                        role=str(row["role"]),
                        csrf_token=str(row["csrf_token"]),
                        must_change_password=bool(row["must_change_password"]),
                    ),
                    200,
                    "",
                )

        # 3. No credentials provided: allow only when auth is not configured (local dev/legacy)
        if not self.has_users_or_tokens():
            return AuthPrincipal(authenticated=False, actor="local", auth_method="none"), 200, ""

        return None, 401, "missing bearer token"

    def list_api_tokens(self) -> list[dict[str, Any]]:
        with self.store._tx() as conn:
            rows = conn.execute(
                "SELECT id, name, actor, created_at, last_used_at, revoked_at "
                "FROM api_tokens ORDER BY created_at DESC"
            ).fetchall()
            return [
                {
                    "id": str(r["id"]),
                    "name": str(r["name"]),
                    "actor": str(r["actor"]),
                    "created_at": str(r["created_at"]),
                    "last_used_at": r["last_used_at"],
                    "revoked_at": r["revoked_at"],
                    "active": r["revoked_at"] is None,
                }
                for r in rows
            ]

    def list_users(self) -> list[dict[str, Any]]:
        with self.store._tx() as conn:
            rows = conn.execute(
                "SELECT username, role, must_change_password, created_at, updated_at "
                "FROM auth_users ORDER BY username ASC"
            ).fetchall()
            return [
                {
                    "username": str(r["username"]),
                    "role": str(r["role"]),
                    "must_change_password": bool(r["must_change_password"]),
                    "created_at": str(r["created_at"]),
                    "updated_at": str(r["updated_at"]),
                }
                for r in rows
            ]
