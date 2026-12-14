import hashlib
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

DB_PATH = os.getenv("DATABASE_PATH", "campusgo.db")

@contextmanager
def connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()

def init_db():
    with connection() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS travel_plans (id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT NOT NULL, destination_name TEXT, destination_lat REAL, destination_lon REAL, plan_json TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, user_id INTEGER, role TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS agent_request_limits (
            user_id INTEGER PRIMARY KEY, window_start INTEGER NOT NULL, request_count INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS agent_place_candidates (
            reference TEXT PRIMARY KEY, user_id INTEGER NOT NULL, session_digest TEXT NOT NULL,
            expires_at INTEGER NOT NULL, candidate_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS agent_place_expiry ON agent_place_candidates(expires_at);
        CREATE TABLE IF NOT EXISTS agent_route_candidates (
            reference_digest TEXT PRIMARY KEY, user_id INTEGER NOT NULL, session_digest TEXT NOT NULL,
            leg_id TEXT NOT NULL, route_search_id TEXT NOT NULL, requested_mode TEXT NOT NULL,
            from_reference_digest TEXT NOT NULL, to_reference_digest TEXT NOT NULL,
            origin_json TEXT NOT NULL, destination_json TEXT NOT NULL, snapshot_json TEXT NOT NULL,
            created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS agent_route_expiry ON agent_route_candidates(expires_at);
        CREATE TABLE IF NOT EXISTS agent_structured_plans (
            id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, session_digest TEXT NOT NULL,
            revision INTEGER NOT NULL, expires_at INTEGER NOT NULL, plan_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS agent_structured_plan_expiry ON agent_structured_plans(expires_at);
        CREATE TABLE IF NOT EXISTS agent_plan_operations (
            user_id INTEGER NOT NULL, session_digest TEXT NOT NULL, scope TEXT NOT NULL, request_key TEXT NOT NULL,
            fingerprint TEXT NOT NULL, reservation TEXT NOT NULL, expires_at INTEGER NOT NULL, response_json TEXT,
            PRIMARY KEY(user_id, session_digest, scope, request_key)
        );
        CREATE INDEX IF NOT EXISTS agent_plan_operation_expiry ON agent_plan_operations(expires_at);
        """)

def _hash(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000).hex()
    return f"{salt}${digest}"

def _verify(password: str, stored: str) -> bool:
    salt, digest = stored.split("$", 1)
    actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000).hex()
    return secrets.compare_digest(actual, digest)

def register(username: str, password: str):
    with connection() as conn:
        conn.execute("INSERT INTO users(username,password_hash,created_at) VALUES(?,?,?)", (username, _hash(password), now()))

def login(username: str, password: str) -> str | None:
    with connection() as conn:
        row = conn.execute("SELECT id,password_hash FROM users WHERE username=?", (username,)).fetchone()
        if not row or not _verify(password, row["password_hash"]): return None
        token = secrets.token_urlsafe(32)
        expires = (datetime.now(timezone.utc) + timedelta(seconds=session_seconds())).isoformat()
        conn.execute("INSERT INTO sessions(token,user_id,expires_at) VALUES(?,?,?)", (token, row["id"], expires))
        return token

def user_for_token(token: str | None):
    account = account_for_token(token)
    return account["id"] if account is not None else None


def session_seconds():
    return 3600 * int(os.getenv("SESSION_TTL_HOURS", "168"))


def account_for_token(token: str | None):
    if not token:
        return None
    with connection() as conn:
        return conn.execute(
            """SELECT users.id, users.username FROM sessions
               JOIN users ON users.id = sessions.user_id
               WHERE sessions.token = ? AND sessions.expires_at > ?""",
            (token, now()),
        ).fetchone()


def logout(token: str | None):
    if token:
        with connection() as conn:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))

def now(): return datetime.now(timezone.utc).isoformat()
