"""Usage ledger and API keys, stored in PostgreSQL (or SQLite for a quick start).

Privacy by design: the ledger stores WHO called, WHICH provider answered, HOW
LONG it took and WHAT IT COST, plus how many personal values were masked.
It never stores the prompt or the reply.

API keys are stored only as SHA-256 hashes, like passwords. The real key is
shown once when it is created and can't be recovered from the database.
"""

import hashlib
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from .config import Settings

POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS api_users (
    id                   SERIAL PRIMARY KEY,
    name                 TEXT NOT NULL UNIQUE,
    key_hash             TEXT NOT NULL UNIQUE,
    key_prefix           TEXT NOT NULL,
    daily_request_limit  INTEGER NOT NULL DEFAULT 100,
    daily_cost_limit_usd NUMERIC(10, 4) NOT NULL DEFAULT 0.50,
    active               BOOLEAN NOT NULL DEFAULT TRUE,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS request_log (
    id            BIGSERIAL PRIMARY KEY,
    request_id    TEXT NOT NULL,
    user_id       INTEGER REFERENCES api_users(id),
    provider      TEXT,
    model         TEXT,
    status        TEXT NOT NULL,
    http_status   INTEGER NOT NULL,
    latency_ms    INTEGER NOT NULL DEFAULT 0,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd      NUMERIC(12, 6) NOT NULL DEFAULT 0,
    masked_count  INTEGER NOT NULL DEFAULT 0,
    masked_kinds  TEXT NOT NULL DEFAULT '',
    fallback_used BOOLEAN NOT NULL DEFAULT FALSE,
    attempts      INTEGER NOT NULL DEFAULT 0,
    error         TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_request_log_user_time ON request_log (user_id, created_at);
"""

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS api_users (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    name                 TEXT NOT NULL UNIQUE,
    key_hash             TEXT NOT NULL UNIQUE,
    key_prefix           TEXT NOT NULL,
    daily_request_limit  INTEGER NOT NULL DEFAULT 100,
    daily_cost_limit_usd REAL NOT NULL DEFAULT 0.50,
    active               INTEGER NOT NULL DEFAULT 1,
    created_at           TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS request_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id    TEXT NOT NULL,
    user_id       INTEGER REFERENCES api_users(id),
    provider      TEXT,
    model         TEXT,
    status        TEXT NOT NULL,
    http_status   INTEGER NOT NULL,
    latency_ms    INTEGER NOT NULL DEFAULT 0,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd      REAL NOT NULL DEFAULT 0,
    masked_count  INTEGER NOT NULL DEFAULT 0,
    masked_kinds  TEXT NOT NULL DEFAULT '',
    fallback_used INTEGER NOT NULL DEFAULT 0,
    attempts      INTEGER NOT NULL DEFAULT 0,
    error         TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_request_log_user_time ON request_log (user_id, created_at);
"""


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def new_api_key() -> str:
    return "gw_" + secrets.token_urlsafe(24)


class Storage:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.is_postgres = settings.uses_postgres
        self.tz = timezone(timedelta(minutes=settings.timezone_offset_minutes))
        self._lock = threading.Lock()   # SQLite allows one writer at a time
        if self.is_postgres:
            import psycopg  # only needed when PostgreSQL is used
            self._psycopg = psycopg
        self.create_tables()

    # ---------- connection helpers ----------
    @contextmanager
    def _cursor(self):
        if self.is_postgres:
            with self._psycopg.connect(self.settings.database_url) as conn:
                with conn.cursor() as cur:
                    yield cur
        else:
            with self._lock:
                conn = sqlite3.connect(self.settings.sqlite_path)
                try:
                    yield conn.cursor()
                    conn.commit()
                finally:
                    conn.close()

    def _sql(self, query: str) -> str:
        """Queries are written with %s placeholders (PostgreSQL); SQLite uses ?."""
        return query if self.is_postgres else query.replace("%s", "?")

    def _now(self):
        now = datetime.now(timezone.utc)
        return now if self.is_postgres else now.strftime("%Y-%m-%d %H:%M:%S.%f")

    def day_start_utc(self, now: datetime | None = None):
        """Midnight today in the configured time zone (IST by default), as UTC."""
        local = (now or datetime.now(timezone.utc)).astimezone(self.tz)
        start = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        return start if self.is_postgres else start.strftime("%Y-%m-%d %H:%M:%S.%f")

    def next_reset(self) -> str:
        local = datetime.now(timezone.utc).astimezone(self.tz)
        tomorrow = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return tomorrow.isoformat()

    def create_tables(self) -> None:
        schema = POSTGRES_SCHEMA if self.is_postgres else SQLITE_SCHEMA
        with self._cursor() as cur:
            for statement in [s.strip() for s in schema.split(";") if s.strip()]:
                cur.execute(statement)

    # ---------- users and API keys ----------
    def create_user(self, name: str, daily_request_limit: int = 100, daily_cost_limit_usd: float = 0.50) -> str:
        """Create a user and return their new API key (shown only this once)."""
        api_key = new_api_key()
        with self._cursor() as cur:
            cur.execute(self._sql(
                "INSERT INTO api_users (name, key_hash, key_prefix, daily_request_limit, daily_cost_limit_usd, "
                "active, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s)"),
                (name, hash_key(api_key), api_key[:7], daily_request_limit, daily_cost_limit_usd, True, self._now()))
        return api_key

    def find_user(self, api_key: str) -> dict | None:
        with self._cursor() as cur:
            cur.execute(self._sql(
                "SELECT id, name, daily_request_limit, daily_cost_limit_usd, active FROM api_users WHERE key_hash = %s"),
                (hash_key(api_key),))
            row = cur.fetchone()
        if not row or not row[4]:
            return None
        return {"id": row[0], "name": row[1], "daily_request_limit": int(row[2]),
                "daily_cost_limit_usd": float(row[3])}

    def list_users(self) -> list[dict]:
        with self._cursor() as cur:
            cur.execute("SELECT id, name, key_prefix, daily_request_limit, daily_cost_limit_usd, active "
                        "FROM api_users ORDER BY id")
            rows = cur.fetchall()
        return [{"id": r[0], "name": r[1], "key_prefix": r[2], "daily_request_limit": int(r[3]),
                 "daily_cost_limit_usd": float(r[4]), "active": bool(r[5])} for r in rows]

    def set_active(self, name: str, active: bool) -> bool:
        with self._cursor() as cur:
            cur.execute(self._sql("UPDATE api_users SET active = %s WHERE name = %s"), (active, name))
            return cur.rowcount > 0

    # ---------- usage ----------
    def usage_today(self, user_id: int) -> dict:
        """Requests and cost so far today. Requests still in progress ('pending') count too."""
        with self._cursor() as cur:
            cur.execute(self._sql(
                "SELECT COUNT(*), COALESCE(SUM(cost_usd), 0) FROM request_log "
                "WHERE user_id = %s AND created_at >= %s AND status IN ('ok', 'failed', 'pending')"),
                (user_id, self.day_start_utc()))
            count, cost = cur.fetchone()
        return {"requests": int(count), "cost_usd": float(cost)}

    def finish_request(self, row_id: int, **values) -> None:
        """Fill in the result of a request that was reserved with status 'pending'."""
        columns = list(values)
        assignments = ", ".join(f"{c} = %s" for c in columns)
        with self._cursor() as cur:
            cur.execute(self._sql(f"UPDATE request_log SET {assignments} WHERE id = %s"),
                        [values[c] for c in columns] + [row_id])

    def log_request(self, **row) -> int:
        columns = ["request_id", "user_id", "provider", "model", "status", "http_status", "latency_ms",
                   "input_tokens", "output_tokens", "cost_usd", "masked_count", "masked_kinds",
                   "fallback_used", "attempts", "error", "created_at"]
        row.setdefault("created_at", self._now())
        values = [row.get(c) for c in columns]
        placeholders = ", ".join(["%s"] * len(columns))
        sql = self._sql(f"INSERT INTO request_log ({', '.join(columns)}) VALUES ({placeholders})")
        with self._cursor() as cur:
            if self.is_postgres:
                cur.execute(sql + " RETURNING id", values)
                return cur.fetchone()[0]
            cur.execute(sql, values)
            return cur.lastrowid

    def stats_today(self) -> dict:
        start = self.day_start_utc()
        with self._cursor() as cur:
            cur.execute(self._sql(
                "SELECT COUNT(*), "
                "COALESCE(SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END), 0), "
                "COALESCE(SUM(CASE WHEN fallback_used THEN 1 ELSE 0 END), 0), "
                "COALESCE(SUM(masked_count), 0), COALESCE(SUM(cost_usd), 0), "
                "COALESCE(SUM(CASE WHEN status = 'rejected' THEN 1 ELSE 0 END), 0) "
                "FROM request_log WHERE created_at >= %s"), (start,))
            total, ok, fallbacks, masked, cost, rejected = cur.fetchone()
            cur.execute(self._sql(
                "SELECT provider, COUNT(*), AVG(latency_ms), COALESCE(SUM(cost_usd), 0), "
                "COALESCE(SUM(input_tokens + output_tokens), 0) FROM request_log "
                "WHERE created_at >= %s AND status = 'ok' GROUP BY provider ORDER BY COUNT(*) DESC"), (start,))
            providers = [{"provider": r[0], "requests": int(r[1]), "avg_latency_ms": round(float(r[2] or 0)),
                          "cost_usd": float(r[3]), "tokens": int(r[4])} for r in cur.fetchall()]
            cur.execute(self._sql(
                "SELECT u.name, COUNT(r.id), COALESCE(SUM(r.cost_usd), 0), u.daily_request_limit "
                "FROM api_users u LEFT JOIN request_log r ON r.user_id = u.id AND r.created_at >= %s "
                "AND r.status IN ('ok', 'failed', 'pending') GROUP BY u.name, u.daily_request_limit ORDER BY COUNT(r.id) DESC"),
                (start,))
            users = [{"name": r[0], "requests": int(r[1]), "cost_usd": float(r[2]), "limit": int(r[3])}
                     for r in cur.fetchall()]
            cur.execute(
                "SELECT r.created_at, u.name, r.provider, r.status, r.http_status, r.latency_ms, r.masked_count, "
                "r.fallback_used, r.cost_usd FROM request_log r LEFT JOIN api_users u ON u.id = r.user_id "
                "ORDER BY r.id DESC LIMIT 15")
            recent = [{"time": r[0], "user": r[1], "provider": r[2], "status": r[3], "http_status": r[4],
                       "latency_ms": r[5], "masked": r[6], "fallback": bool(r[7]), "cost_usd": float(r[8])}
                      for r in cur.fetchall()]
        return {"total": int(total), "ok": int(ok), "fallbacks": int(fallbacks), "masked": int(masked),
                "cost_usd": float(cost), "rejected": int(rejected), "providers": providers,
                "users": users, "recent": recent}
