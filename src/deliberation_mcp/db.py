"""SQLite WAL schema, forward-compatible upgrades, cold-start locking, and transaction helpers."""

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

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    topic TEXT NOT NULL,
    mode TEXT NOT NULL,
    context_paths_json TEXT NOT NULL,
    rubric_json TEXT NOT NULL,
    threat_model TEXT NOT NULL DEFAULT '',
    non_goals_json TEXT NOT NULL DEFAULT '[]',
    max_claim_rounds INTEGER NOT NULL DEFAULT 4,
    translation_lang TEXT NOT NULL DEFAULT 'zh-CN',
    translation_seq INTEGER NOT NULL DEFAULT 0,
    anonymous INTEGER NOT NULL,
    phase TEXT NOT NULL,
    max_rounds INTEGER NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    claim_counter INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    unlocked_at REAL,
    unlocked_seq INTEGER,
    unlock_reason TEXT,
    finalized_at REAL,
    verdict_json TEXT,
    human_signoff_summary TEXT NOT NULL DEFAULT '',
    human_signed_off_at REAL
);

CREATE TABLE IF NOT EXISTS participants (
    room_id TEXT NOT NULL,
    participant_id TEXT NOT NULL,
    seat TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    stance TEXT NOT NULL DEFAULT 'neutral',
    model TEXT NOT NULL DEFAULT '',
    reasoning_effort TEXT NOT NULL DEFAULT '',
    blind_committed INTEGER NOT NULL DEFAULT 0,
    blind_score REAL,
    blind_summary TEXT,
    clean_attestation_json TEXT NOT NULL DEFAULT '[]',
    blind_committed_at REAL,
    excluded_at REAL,
    cross_exam_done INTEGER NOT NULL DEFAULT 0,
    cross_exam_score REAL,
    cross_exam_summary TEXT,
    cross_exam_priorities_json TEXT,
    cross_exam_priority_ids_json TEXT,
    cross_exam_decision_votes_json TEXT,
    cross_exam_done_at REAL,
    PRIMARY KEY (room_id, participant_id),
    UNIQUE (room_id, seat),
    FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS claims (
    room_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    author_participant_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    original_severity TEXT NOT NULL,
    track TEXT NOT NULL DEFAULT 'architecture',
    original_track TEXT NOT NULL DEFAULT 'architecture',
    effort TEXT NOT NULL DEFAULT 'm',
    confidence REAL NOT NULL DEFAULT 0.8,
    title TEXT NOT NULL,
    statement TEXT NOT NULL,
    grounding_json TEXT NOT NULL,
    options_json TEXT NOT NULL,
    mitigation TEXT NOT NULL DEFAULT '',
    origin_phase TEXT NOT NULL,
    status TEXT NOT NULL,
    merged_into_claim_id TEXT,
    created_seq INTEGER NOT NULL,
    updated_seq INTEGER NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (room_id, claim_id),
    FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    actor_participant_id TEXT NOT NULL,
    action TEXT NOT NULL,
    challenge_reason TEXT,
    note TEXT NOT NULL,
    grounding_json TEXT NOT NULL,
    refuted_by_action_id INTEGER,
    target_claim_id TEXT,
    confidence REAL,
    proposed_severity TEXT,
    proposed_track TEXT,
    updated_mitigation TEXT,
    idempotency_key TEXT,
    payload_hash TEXT,
    receipt_json TEXT,
    seq INTEGER NOT NULL,
    created_at REAL NOT NULL,
    FOREIGN KEY (room_id, claim_id) REFERENCES claims(room_id, claim_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS translations (
    room_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    target_lang TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    fields_json TEXT NOT NULL,
    translator_model TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (room_id, entity_type, entity_id, target_lang),
    FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS human_signoffs (
    room_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    updated_by TEXT NOT NULL DEFAULT 'human',
    PRIMARY KEY (room_id, claim_id),
    FOREIGN KEY (room_id, claim_id) REFERENCES claims(room_id, claim_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_claims_room_seq ON claims(room_id, updated_seq);
CREATE INDEX IF NOT EXISTS idx_actions_room_claim ON actions(room_id, claim_id, id);
CREATE INDEX IF NOT EXISTS idx_actions_room_seq ON actions(room_id, seq);
CREATE INDEX IF NOT EXISTS idx_translations_room_lang ON translations(room_id, target_lang);
CREATE INDEX IF NOT EXISTS idx_human_signoffs_room ON human_signoffs(room_id);
"""

# Forward-compatible column upgrades for existing local DBs created with earlier schemas.
COLUMN_UPGRADES: list[tuple[str, str, str]] = [
    ("rooms", "threat_model", "TEXT NOT NULL DEFAULT ''"),
    ("rooms", "non_goals_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("rooms", "max_claim_rounds", "INTEGER NOT NULL DEFAULT 4"),
    ("rooms", "translation_lang", "TEXT NOT NULL DEFAULT 'zh-CN'"),
    ("rooms", "translation_seq", "INTEGER NOT NULL DEFAULT 0"),
    ("rooms", "unlocked_seq", "INTEGER"),
    ("rooms", "human_signoff_summary", "TEXT NOT NULL DEFAULT ''"),
    ("rooms", "human_signed_off_at", "REAL"),
    ("participants", "stance", "TEXT NOT NULL DEFAULT 'neutral'"),
    ("participants", "reasoning_effort", "TEXT NOT NULL DEFAULT ''"),
    ("participants", "clean_attestation_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("participants", "excluded_at", "REAL"),
    ("participants", "cross_exam_priority_ids_json", "TEXT"),
    ("participants", "cross_exam_decision_votes_json", "TEXT"),
    ("claims", "confidence", "REAL NOT NULL DEFAULT 0.8"),
    ("claims", "merged_into_claim_id", "TEXT"),
    ("actions", "challenge_reason", "TEXT"),
    ("actions", "target_claim_id", "TEXT"),
    ("actions", "confidence", "REAL"),
    ("actions", "idempotency_key", "TEXT"),
    ("actions", "payload_hash", "TEXT"),
    ("actions", "receipt_json", "TEXT"),
]

POST_UPGRADE_INDEX_SQL: list[str] = [
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_actions_idempotency "
        "ON actions(room_id, actor_participant_id, idempotency_key) "
        "WHERE idempotency_key IS NOT NULL"
    ),
]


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
def init_lock(db_path: Path) -> Iterator[None]:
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
    statements = [stmt.strip() for stmt in SCHEMA_SQL.split(";") if stmt.strip()]
    max_attempts = 10
    with init_lock(db_path):
        for attempt in range(1, max_attempts + 1):
            conn: sqlite3.Connection | None = None
            try:
                conn = sqlite3.connect(
                    str(db_path),
                    timeout=10.0,
                    isolation_level=None,
                    check_same_thread=False,
                )
                conn.row_factory = sqlite3.Row
                # Always set busy_timeout BEFORE any write pragma such as journal_mode=WAL.
                conn.execute("PRAGMA busy_timeout=10000;")
                if str(db_path) != ":memory:":
                    conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA foreign_keys=ON;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                conn.execute("BEGIN IMMEDIATE")
                for stmt in statements:
                    conn.execute(stmt)
                for table, col, ddl in COLUMN_UPGRADES:
                    existing = {
                        str(r["name"])
                        for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
                    }
                    if col not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                for idx_stmt in POST_UPGRADE_INDEX_SQL:
                    conn.execute(idx_stmt)
                conn.execute("COMMIT")
                return
            except sqlite3.OperationalError as err:
                if conn is not None and conn.in_transaction:
                    conn.execute("ROLLBACK")
                msg = str(err).lower()
                if attempt < max_attempts and ("locked" in msg or "busy" in msg):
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
