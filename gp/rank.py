"""Deterministic, transparent story ranking (Phase 2). No language model.

Score formula:
  importance = coverage * diversity * recency

- coverage:  log2(1 + unique_owners) so independent corroboration matters
             without letting one media conglomerate or prolific outlet dominate.
- diversity: 1 + 0.15 * max(0, unique_funding_models - 1), capped at 1.45,
             rewarding stories covered across distinct funding backgrounds.
- recency:   0.5 ** (age_hours / HALF_LIFE_HOURS) based on `last_seen`.

Within a single story, sources are never ranked by outlet preference.
"""
from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime
import json
import math
from pathlib import Path
import sqlite3

from .timeutil import from_iso, utcnow

HALF_LIFE_HOURS = 12.0
DIVERSITY_STEP = 0.15
MAX_DIVERSITY_MULT = 1.45


def _field(obj, key: str) -> str:
    if isinstance(obj, Mapping):
        val = obj.get(key)
    else:
        val = getattr(obj, key, None)
    return str(val).strip() if val is not None else ""


def _source_meta_map(sources: list | str | Path | None) -> dict[str, dict[str, str]]:
    if not sources:
        return {}
    if isinstance(sources, (str, Path)):
        path = Path(sources)
        if not path.exists():
            return {}
        sources = json.loads(path.read_text(encoding="utf-8"))

    meta: dict[str, dict[str, str]] = {}
    for s in sources:
        name = _field(s, "name")
        if not name:
            continue
        meta[name] = {
            "owner": _field(s, "owner") or name,
            "funding": _field(s, "funding").lower(),
        }
    return meta


def score_story(
    source_names: set[str],
    last_seen: str,
    now: datetime,
    source_meta: dict[str, dict[str, str]],
    fallback_source_count: int = 0,
) -> tuple[float, str]:
    """Compute (importance, rank_reason) for a single story."""
    if source_names:
        src_count = len(source_names)
        owners = {source_meta.get(n, {}).get("owner") or n for n in source_names}
        owner_count = len(owners)
        fundings = {
            source_meta.get(n, {}).get("funding", "")
            for n in source_names
            if source_meta.get(n, {}).get("funding")
        }
        funding_count = len(fundings)
    else:
        src_count = max(0, int(fallback_source_count or 0))
        owner_count = src_count
        funding_count = 0

    coverage = math.log2(1 + owner_count) if owner_count > 0 else 0.0
    diversity = min(MAX_DIVERSITY_MULT, 1.0 + DIVERSITY_STEP * max(0, funding_count - 1))

    age_hours = max(0.0, (now - from_iso(last_seen)).total_seconds() / 3600.0)
    recency = 0.5 ** (age_hours / HALF_LIFE_HOURS)

    importance = round(coverage * diversity * recency, 4)
    reason = (
        f"sources={src_count} owners={owner_count} funding={funding_count} "
        f"age={age_hours:.1f}h | cov={coverage:.2f} div={diversity:.2f} rec={recency:.2f}"
    )
    return importance, reason


def rank(
    conn: sqlite3.Connection,
    sources: list | str | Path | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Recompute importance and rank_reason for all stored stories."""
    now = now or utcnow()
    meta = _source_meta_map(sources)

    by_story: dict[int, set[str]] = defaultdict(set)
    for row in conn.execute("SELECT story_id, source_name FROM story_sources"):
        by_story[row["story_id"]].add(row["source_name"])

    stories = conn.execute("SELECT id, last_seen, source_count FROM stories").fetchall()
    updates: list[tuple[float, str, int]] = []
    for s in stories:
        imp, reason = score_story(
            by_story.get(s["id"], set()),
            s["last_seen"],
            now,
            meta,
            fallback_source_count=s["source_count"],
        )
        updates.append((imp, reason, s["id"]))

    with conn:
        conn.executemany(
            "UPDATE stories SET importance = ?, rank_reason = ? WHERE id = ?",
            updates,
        )
    return {"ranked": len(updates)}