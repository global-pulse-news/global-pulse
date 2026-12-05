"""SQLite connection, schema setup and retention cleanup."""
import sqlite3
from datetime import datetime
from pathlib import Path

from .timeutil import iso_ago, utcnow

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

# Red-line retention periods, in days.
RETENTION = {"articles": 30, "stories": 90, "fetch_log": 14}


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.commit()


def cleanup(conn: sqlite3.Connection, now: datetime | None = None) -> dict[str, int]:
    """Delete rows older than the retention periods. Returns deleted counts per table."""
    now = now or utcnow()
    deleted = {}
    with conn:
        deleted["articles"] = conn.execute(
            "DELETE FROM articles WHERE fetched_at < ?",
            (iso_ago(now, days=RETENTION["articles"]),),
        ).rowcount
        before = conn.execute("SELECT COUNT(*) FROM story_sources").fetchone()[0]
        deleted["stories"] = conn.execute(
            "DELETE FROM stories WHERE last_seen < ?",
            (iso_ago(now, days=RETENTION["stories"]),),
        ).rowcount
        # ON DELETE CASCADE removes the story's sources; this also clears any orphans.
        conn.execute("DELETE FROM story_sources WHERE story_id NOT IN (SELECT id FROM stories)")
        deleted["story_sources"] = before - conn.execute("SELECT COUNT(*) FROM story_sources").fetchone()[0]
        deleted["fetch_log"] = conn.execute(
            "DELETE FROM fetch_log WHERE fetched_at < ?",
            (iso_ago(now, days=RETENTION["fetch_log"]),),
        ).rowcount
    return deleted


def vacuum(conn: sqlite3.Connection) -> None:
    """Shrink the file after deletes so the committed db stays small."""
    conn.execute("VACUUM")
