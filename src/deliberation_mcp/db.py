"""Zero-config SQLite WAL schema and process-safe transaction helpers."""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

_fcntl: ModuleType | None
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows / non-POSIX fallback
    _fcntl = None

DEFAULT_DB_PATH = Path.home() / ".deliberation-mcp" / "rooms.db"
SCHEMA_VERSION = 4

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    topic TEXT NOT NULL,
    guidelines TEXT NOT NULL DEFAULT '',
    blind INTEGER NOT NULL DEFAULT 1,
    anonymous INTEGER NOT NULL DEFAULT 1,
    phase TEXT NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    presence_seq INTEGER NOT NULL DEFAULT 0,
    point_counter INTEGER NOT NULL DEFAULT 0,
    reply_counter INTEGER NOT NULL DEFAULT 0,
    decision TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    unlocked_at REAL,
    unlocked_seq INTEGER NOT NULL DEFAULT 0,
    closed_at REAL,
    require_review INTEGER NOT NULL DEFAULT 0,
    review_json TEXT
);

CREATE TABLE IF NOT EXISTS participants (
    room_id TEXT NOT NULL,
    participant_id TEXT NOT NULL,
    seat TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    effort TEXT NOT NULL DEFAULT '',
    first_read_at REAL,
    last_read_at REAL,
    last_read_seq INTEGER NOT NULL DEFAULT 0,
    last_active_at REAL,
    last_action TEXT NOT NULL DEFAULT '',
    blind_done INTEGER NOT NULL DEFAULT 0,
    blind_submitted_at REAL,
    blind_summary TEXT NOT NULL DEFAULT '',
    done INTEGER NOT NULL DEFAULT 0,
    final_summary TEXT NOT NULL DEFAULT '',
    excluded_at REAL,
    PRIMARY KEY (room_id, participant_id),
    UNIQUE (room_id, seat),
    FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS entries (
    id TEXT NOT NULL,
    room_id TEXT NOT NULL,
    parent_id TEXT,
    author_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT '',
    stance TEXT NOT NULL DEFAULT '',
    target_id TEXT,
    title TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    refs_json TEXT NOT NULL DEFAULT '[]',
    tags_json TEXT NOT NULL DEFAULT '[]',
    origin_phase TEXT NOT NULL,
    client_msg_id TEXT,
    seq INTEGER NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (room_id, id),
    FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_entries_room_seq ON entries(room_id, seq);
CREATE INDEX IF NOT EXISTS idx_entries_room_parent ON entries(room_id, parent_id, seq);
CREATE UNIQUE INDEX IF NOT EXISTS idx_entries_client_msg
    ON entries(room_id, author_id, client_msg_id)
    WHERE client_msg_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS op_receipts (
    room_id TEXT NOT NULL,
    participant_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    client_msg_id TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (room_id, participant_id, tool, client_msg_id),
    FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
);
"""


def default_db_path() -> Path:
    override = os.environ.get("DELIBERATION_DB_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return DEFAULT_DB_PATH


def connect_sqlite(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(
        str(db_path),
        timeout=10.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


@contextmanager
def _init_lock(db_path: Path) -> Iterator[None]:
    if _fcntl is None or str(db_path) == ":memory:":
        yield
        return
    lock_path = db_path.with_name(f"{db_path.name}.init.lock")
    with lock_path.open("a+") as lf:
        _fcntl.flock(lf.fileno(), _fcntl.LOCK_EX)
        try:
            yield
        finally:
            _fcntl.flock(lf.fileno(), _fcntl.LOCK_UN)


@contextmanager
def transaction(db_path: Path, *, write: bool = True) -> Iterator[sqlite3.Connection]:
    conn = connect_sqlite(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def init_schema(db_path: Path) -> None:
    """Initialize an empty database or upgrade a supported schema."""
    statements = [s.strip() for s in SCHEMA_SQL.split(";") if s.strip()]
    with _init_lock(db_path):
        for attempt in range(1, 11):
            conn: sqlite3.Connection | None = None
            try:
                conn = connect_sqlite(db_path)
                conn.execute("BEGIN IMMEDIATE")
                version = int(conn.execute("PRAGMA user_version;").fetchone()[0])
                if version > SCHEMA_VERSION:
                    raise RuntimeError(
                        f"{db_path} has user_version={version}, newer than supported version {SCHEMA_VERSION}."
                    )
                if version == 0:
                    table = conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' LIMIT 1"
                    ).fetchone()
                    if table is not None:
                        raise RuntimeError(
                            f"Cannot initialize {db_path} with user_version=0 and existing table {table['name']!r}."
                        )
                elif version < SCHEMA_VERSION:
                    if version < 2:
                        cols = {
                            str(r["name"])
                            for r in conn.execute("PRAGMA table_info(entries)").fetchall()
                        }
                        if "tags_json" not in cols:
                            conn.execute(
                                "ALTER TABLE entries ADD COLUMN tags_json TEXT NOT NULL DEFAULT '[]'"
                            )
                    if version < 3:
                        pcols = {
                            str(r["name"])
                            for r in conn.execute("PRAGMA table_info(participants)").fetchall()
                        }
                        if "blind_submitted_at" not in pcols:
                            conn.execute(
                                "ALTER TABLE participants ADD COLUMN blind_submitted_at REAL"
                            )
                    if version < 4:
                        conn.execute("ALTER TABLE rooms ADD COLUMN require_review INTEGER NOT NULL DEFAULT 0")
                        conn.execute("ALTER TABLE rooms ADD COLUMN review_json TEXT")
                for stmt in statements:
                    conn.execute(stmt)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")
                conn.execute("COMMIT")
                if str(db_path) != ":memory:":
                    conn.execute("PRAGMA journal_mode=WAL;")
                return
            except sqlite3.OperationalError as err:
                if conn is not None and conn.in_transaction:
                    conn.execute("ROLLBACK")
                msg = str(err).lower()
                if attempt < 10 and ("locked" in msg or "busy" in msg):
                    time.sleep(min(0.5, 0.04 * attempt))
                    continue
                raise
            except Exception:
                if conn is not None and conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                if conn is not None:
                    conn.close()
