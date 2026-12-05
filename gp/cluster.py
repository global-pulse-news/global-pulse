"""Group articles into stories with TF-IDF cosine similarity on headlines and leads.

Rules (phase 1 decisions):
- Clustering is per language; an Arabic headline never joins an English story.
- An article joins a story only if the story's latest article is within
  WINDOW_HOURS of it (sliding) and the story's first article is within
  MAX_STORY_HOURS of it (hard cap). Otherwise it opens a new story.
- Similarity mixes two cosines: headline alone (TITLE_WEIGHT) and headline
  plus the first SNIPPET_CHARS characters of the snippet (the rest).
- An article joins the most similar eligible story when similarity >= threshold.
  The three numbers were set on 2026-12-05 from 30 hand-labelled borderline
  pairs (calibration/labelled-2026-12-05.csv).
- Changing CLUSTER_VERSION rebuilds the existing stories once.
- No language model is used.
"""
import math
import re
import sqlite3
from collections import Counter
from datetime import datetime, timedelta

from .normalize import normalize_title
from .timeutil import from_iso, to_iso, utcnow

THRESHOLD = 0.28
TITLE_WEIGHT = 0.25
SNIPPET_CHARS = 150  # the lead; later sentences add background shared by other events
CLUSTER_VERSION = 2  # 1 = headlines only
WINDOW_HOURS = 24
MAX_STORY_HOURS = 72
IDF_LOOKBACK_HOURS = 96  # headlines used to learn which words are common

# --- Tokenizing ---------------------------------------------------------------

# Written in normalized form (ى→ي, ة→ه, أإآ→ا) so they match normalize_title output.
AR_STOP = set("""
في من علي الي عن ان ما مع بعد قبل هذا هذه ذلك تلك التي الذي الذين او ثم كما لا لم لن قد
كل بين حول ضد عند منذ حتي اي هل كيف لماذا ماذا متي اين بعض غير خلال اثر وسط امام دون
يا هو هي هم نحن انت انه انها كان كانت يكون تكون له لها لهم به بها فيه فيها عليه عليها منه منها
""".split())

EN_STOP = set("""
a an the and or but of to in on at for from by with as is are was were be been being it its this that
these those after before over into about than then so not no new says say said will would could can
may might has have had do does did up out off how why what who when where which amid vs via
""".split())

_AR_PREFIXES = ("وال", "بال", "كال", "فال", "لل", "ال")
_AR_SUFFIXES = ("ها", "ان", "ات", "ون", "ين", "يه", "يا", "ه", "ي")
_EN_SUFFIX_RE = re.compile(r"(?<=[a-z]{3})(ies|es|s)$")


def _stem_ar(w: str) -> str:
    """Light stemming (in the spirit of Larkey's light10): strip common affixes, keep >= 2 letters."""
    if len(w) >= 4 and w.startswith("و"):
        w = w[1:]
    for p in _AR_PREFIXES:
        if w.startswith(p) and len(w) - len(p) >= 2:
            w = w[len(p):]
            break
    for s in _AR_SUFFIXES:
        if w.endswith(s) and len(w) - len(s) >= 3:
            w = w[: -len(s)]
            break
    return w


def _stem_en(w: str) -> str:
    if w.endswith("ss"):
        return w
    m = _EN_SUFFIX_RE.search(w)
    if not m:
        return w
    return w[: m.start()] + ("y" if m.group(1) == "ies" else "")


def tokens(title: str, lang: str) -> list[str]:
    words = normalize_title(title, lang).split()
    if lang == "ar":
        out = [_stem_ar(w) for w in words if w not in AR_STOP]
    else:
        out = [_stem_en(w) for w in words if w not in EN_STOP]
    return [w for w in out if len(w) >= 2 or w.isdigit()]


# --- TF-IDF -------------------------------------------------------------------

class Vectorizer:
    def __init__(self, docs: list[list[str]]):
        self.n = len(docs)
        self.df = Counter(t for d in docs for t in set(d))

    def idf(self, term: str) -> float:
        return math.log((1 + self.n) / (1 + self.df.get(term, 0))) + 1

    def vector(self, toks: list[str]) -> dict[str, float]:
        tf = Counter(toks)
        v = {t: (1 + math.log(c)) * self.idf(t) for t, c in tf.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {t: x / norm for t, x in v.items()}


def cosine(a: dict, b: dict) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(t, 0.0) for t, x in a.items())


def centroid(vectors: list[dict]) -> dict:
    acc = Counter()
    for v in vectors:
        acc.update(v)
    norm = math.sqrt(sum(x * x for x in acc.values())) or 1.0
    return {t: x / norm for t, x in acc.items()}


def _lead_tokens(row, lang: str) -> list[str]:
    return tokens(f'{row["title"]} {(row["snippet"] or "")[:SNIPPET_CHARS]}', lang)


class StoryVectorizer:
    """One unit vector per article whose cosine with another article equals
    TITLE_WEIGHT * cos(headlines) + (1 - TITLE_WEIGHT) * cos(headlines + leads).
    Rows need "title" and "snippet" (which may be NULL)."""

    def __init__(self, rows, lang: str):
        self.lang = lang
        self.titles = Vectorizer([tokens(r["title"], lang) for r in rows])
        self.leads = Vectorizer([_lead_tokens(r, lang) for r in rows])

    def vector(self, row) -> dict:
        wt, wl = math.sqrt(TITLE_WEIGHT), math.sqrt(1 - TITLE_WEIGHT)
        v = {("title", t): x * wt for t, x in self.titles.vector(tokens(row["title"], self.lang)).items()}
        v.update({("lead", t): x * wl for t, x in self.leads.vector(_lead_tokens(row, self.lang)).items()})
        return v


