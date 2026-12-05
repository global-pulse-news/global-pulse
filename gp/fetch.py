"""Fetch RSS sources with conditional requests and backoff, and store articles."""
import calendar
import json
import sqlite3
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import feedparser

from .db import RETENTION
from .normalize import canonical_url, clean_snippet, clean_text
from .timeutil import from_iso, to_iso, utcnow

USER_AGENT = "GlobalPulse/0.1 (news aggregator prototype)"
TIMEOUT_S = 20
MAX_BACKOFF_HOURS = 24


@dataclass
class Source:
    id: str
    name: str
    lang: str
    url: str
    owner: str = ""
    funding: str = ""


@dataclass
class Response:
    status: int
    headers: dict
    body: bytes


HttpGet = Callable[[str, dict], Response]


def load_sources(path: str | Path) -> list[Source]:
    return [Source(**s) for s in json.loads(Path(path).read_text(encoding="utf-8"))]


def http_get(url: str, headers: dict) -> Response:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return Response(r.status, {k.lower(): v for k, v in r.headers.items()}, r.read())
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return Response(304, {k.lower(): v for k, v in e.headers.items()}, b"")
        raise


def backoff_hours(failures: int) -> int:
    return min(2 ** max(failures - 1, 0), MAX_BACKOFF_HOURS)


def _state(conn, source_id):
    row = conn.execute("SELECT * FROM source_state WHERE source_id = ?", (source_id,)).fetchone()
    if row is None:
        conn.execute("INSERT INTO source_state (source_id) VALUES (?)", (source_id,))
        conn.commit()  # must survive a rollback of a failed fetch
        row = conn.execute("SELECT * FROM source_state WHERE source_id = ?", (source_id,)).fetchone()
    return row


def _log(conn, src, now, status, count=0, error=None):
    conn.execute(
        "INSERT INTO fetch_log (source_name, fetched_at, status, item_count, error) VALUES (?, ?, ?, ?, ?)",
        (src.name, to_iso(now), status, count, (error or None) and error[:500]),
    )


def _published(entry) -> datetime | None:
    t = entry.get("published_parsed") or entry.get("updated_parsed")
    if not t:
        return None
    return datetime.fromtimestamp(calendar.timegm(t), tz=timezone.utc)


def store_entries(conn: sqlite3.Connection, src: Source, body: bytes, now: datetime) -> int:
    """Parse a feed body and insert new articles. Returns how many were newly stored."""
    feed = feedparser.parse(body)
    if feed.bozo and not feed.entries:
        raise ValueError(f"unparseable feed: {feed.get('bozo_exception')!r}")
    oldest = now - timedelta(days=RETENTION["articles"])
    stored = 0
    for e in feed.entries:
        title = clean_text(e.get("title"))
        link = e.get("link")
        if not title or not link:
            continue
        published = _published(e)
        if published and published < oldest:
            continue  # would be deleted by retention anyway (e.g. pinned evergreen items)
        cur = conn.execute(
            "INSERT OR IGNORE INTO articles (title, url, source_name, lang, snippet, published_at, fetched_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                title,
                canonical_url(link),
                src.name,
                src.lang,
                clean_snippet(e.get("summary") or e.get("description")),
                to_iso(published) if published else None,
                to_iso(now),
            ),
        )
        stored += cur.rowcount
    return stored


def fetch_source(conn: sqlite3.Connection, src: Source, now: datetime | None = None,
                 get: HttpGet = http_get) -> str:
    """Fetch one source. Returns the fetch_log status. Never raises for network/feed errors."""
    now = now or utcnow()
    st = _state(conn, src.id)
    if st["next_attempt_at"] and from_iso(st["next_attempt_at"]) > now:
        _log(conn, src, now, "skipped_backoff")
        conn.commit()
        return "skipped_backoff"

    headers = {}
    if st["etag"]:
        headers["If-None-Match"] = st["etag"]
    if st["last_modified"]:
        headers["If-Modified-Since"] = st["last_modified"]

    try:
        resp = get(src.url, headers)
        if resp.status == 304:
            status, count = "not_modified", 0
        elif resp.status == 200:
            count = store_entries(conn, src, resp.body, now)
            status = "ok"
        else:
            raise RuntimeError(f"HTTP {resp.status}")
    except Exception as exc:  # network, HTTP, parse — all count as a failed attempt
        conn.rollback()
        failures = st["consecutive_failures"] + 1
        conn.execute(
            "UPDATE source_state SET consecutive_failures = ?, next_attempt_at = ? WHERE source_id = ?",
            (failures, to_iso(now + timedelta(hours=backoff_hours(failures))), src.id),
        )
        _log(conn, src, now, "error", error=f"{type(exc).__name__}: {exc}")
        conn.commit()
        return "error"

    conn.execute(
        "UPDATE source_state SET etag = COALESCE(?, etag), last_modified = COALESCE(?, last_modified),"
        " consecutive_failures = 0, next_attempt_at = NULL WHERE source_id = ?",
        (resp.headers.get("etag"), resp.headers.get("last-modified"), src.id),
    )
    _log(conn, src, now, status, count)
    conn.commit()
    return status


def fetch_all(conn: sqlite3.Connection, sources: list[Source], now: datetime | None = None,
              get: HttpGet = http_get) -> dict[str, str]:
    now = now or utcnow()
    return {s.id: fetch_source(conn, s, now, get) for s in sources}
