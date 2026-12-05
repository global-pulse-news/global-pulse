"""Validate a "new source" request from a GitHub issue form and add it to sources.json.

  ISSUE_BODY=... python -m gp.addsource --sources sources.json --out reply.md
  exit 0 = added, 2 = rejected (reply.md says why; sources.json is untouched)
"""
import argparse
import json
import os
import re
import sys
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import feedparser

from .db import RETENTION
from .fetch import _published, http_get
from .normalize import clean_text
from .timeutil import utcnow

# Field labels, exactly as written in .github/ISSUE_TEMPLATE/add-source.yml
NAME, URL, LANG, OWNER, FUNDING = "اسم المصدر", "رابط خلاصة RSS", "لغة الأخبار", "المؤسسة المالكة", "نوع التمويل"
FUNDING_TYPES = ("public", "state_funded", "commercial", "foundation_nonprofit")
_ARABIC = re.compile(r"[ء-ي]")


class Rejected(Exception):
    pass


def parse_issue(body: str) -> dict[str, str]:
    """GitHub renders an issue form as "### Label", blank line, value."""
    fields = {}
    for block in re.split(r"^### +", (body or "").replace("\r\n", "\n"), flags=re.M)[1:]:
        label, _, value = block.partition("\n")
        value = value.strip()
        fields[label.strip()] = "" if value == "_No response_" else value
    return fields


def _same_url(a: str, b: str) -> bool:
    def key(u):
        p = urlsplit(u.strip())
        return (p.netloc.lower().removeprefix("www."), p.path.rstrip("/"), p.query)
    return key(a) == key(b)


def _new_id(url: str, lang: str, taken: set[str]) -> str:
    labels = [x for x in (urlsplit(url).hostname or "source").split(".")
              if x not in ("www", "feeds", "feed", "rss")]
    base = re.sub(r"[^a-z0-9]", "", labels[0].lower() if labels else "") or "source"
    sid, n = f"{base}_{lang}", 2
    while sid in taken:
        sid, n = f"{base}{n}_{lang}", n + 1
    return sid


def check_feed(url: str, lang: str, get=http_get, now=None) -> int:
    """Return the number of usable recent items, or raise Rejected."""
    try:
        resp = get(url, {})
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
    except Exception as exc:
        raise Rejected(f"تعذّر فتح الرابط ({type(exc).__name__}: {str(exc)[:150]}).") from exc
    oldest = (now or utcnow()) - timedelta(days=RETENTION["articles"])
    titles = [clean_text(e.get("title")) for e in feedparser.parse(resp.body).entries
              if e.get("link") and (_published(e) is None or _published(e) >= oldest)]
    titles = [t for t in titles if t]
    if not titles:
        raise Rejected("الرابط ليس خلاصة RSS صالحة، أو لا خبر فيها خلال آخر 30 يوماً. "
                       "تأكد أنه رابط الخلاصة نفسها لا الصفحة الرئيسية.")
    arabic = sum(bool(_ARABIC.search(t)) for t in titles) / len(titles)
    if (lang == "ar" and arabic < 0.5) or (lang == "en" and arabic >= 0.5):
        raise Rejected("لغة عناوين الخلاصة لا تطابق اللغة التي اخترتها.")
    return len(titles)


def add_source(sources_path: str | Path, fields: dict, get=http_get, now=None) -> str:
    """Append the source and return a success message; raise Rejected otherwise."""
    path = Path(sources_path)
    sources = json.loads(path.read_text(encoding="utf-8"))
    name = " ".join(fields.get(NAME, "").split())
    url = fields.get(URL, "").strip()
    lang = fields.get(LANG, "").split(" ")[0]
    owner = " ".join(fields.get(OWNER, "").split())
    funding = fields.get(FUNDING, "").split(" ")[0]

    if not name or len(name) > 60:
        raise Rejected("اسم المصدر مطلوب، وبحد أقصى 60 حرفاً.")
    if not owner or len(owner) > 80:
        raise Rejected("اسم المؤسسة المالكة مطلوب، وبحد أقصى 80 حرفاً.")
    if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc or any(c.isspace() for c in url):
        raise Rejected("الرابط يجب أن يبدأ بـ https:// أو http:// دون فراغات.")
    if lang not in ("ar", "en"):
        raise Rejected("اللغة يجب أن تكون ar أو en.")
    if funding not in FUNDING_TYPES:
        raise Rejected("نوع التمويل غير معروف.")
    for s in sources:
        if s["name"].casefold() == name.casefold():
            raise Rejected(f"يوجد مصدر بالاسم نفسه: {s['name']}.")
        if _same_url(s["url"], url):
            raise Rejected(f"هذه الخلاصة مضافة مسبقاً باسم: {s['name']}.")
    # Reuse the existing spelling so ranking counts sister outlets as one owner.
    owner = next((s["owner"] for s in sources if s.get("owner", "").casefold() == owner.casefold()), owner)

    count = check_feed(url, lang, get, now)
    sid = _new_id(url, lang, {s["id"] for s in sources})
    sources.append({"id": sid, "name": name, "lang": lang, "url": url, "owner": owner, "funding": funding})
    text = json.dumps(sources, ensure_ascii=False, indent=2)
    path.write_text(text + "\n", encoding="utf-8")
    return (f"✅ أُضيف المصدر **{name}** (عدد الأخبار في الخلاصة: {count}). المالك المسجل: {owner}.\n\n"
            "بدأ تحديث الموقع الآن، ويظهر المصدر خلال دقيقتين تقريباً.")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="gp.addsource")
    p.add_argument("--sources", default="sources.json")
    p.add_argument("--out", required=True)
    args = p.parse_args(argv)
    try:
        message, code = add_source(args.sources, parse_issue(os.environ.get("ISSUE_BODY", ""))), 0
    except Rejected as exc:
        message, code = (f"❌ لم يُضف المصدر، ولم يتغيّر شيء.\n\n**السبب:** {exc}\n\n"
                         "لتصحيح الطلب عدّل نص هذه الصفحة (⋯ ثم Edit) واحفظ، فيُعاد الفحص."), 2
    Path(args.out).write_text(message + "\n", encoding="utf-8")
    print(message)
    return code


if __name__ == "__main__":
    sys.exit(main())
