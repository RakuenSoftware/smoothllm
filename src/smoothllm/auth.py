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
import os
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any

from smoothllm.state import StateStore, utc_now_iso

SESSION_COOKIE_NAME = "smoothllm_session"
CSRF_HEADER_NAME = "X-SmoothLLM-CSRF"
DEFAULT_SESSION_IDLE_SECONDS = 1800
DEFAULT_API_TOKEN_CACHE_TTL_S = 5.0
DEFAULT_API_TOKEN_LAST_USED_DEBOUNCE_S = 60.0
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
        api_token_cache_ttl_s: float = DEFAULT_API_TOKEN_CACHE_TTL_S,
        last_used_debounce_s: float = DEFAULT_API_TOKEN_LAST_USED_DEBOUNCE_S,
    ) -> None:
        self.store = store
        self.static_bearer_token = static_bearer_token
        self.idle_timeout_seconds = max(60, int(idle_timeout_seconds))
        self.api_token_cache_ttl_s = max(0.0, float(api_token_cache_ttl_s))
        self.last_used_debounce_s = max(0.0, float(last_used_debounce_s))
        self._token_cache_lock = threading.Lock()
        # token_hash -> (token_id, token_name, cached_at_monotonic, db_stat_sig)
        self._token_cache: dict[str, tuple[str, str, float, tuple[int, int, int]]] = {}
        # token_id -> last_used_at written monotonic timestamp
        self._token_last_used_at: dict[str, float] = {}

    def _db_stat_sig(self) -> tuple[int, int, int]:
        """Lightweight stat signature on state.db + state.db-wal for instant cross-process invalidation."""
        db_path = self.store.db_path
        wal_path = f"{db_path}-wal"
        try:
            db_mtime_ns = os.stat(db_path).st_mtime_ns
        except OSError:
            db_mtime_ns = 0
        try:
            wst = os.stat(wal_path)
            wal_mtime_ns = wst.st_mtime_ns
            wal_size = wst.st_size
        except OSError:
            wal_mtime_ns = 0
            wal_size = 0
        return (db_mtime_ns, wal_mtime_ns, wal_size)

    def invalidate_token_cache(self, token_id: str | None = None) -> None:
        with self._token_cache_lock:
            if token_id is None:
                self._token_cache.clear()
            else:
                stale = [h for h, entry in self._token_cache.items() if entry[0] == token_id]
                for h in stale:
                    self._token_cache.pop(h, None)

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
            revoked = cur.rowcount > 0
        self.invalidate_token_cache(token_id)
        return revoked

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
            mono_now = time.monotonic()
            if self.api_token_cache_ttl_s > 0.0:
                db_sig = self._db_stat_sig()
                with self._token_cache_lock:
                    cached = self._token_cache.get(token_hash)
                    if cached is not None:
                        c_id, c_name, c_at, c_sig = cached
                        if (mono_now - c_at) < self.api_token_cache_ttl_s and c_sig == db_sig:
                            last_written = self._token_last_used_at.get(c_id, 0.0)
                            if self.last_used_debounce_s <= 0.0 or (mono_now - last_written) < self.last_used_debounce_s:
                                return (
                                    AuthPrincipal(
                                        authenticated=True,
                                        actor=f"token:{c_name}",
                                        auth_method="api_token",
                                    ),
                                    200,
                                    "",
                                )
            with self.store._tx() as conn:
                row = conn.execute(
                    "SELECT id, name, actor, revoked_at FROM api_tokens WHERE token_hash = ?",
                    (token_hash,),
                ).fetchone()
                if row and row["revoked_at"] is None:
                    tok_id = str(row["id"])
                    tok_name = str(row["name"])
                    with self._token_cache_lock:
                        last_written = self._token_last_used_at.get(tok_id, 0.0)
                        should_touch = (last_written == 0.0) or (
                            (mono_now - last_written) >= self.last_used_debounce_s
                        )
                    if should_touch:
                        conn.execute(
                            "UPDATE api_tokens SET last_used_at = ? WHERE id = ?",
                            (utc_now_iso(), tok_id),
                        )
                    found_tok = (tok_id, tok_name, should_touch)
                else:
                    found_tok = None
            if found_tok is not None:
                tok_id, tok_name, touched = found_tok
                if self.api_token_cache_ttl_s > 0.0:
                    post_sig = self._db_stat_sig()
                    with self._token_cache_lock:
                        if touched:
                            self._token_last_used_at[tok_id] = mono_now
                        self._token_cache[token_hash] = (tok_id, tok_name, mono_now, post_sig)
                elif touched:
                    with self._token_cache_lock:
                        self._token_last_used_at[tok_id] = mono_now
                return (
                    AuthPrincipal(
                        authenticated=True,
                        actor=f"token:{tok_name}",
                        auth_method="api_token",
                    ),
                    200,
                    "",
                )
            with self._token_cache_lock:
                self._token_cache.pop(token_hash, None)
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
