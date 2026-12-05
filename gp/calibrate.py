"""Pick a clustering threshold from human-labelled headline pairs.

1. export_pairs(): sample N cross-source pairs of headlines (same language,
   published within the 24h window of each other), spread across the
   similarity range so both clear matches and borderline cases appear.
2. A person marks each pair: same event or not.
3. evaluate(): precision / recall / F1 for each candidate threshold.
"""
import csv
import random
import sqlite3
from itertools import combinations
from pathlib import Path

from .cluster import WINDOW_HOURS, Vectorizer, cosine, tokens
from .timeutil import from_iso

FIELDS = ["pair_id", "lang", "similarity", "source_a", "title_a", "source_b", "title_b", "same_story"]

# Similarity bands and how many pairs to draw from each (sums to 50).
# Weighted towards the middle, where the threshold decision is made.
BANDS = [(0.00, 0.10, 4), (0.10, 0.20, 8), (0.20, 0.30, 10), (0.30, 0.40, 10),
         (0.40, 0.50, 8), (0.50, 0.70, 6), (0.70, 1.01, 4)]


def all_pairs(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for lang in ("ar", "en"):
        rows = conn.execute("SELECT * FROM articles WHERE lang = ?", (lang,)).fetchall()
        toks = [tokens(r["title"], lang) for r in rows]
        vec = Vectorizer(toks)
        vs = [vec.vector(t) for t in toks]
        for i, j in combinations(range(len(rows)), 2):
            a, b = rows[i], rows[j]
            if a["source_name"] == b["source_name"]:
                continue
            ta = from_iso(a["published_at"] or a["fetched_at"])
            tb = from_iso(b["published_at"] or b["fetched_at"])
            if abs((ta - tb).total_seconds()) > WINDOW_HOURS * 3600:
                continue
            out.append({"lang": lang, "similarity": round(cosine(vs[i], vs[j]), 3),
                        "source_a": a["source_name"], "title_a": a["title"],
                        "source_b": b["source_name"], "title_b": b["title"]})
    return out


def sample_pairs(pairs: list[dict], n: int = 50, seed: int = 7) -> list[dict]:
    rng = random.Random(seed)
    scale = n / sum(k for *_, k in BANDS)
    chosen, leftovers = [], []
    for lo, hi, k in BANDS:
        band = [p for p in pairs if lo <= p["similarity"] < hi]
        rng.shuffle(band)
        take = round(k * scale)
        chosen += band[:take]
        leftovers += band[take:]
    # Bands that were short are topped up from the rest, nearest to the middle first.
    leftovers.sort(key=lambda p: abs(p["similarity"] - 0.35))
    chosen += leftovers[: max(0, n - len(chosen))]
    chosen = chosen[:n]
    rng.shuffle(chosen)  # hide the similarity order from the person labelling
    for i, p in enumerate(chosen, 1):
        p["pair_id"] = i
        p["same_story"] = ""
    return chosen


def export_pairs(conn: sqlite3.Connection, path: str | Path, n: int = 50) -> int:
    pairs = sample_pairs(all_pairs(conn), n)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(pairs)
    return len(pairs)


def _label(v: str) -> bool | None:
    v = (v or "").strip().lower()
    if v in {"1", "y", "yes", "true", "نعم", "ن", "✓", "same"}:
        return True
    if v in {"0", "n", "no", "false", "لا", "ل", "✗", "different"}:
        return False
    return None


def evaluate(rows: list[dict], thresholds=None) -> list[dict]:
    labelled = [(float(r["similarity"]), _label(r["same_story"])) for r in rows]
    labelled = [(s, y) for s, y in labelled if y is not None]
    thresholds = thresholds or [round(0.05 * k, 2) for k in range(2, 15)]
    out = []
    for th in thresholds:
        tp = sum(1 for s, y in labelled if s >= th and y)
        fp = sum(1 for s, y in labelled if s >= th and not y)
        fn = sum(1 for s, y in labelled if s < th and y)
        p = tp / (tp + fp) if tp + fp else 1.0
        r = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * p * r / (p + r) if p + r else 0.0
        out.append({"threshold": th, "tp": tp, "fp": fp, "fn": fn,
                    "precision": round(p, 3), "recall": round(r, 3), "f1": round(f1, 3)})
    return out


def best(results: list[dict]) -> dict:
    # Highest F1; ties go to the higher threshold (wrong merges are worse than missed ones).
    return max(results, key=lambda r: (r["f1"], r["threshold"]))


def evaluate_file(path: str | Path) -> tuple[list[dict], int]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    n = sum(1 for r in rows if _label(r["same_story"]) is not None)
    return evaluate(rows), n
