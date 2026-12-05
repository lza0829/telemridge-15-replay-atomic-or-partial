from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from app.config import DB_PATH


def connect() -> sqlite3.Connection:
    db_file = Path(DB_PATH)
    if db_file.parent and str(db_file.parent) not in ("", "."):
        db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS devices(
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL UNIQUE,
          online TEXT NOT NULL DEFAULT '是',
          last_seen TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS policy(
          id INTEGER PRIMARY KEY CHECK(id=1),
          buffer_cap INTEGER NOT NULL,
          soft_water INTEGER NOT NULL,
          hard_water INTEGER NOT NULL,
          backpressure TEXT NOT NULL,
          downsample_n INTEGER NOT NULL,
          replay_window_sec INTEGER NOT NULL,
          frozen TEXT NOT NULL DEFAULT '否'
        );
        CREATE TABLE IF NOT EXISTS buffer_rows(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          device_id INTEGER NOT NULL,
          seq INTEGER NOT NULL,
          payload TEXT NOT NULL,
          status TEXT NOT NULL,
          at TEXT NOT NULL,
          UNIQUE(device_id, seq)
        );
        CREATE TABLE IF NOT EXISTS disconnects(
          device_id INTEGER PRIMARY KEY,
          since TEXT,
          pending INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS acks(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          device_id INTEGER NOT NULL,
          seq INTEGER NOT NULL,
          cloud_ref TEXT NOT NULL,
          chen TEXT,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS replay_batches(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          chen TEXT NOT NULL UNIQUE,
          device_id INTEGER NOT NULL,
          mode TEXT NOT NULL,
          outcome TEXT NOT NULL,
          total INTEGER NOT NULL DEFAULT 0,
          committed INTEGER NOT NULL DEFAULT 0,
          failed_n INTEGER NOT NULL DEFAULT 0,
          success_seqs TEXT NOT NULL DEFAULT '[]',
          failed_seqs TEXT NOT NULL DEFAULT '[]',
          failed_detail TEXT NOT NULL DEFAULT '[]',
          pre_fp TEXT NOT NULL DEFAULT '',
          post_fp TEXT NOT NULL DEFAULT '',
          pre_count INTEGER NOT NULL DEFAULT 0,
          post_count INTEGER NOT NULL DEFAULT 0,
          backlog_before INTEGER NOT NULL DEFAULT 0,
          backlog_after INTEGER NOT NULL DEFAULT 0,
          ack_before INTEGER NOT NULL DEFAULT 0,
          ack_after INTEGER NOT NULL DEFAULT 0,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS half_ingest(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          device_id INTEGER NOT NULL,
          payload TEXT NOT NULL,
          status TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS events(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          device_id INTEGER,
          kind TEXT NOT NULL,
          detail TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS verify_proj(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          kind TEXT NOT NULL,
          projection TEXT NOT NULL,
          at TEXT NOT NULL
        );
        """
    )
    # 旧库增量迁移：acks 补传辰列（新库已在上方建出）
    ack_cols = {r["name"] for r in conn.execute("PRAGMA table_info(acks)").fetchall()}
    if "chen" not in ack_cols:
        conn.execute("ALTER TABLE acks ADD COLUMN chen TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_replay_batches_device ON replay_batches(device_id, id)"
    )
