"""Text and URL normalization.

- clean_snippet: plain text, at most SNIPPET_MAX characters (red line).
- canonical_url: strips tracking parameters so the same article is not stored twice.
- normalize_title: comparison form for clustering (Arabic and English rules).
"""
import html
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SNIPPET_MAX = 300
_ELLIPSIS = "…"

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

# Query parameters that only track the click, never identify the article.
_TRACKING_PREFIXES = ("utm_", "at_")
_TRACKING_KEYS = {"traffic_source", "fbclid", "gclid", "ocid", "cmpid", "xtor", "maca"}


def clean_text(raw: str | None) -> str:
    if not raw:
        return ""
    text = _TAG_RE.sub(" ", raw)
    text = html.unescape(text)
    text = text.replace("\xa0", " ")
    return _WS_RE.sub(" ", text).strip()


def clean_snippet(raw: str | None, limit: int = SNIPPET_MAX) -> str | None:
    """Plain-text snippet of at most `limit` characters, cut at a word boundary."""
    text = clean_text(raw)
    if not text:
        return None
    if len(text) <= limit:
        return text
    cut = text[: limit - len(_ELLIPSIS)]
    space = cut.rfind(" ")
    if space > limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ،,.;:-") + _ELLIPSIS


def canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith(_TRACKING_PREFIXES) and k.lower() not in _TRACKING_KEYS
    ]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, urlencode(query), ""))


# --- Title normalization for clustering -------------------------------------

_AR_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭ]")
_AR_TATWEEL = "ـ"
_AR_MAP = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
    "ى": "ي",
    "ة": "ه",
    "ؤ": "و", "ئ": "ي",
})
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)


def normalize_title(title: str, lang: str) -> str:
    text = clean_text(title)
    text = unicodedata.normalize("NFKC", text)
    if lang == "ar":
        text = _AR_DIACRITICS.sub("", text).replace(_AR_TATWEEL, "")
        text = text.translate(_AR_MAP)
    else:
        # Drop Latin accents so "Niño" == "Nino" (Arabic marks are handled above).
        text = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))
        text = text.lower()
    text = _PUNCT_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).strip()