# --- Clustering ---------------------------------------------------------------

def _when(row) -> datetime:
    return from_iso(row["published_at"] or row["fetched_at"])


def _when_iso(row) -> str:
    return row["published_at"] or row["fetched_at"]


def cluster(conn: sqlite3.Connection, now: datetime | None = None,
            threshold: float = THRESHOLD) -> dict[str, int]:
    """Assign every unassigned article to a story. Returns counts of joined / new."""
    now = now or utcnow()
    stats = {"joined": 0, "new_stories": 0}
    _rebuild_if_outdated(conn)
    for lang in ("ar", "en"):
        _cluster_lang(conn, lang, now, threshold, stats)
    conn.commit()
    return stats


def _rebuild_if_outdated(conn):
    """Release the articles of stories built by an older method, so they are
    grouped again. A story that has lost any article to the 30-day cleanup is
    left as it is, because it could not be rebuilt in full."""
    if conn.execute("PRAGMA user_version").fetchone()[0] >= CLUSTER_VERSION:
        return
    stale = conn.execute(
        "SELECT id FROM stories WHERE id NOT IN ("
        " SELECT story_id FROM story_sources WHERE url NOT IN (SELECT url FROM articles))").fetchall()
    for s in stale:
        conn.execute("UPDATE articles SET story_id = NULL WHERE story_id = ?", (s["id"],))
        conn.execute("DELETE FROM story_sources WHERE story_id = ?", (s["id"],))
        conn.execute("DELETE FROM stories WHERE id = ?", (s["id"],))
    conn.execute(f"PRAGMA user_version = {CLUSTER_VERSION}")


def _cluster_lang(conn, lang, now, threshold, stats):
    pending = conn.execute(
        "SELECT * FROM articles WHERE lang = ? AND story_id IS NULL"
        " ORDER BY COALESCE(published_at, fetched_at), id", (lang,)).fetchall()
    if not pending:
        return
    earliest = min(_when(r) for r in pending)
    since = to_iso(min(earliest - timedelta(hours=MAX_STORY_HOURS), now - timedelta(hours=IDF_LOOKBACK_HOURS)))
    corpus = conn.execute(
        "SELECT title, snippet FROM articles WHERE lang = ? AND COALESCE(published_at, fetched_at) >= ?",
        (lang, since)).fetchall()
    vec = StoryVectorizer(corpus, lang)  # pending rows are already in the corpus

    # Stories that could still accept something: load their member vectors.
    stories = {}
    for s in conn.execute("SELECT * FROM stories WHERE lang = ? AND first_seen >= ?",
                          (lang, to_iso(earliest - timedelta(hours=MAX_STORY_HOURS)))):
        members = conn.execute("SELECT title, snippet FROM articles WHERE story_id = ?", (s["id"],)).fetchall()
        vs = [vec.vector(m) for m in members]
        stories[s["id"]] = {"first": from_iso(s["first_seen"]), "last": from_iso(s["last_seen"]),
                            "vectors": vs, "centroid": centroid(vs) if vs else {}}

    for art in pending:
        t = _when(art)
        v = vec.vector(art)
        best_id, best_sim = None, 0.0
        for sid, s in stories.items():
            if t - s["last"] > timedelta(hours=WINDOW_HOURS) or s["last"] - t > timedelta(hours=WINDOW_HOURS):
                continue
            if t - s["first"] > timedelta(hours=MAX_STORY_HOURS) or t < s["first"] - timedelta(hours=WINDOW_HOURS):
                continue
            sim = cosine(v, s["centroid"])
            if sim > best_sim:
                best_id, best_sim = sid, sim
        if best_id is not None and best_sim >= threshold:
            s = stories[best_id]
            s["vectors"].append(v)
            s["centroid"] = centroid(s["vectors"])
            s["first"], s["last"] = min(s["first"], t), max(s["last"], t)
            _attach(conn, best_id, art, s)
            stats["joined"] += 1
        else:
            cur = conn.execute(
                "INSERT INTO stories (lang, rep_title, first_seen, last_seen, source_count) VALUES (?, ?, ?, ?, 0)",
                (lang, art["title"], _when_iso(art), _when_iso(art)))
            sid = cur.lastrowid
            stories[sid] = {"first": t, "last": t, "vectors": [v], "centroid": v}
            _attach(conn, sid, art, stories[sid])
            stats["new_stories"] += 1


def _attach(conn, story_id, art, s):
    conn.execute("UPDATE articles SET story_id = ? WHERE id = ?", (story_id, art["id"]))
    conn.execute(
        "INSERT OR IGNORE INTO story_sources (story_id, source_name, url, title, published_at) VALUES (?, ?, ?, ?, ?)",
        (story_id, art["source_name"], art["url"], art["title"], art["published_at"]))
    conn.execute(
        "UPDATE stories SET first_seen = ?, last_seen = ?,"
        " source_count = (SELECT COUNT(DISTINCT source_name) FROM story_sources WHERE story_id = ?) WHERE id = ?",
        (to_iso(s["first"]), to_iso(s["last"]), story_id, story_id))
