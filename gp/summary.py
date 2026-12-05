"""Generate a Markdown dashboard for GITHUB_STEP_SUMMARY from global_pulse.db."""
from collections import defaultdict
from datetime import datetime, timezone
import sqlite3

STATUS_BADGE = {
    "ok": "✅ ok",
    "not_modified": "➖ not_modified",
    "error": "❌ error",
    "skipped_backoff": "⏸️ skipped_backoff",
}


def _esc(text: str | None) -> str:
    if not text:
        return ""
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _esc_label(text: str) -> str:
    return _esc(text).replace("[", "(").replace("]", ")")


def _esc_url(url: str) -> str:
    return url.strip().replace(" ", "%20").replace(")", "%29")


def _fmt_time(ts: str | None) -> str:
    if not ts:
        return "-"
    return ts[:16].replace("T", " ") + " UTC"


def _fetch_story_links(conn: sqlite3.Connection, story_ids: list[int]) -> dict[int, list[str]]:
    if not story_ids:
        return {}
    placeholders = ",".join("?" for _ in story_ids)
    rows = conn.execute(
        f"""
        SELECT story_id, source_name, url
        FROM story_sources
        WHERE story_id IN ({placeholders})
        ORDER BY source_name ASC, published_at DESC
        """,
        story_ids,
    ).fetchall()

    seen: set[tuple[int, str]] = set()
    links: dict[int, list[str]] = defaultdict(list)
    for r in rows:
        key = (r["story_id"], r["source_name"])
        if key in seen:
            continue
        seen.add(key)
        links[r["story_id"]].append(f"[{_esc_label(r['source_name'])}]({_esc_url(r['url'])})")
    return links


def _render_stories_table(
    conn: sqlite3.Connection, lang: str, heading: str, limit: int
) -> list[str]:
    rows = conn.execute(
        """
        SELECT id, rep_title, iptc_code, source_count, importance, rank_reason, last_seen
        FROM stories
        WHERE lang = ?
        ORDER BY importance DESC, source_count DESC, last_seen DESC, id DESC
        LIMIT ?
        """,
        (lang, limit),
    ).fetchall()

    lines = [f"### {heading}", ""]
    if not rows:
        lines.append("_لا توجد قصص بعد في هذه اللغة._")
        lines.append("")
        return lines

    links = _fetch_story_links(conn, [r["id"] for r in rows])
    lines.append("| # | الأهمية | العنوان | التصنيف | المصادر | آخر تحديث |")
    lines.append("|---:|---:|---|---:|---|---|")
    for idx, r in enumerate(rows, 1):
        cat = _esc(r["iptc_code"]) or "غير مصنّف"
        src_links = " • ".join(links.get(r["id"], [])) or "-"
        imp = f"**{r['importance']:.2f}**"
        lines.append(
            f"| {idx} | {imp} | {_esc(r['rep_title'])} | `{cat}` | "
            f"**{r['source_count']}** ({src_links}) | {_fmt_time(r['last_seen'])} |"
        )
    lines.append("")

    reasons = [r for r in rows[:10] if r["rank_reason"]]
    if reasons:
        lines.append("<details>")
        lines.append(f"<summary>تفاصيل معادلة الترتيب لأبرز {len(reasons)} قصص ({lang})</summary>")
        lines.append("")
        lines.append("| العنوان | سبب الترتيب |")
        lines.append("|---|---|")
        for r in reasons:
            lines.append(f"| {_esc(r['rep_title'])[:70]} | `{_esc(r['rank_reason'])}` |")
        lines.append("")
        lines.append("</details>")
        lines.append("")

    return lines


def build_summary(conn: sqlite3.Connection, limit: int = 15) -> str:
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    total_articles = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]

    stats = {"ar": {"total": 0, "multi": 0, "unclass": 0}, "en": {"total": 0, "multi": 0, "unclass": 0}}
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
        stats[r["lang"]] = {
            "total": r["total"] or 0,
            "multi": r["multi"] or 0,
            "unclass": r["unclass"] or 0,
        }

    total_stories = stats["ar"]["total"] + stats["en"]["total"]
    multi_stories = stats["ar"]["multi"] + stats["en"]["multi"]
    unclass_stories = stats["ar"]["unclass"] + stats["en"]["unclass"]

    lines = [
        f"## Global Pulse — ملخص التشغيل ({now_str})",
        "",
        "| المؤشر | الإجمالي | العربية (`ar`) | الإنجليزية (`en`) |",
        "|---|---:|---:|---:|",
        f"| المقالات المخزّنة | **{total_articles}** | - | - |",
        f"| القصص المجمّعة | **{total_stories}** | {stats['ar']['total']} | {stats['en']['total']} |",
        f"| قصص متعددة المصادر (≥ 2) | **{multi_stories}** | {stats['ar']['multi']} | {stats['en']['multi']} |",
        f"| قصص غير مصنّفة (للمراجعة) | **{unclass_stories}** | {stats['ar']['unclass']} | {stats['en']['unclass']} |",
        "",
        "### حالة المصادر في آخر جلب",
        "",
        "| المصدر | الحالة | العناصر | وقت الجلب | ملاحظات / خطأ |",
        "|---|---|---:|---|---|",
    ]

    fetches = conn.execute(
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
    ).fetchall()

    if fetches:
        for f in fetches:
            badge = STATUS_BADGE.get(f["status"], _esc(f["status"]))
            err = _esc(f["error"])[:120] if f["error"] else "-"
            lines.append(
                f"| {_esc(f['source_name'])} | {badge} | {f['item_count']} | "
                f"{_fmt_time(f['fetched_at'])} | {err} |"
            )
    else:
        lines.append("| - | لا توجد سجلات جلب بعد | 0 | - | - |")

    lines.append("")
    lines.extend(_render_stories_table(conn, "ar", f"أبرز القصص العربية (أعلى {limit})", limit))
    lines.extend(_render_stories_table(conn, "en", f"أبرز القصص الإنجليزية (أعلى {limit})", limit))

    cats = conn.execute(
        """
        SELECT COALESCE(iptc_code, 'غير مصنّف') AS cat, COUNT(*) AS cnt
        FROM stories
        GROUP BY cat
        ORDER BY cnt DESC, cat ASC
        """
    ).fetchall()

    if cats:
        lines.append("<details>")
        lines.append("<summary>توزيع القصص حسب التصنيف (IPTC)</summary>")
        lines.append("")
        lines.append("| التصنيف | عدد القصص |")
        lines.append("|---|---:|")
        for c in cats:
            lines.append(f"| `{_esc(c['cat'])}` | {c['cnt']} |")
        lines.append("")
        lines.append("</details>")
        lines.append("")

    unclass_rows = conn.execute(
        """
        SELECT lang, rep_title, source_count, last_seen
        FROM review_unclassified
        LIMIT 70
        """
    ).fetchall()

    if unclass_rows:
        lines.append("<details>")
        lines.append(f"<summary>قصص غير مصنّفة للمراجعة ({len(unclass_rows)})</summary>")
        lines.append("")
        lines.append("| اللغة | المصادر | العنوان | آخر تحديث |")
        lines.append("|---|---:|---|---|")
        for u in unclass_rows:
            lines.append(
                f"| `{_esc(u['lang'])}` | {u['source_count']} | {_esc(u['rep_title'])} | {_fmt_time(u['last_seen'])} |"
            )
        lines.append("")
        lines.append("</details>")
        lines.append("")

    return "\n".join(lines)
