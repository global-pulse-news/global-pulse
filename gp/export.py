"""Export ranked stories, side-by-side source headlines, and health metrics to JSON."""
from collections import defaultdict
import json
from pathlib import Path
import sqlite3

from .iptc import TOP_LEVEL
from .timeutil import to_iso, utcnow


def _load_source_meta(sources_path: str | Path | None) -> list[dict]:
    if not sources_path:
        return []
    path = Path(sources_path)
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def build_export_payload(
    conn: sqlite3.Connection,
    sources_path: str | Path | None = "sources.json",
    limit_per_lang: int = 100,
) -> dict:
    raw_sources = _load_source_meta(sources_path)
    meta_by_name: dict[str, dict] = {}
    for s in raw_sources:
        name = (s.get("name") or "").strip()
        if not name:
            continue
        meta_by_name[name] = {
            "id": (s.get("id") or "").strip(),
            "name": name,
            "lang": (s.get("lang") or "").strip(),
            "owner": (s.get("owner") or name).strip(),
            "funding": (s.get("funding") or "").strip().lower(),
        }

    total_articles = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
    stats_by_lang = {
        "ar": {"total": 0, "multi": 0, "unclassified": 0},
        "en": {"total": 0, "multi": 0, "unclassified": 0},
    }
    for r in conn.execute(
        """
        SELECT
            lang,
            COUNT(*) AS total,
            SUM(CASE WHEN source_count >= 2 THEN 1 ELSE 0 END) AS multi,
            SUM(CASE WHEN iptc_code IS NULL THEN 1 ELSE 0 END) AS unclass
        FROM stories
        GROUP BY lang
        """
    ).fetchall():
        stats_by_lang[r["lang"]] = {
            "total": r["total"] or 0,
            "multi": r["multi"] or 0,
            "unclassified": r["unclass"] or 0,
        }

    latest_fetches: dict[str, dict] = {}
    for f in conn.execute(
        """
        SELECT f.source_name, f.status, f.item_count, f.fetched_at, f.error
        FROM fetch_log f
        INNER JOIN (
            SELECT source_name, MAX(id) AS max_id
            FROM fetch_log
            GROUP BY source_name
        ) latest ON f.id = latest.max_id
        ORDER BY f.source_name ASC
        """
    ).fetchall():
        latest_fetches[f["source_name"]] = {
            "status": f["status"],
            "item_count": f["item_count"],
            "fetched_at": f["fetched_at"],
            "error": (f["error"] or "")[:160],
        }

    sources_list = []
    seen_source_names: set[str] = set()
    for name in sorted(meta_by_name.keys()):
        seen_source_names.add(name)
        m = meta_by_name[name]
        lf = latest_fetches.get(name, {})
        sources_list.append({
            "id": m["id"],
            "name": name,
            "lang": m["lang"],
            "owner": m["owner"],
            "funding": m["funding"],
            "status": lf.get("status", "unknown"),
            "item_count": lf.get("item_count", 0),
            "fetched_at": lf.get("fetched_at"),
            "error": lf.get("error", ""),
        })
    for name, lf in sorted(latest_fetches.items()):
        if name in seen_source_names:
            continue
        sources_list.append({
            "id": "",
            "name": name,
            "lang": "",
            "owner": name,
            "funding": "",
            "status": lf["status"],
            "item_count": lf["item_count"],
            "fetched_at": lf["fetched_at"],
            "error": lf["error"],
        })

    story_rows = []
    for lang in ("ar", "en"):
        rows = conn.execute(
            """
            SELECT id, lang, rep_title, iptc_code, source_count,
                   importance, rank_reason, first_seen, last_seen
            FROM stories
            WHERE lang = ?
            ORDER BY importance DESC, source_count DESC, last_seen DESC, id DESC
            LIMIT ?
            """,
            (lang, limit_per_lang),
        ).fetchall()
        story_rows.extend(rows)

    story_ids = [r["id"] for r in story_rows]
    coverage_by_story: dict[int, list[dict]] = defaultdict(list)
    if story_ids:
        placeholders = ",".join("?" for _ in story_ids)
        src_rows = conn.execute(
            f"""
            SELECT story_id, source_name, url, title, published_at
            FROM story_sources
            WHERE story_id IN ({placeholders})
            ORDER BY source_name ASC, published_at DESC
            """,
            story_ids,
        ).fetchall()

        seen_pair: set[tuple[int, str]] = set()
        for sr in src_rows:
            key = (sr["story_id"], sr["source_name"])
            if key in seen_pair:
                continue
            seen_pair.add(key)
            meta = meta_by_name.get(sr["source_name"], {})
            coverage_by_story[sr["story_id"]].append({
                "name": sr["source_name"],
                "title": sr["title"],
                "url": sr["url"],
                "published_at": sr["published_at"],
                "owner": meta.get("owner") or sr["source_name"],
                "funding": meta.get("funding") or "",
            })

    stories_out = []
    for r in story_rows:
        stories_out.append({
            "id": r["id"],
            "lang": r["lang"],
            "title": r["rep_title"],
            "iptc_code": r["iptc_code"],
            "source_count": r["source_count"],
            "importance": round(float(r["importance"] or 0.0), 4),
            "rank_reason": r["rank_reason"] or "",
            "first_seen": r["first_seen"],
            "last_seen": r["last_seen"],
            "sources": coverage_by_story.get(r["id"], []),
        })

    topics = {
        code: {"en": en_label, "ar": ar_label}
        for code, (en_label, ar_label) in TOP_LEVEL.items()
    }

    total_stories = stats_by_lang["ar"]["total"] + stats_by_lang["en"]["total"]
    total_multi = stats_by_lang["ar"]["multi"] + stats_by_lang["en"]["multi"]
    total_unclass = stats_by_lang["ar"]["unclassified"] + stats_by_lang["en"]["unclassified"]

    return {
        "generated_at": to_iso(utcnow()),
        "stats": {
            "articles": total_articles,
            "stories": total_stories,
            "multi_source": total_multi,
            "unclassified": total_unclass,
            "sources_count": len(sources_list),
            "by_lang": stats_by_lang,
        },
        "topics": topics,
        "sources": sources_list,
        "stories": stories_out,
    }


def export_json(
    conn: sqlite3.Connection,
    out_path: str | Path = "docs/data.json",
    sources_path: str | Path | None = "sources.json",
    limit_per_lang: int = 100,
) -> dict[str, int]:
    payload = build_export_payload(
        conn, sources_path=sources_path, limit_per_lang=limit_per_lang
    )
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return {"stories": len(payload["stories"]), "sources": len(payload["sources"])}