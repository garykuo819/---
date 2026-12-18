"""SQLite storage (WAL). One connection per thread; schema is migration-friendly."""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    display_name TEXT,
    pw_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin','member')),
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    cities TEXT NOT NULL,              -- JSON list
    industry TEXT NOT NULL,
    target INTEGER NOT NULL,
    status TEXT NOT NULL,              -- queued/running/completed/partial/failed/cancelled
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    progress_done INTEGER NOT NULL DEFAULT 0,
    progress_examined INTEGER NOT NULL DEFAULT 0,
    message TEXT,
    dedup_scope TEXT,                  -- disclosed dedup coverage at run time
    stats TEXT,                        -- JSON
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_tasks_user ON tasks(user_id);
CREATE INDEX IF NOT EXISTS ix_tasks_status ON tasks(status);

-- Every candidate examined by a task (checkpoint for resume + audit).
CREATE TABLE IF NOT EXISTS task_items (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    ubn TEXT NOT NULL,
    state TEXT NOT NULL,               -- accepted/rejected/error
    reason TEXT,
    record TEXT,                       -- JSON CompanyRecord
    completeness INTEGER,
    seq INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(task_id, ubn)
);

-- Cross-task, cross-user permanent dedup ledger (統編 is the permanent key).
CREATE TABLE IF NOT EXISTS delivered (
    ubn TEXT PRIMARY KEY,
    task_id INTEGER,
    user_id INTEGER,
    delivered_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Short-lived claims so concurrent tasks never pick the same 統編.
CREATE TABLE IF NOT EXISTS reservations (
    ubn TEXT PRIMARY KEY,
    task_id INTEGER NOT NULL,
    reserved_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Read-only mirror of CRM column A only (統編). No other CRM column is stored.
CREATE TABLE IF NOT EXISTS crm_ubns (
    ubn TEXT PRIMARY KEY,
    synced_at TEXT NOT NULL
);

-- Other history (earlier deliveries/Excel batches) imported by admin.
CREATE TABLE IF NOT EXISTS history_ubns (
    ubn TEXT PRIMARY KEY,
    source TEXT,
    imported_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Public registry snapshot (財政部 全國營業(稅籍)登記資料集) used for discovery.
CREATE TABLE IF NOT EXISTS registry (
    ubn TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    address TEXT,
    city TEXT,
    capital INTEGER,
    setup_date TEXT,
    org_type TEXT,
    industry_codes TEXT,
    industry_names TEXT,
    snapshot TEXT
);
CREATE INDEX IF NOT EXISTS ix_registry_city ON registry(city);

-- Contact facts from public directories (公會/展覽/官方名錄), each with a source URL.
CREATE TABLE IF NOT EXISTS directory_contacts (
    id INTEGER PRIMARY KEY,
    ubn TEXT,
    name TEXT,
    phone TEXT,
    email TEXT,
    website TEXT,
    address TEXT,
    source_name TEXT NOT NULL,
    source_url TEXT NOT NULL,
    checked_date TEXT,
    imported_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS ix_dir_ubn ON directory_contacts(ubn);
CREATE INDEX IF NOT EXISTS ix_dir_name ON directory_contacts(name);

-- Postal 3+3 rules (中華郵政) for address -> zip.
CREATE TABLE IF NOT EXISTS postal_rules (
    id INTEGER PRIMARY KEY,
    zip TEXT NOT NULL,
    city TEXT NOT NULL,
    area TEXT NOT NULL,
    road TEXT NOT NULL,
    scope TEXT
);
CREATE INDEX IF NOT EXISTS ix_postal_road ON postal_rules(city, area, road);

-- Official 3-digit list (中華郵政 前3碼一覽表); area_core = district name without 區/鄉/鎮/市.
CREATE TABLE IF NOT EXISTS zip3 (
    city TEXT NOT NULL,
    area_core TEXT NOT NULL,
    zip TEXT NOT NULL,
    PRIMARY KEY (city, area_core)
);

CREATE TABLE IF NOT EXISTS http_cache (
    url TEXT PRIMARY KEY,
    status INTEGER,
    body TEXT,
    fetched_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS settings_kv (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    user_id INTEGER,
    action TEXT NOT NULL,
    detail TEXT,
    at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
"""

_local = threading.local()
_db_path: Path | None = None
_write_lock = threading.RLock()


def init_db(path: Path) -> None:
    global _db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    _db_path = path
    _local.__dict__.clear()
    conn = connect()
    conn.executescript(SCHEMA)
    conn.commit()


def connect() -> sqlite3.Connection:
    if _db_path is None:
        raise RuntimeError("init_db() not called")
    conn = getattr(_local, "conn", None)
    if conn is None or getattr(_local, "path", None) != _db_path:
        conn = sqlite3.connect(_db_path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        _local.conn = conn
        _local.path = _db_path
    return conn


@contextmanager
def tx():
    """Serialised write transaction (SQLite has one writer anyway)."""
    with _write_lock:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def kv_get(key: str, default: str | None = None) -> str | None:
    row = connect().execute("SELECT value FROM settings_kv WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def kv_set(key: str, value: str) -> None:
    with tx() as c:
        c.execute("INSERT INTO settings_kv(key,value) VALUES(?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def audit(user_id: int | None, action: str, detail: str = "") -> None:
    with tx() as c:
        c.execute("INSERT INTO audit_log(user_id, action, detail) VALUES(?,?,?)",
                  (user_id, action, detail))
