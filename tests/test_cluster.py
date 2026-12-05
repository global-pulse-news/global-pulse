import csv
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from gp.calibrate import all_pairs, best, evaluate, evaluate_file, export_pairs, sample_pairs
from gp.cluster import cluster, tokens
from gp.db import connect, init_db
from gp.fetch import Response, Source, fetch_source
from gp.timeutil import to_iso

FIX = Path(__file__).with_name("fixtures")
NOW = datetime(2026, 12, 3, 14, 30, tzinfo=timezone.utc)
SOURCES = {"bbc_en": ("BBC News", "en"), "bbc_ar": ("BBC عربي", "ar"), "aj_en": ("Al Jazeera English", "en"),
           "aj_ar": ("الجزيرة نت", "ar"), "f24_en": ("France 24", "en"), "f24_ar": ("فرانس 24", "ar")}


def fresh():
    conn = connect(":memory:")
    init_db(conn)
    return conn


def seeded():
    conn = fresh()
    for key, (name, lang) in SOURCES.items():
        body = (FIX / f"{key}.xml").read_bytes()
        fetch_source(conn, Source(key, name, lang, "x"), NOW, lambda u, h, b=body: Response(200, {}, b))
    return conn


def add(conn, title, source, when, lang="en", snippet=None):
    conn.execute("INSERT INTO articles (title,url,source_name,lang,snippet,published_at,fetched_at)"
                 " VALUES (?,?,?,?,?,?,?)",
                 (title, f"https://{source}/{abs(hash((title, when)))}", source, lang, snippet,
                  to_iso(when), to_iso(when)))
    conn.commit()


def story_of(conn, title_part):
    return conn.execute("SELECT story_id FROM articles WHERE title LIKE ?", (f"%{title_part}%",)).fetchone()[0]


class TokenTests(unittest.TestCase):
    def test_arabic_affixes_and_spelling(self):
        self.assertEqual(tokens("مقتل الضباط السوريين", "ar"), tokens("ومقتل ضباط سوريين", "ar"))
        self.assertEqual(tokens("إسرائيل تعلن", "ar"), tokens("اسرائيل تعلن", "ar"))

    def test_arabic_stopwords_dropped(self):
        self.assertEqual(tokens("في من على إلى", "ar"), [])

    def test_english_plural_case_accents(self):
        self.assertEqual(tokens("Russian ATTACKS on Kyiv", "en"), tokens("russian attack kyiv", "en"))
        self.assertEqual(tokens("El Niño", "en"), tokens("El Nino", "en"))
        self.assertEqual(tokens("countries", "en"), ["country"])
        self.assertEqual(tokens("chess class", "en"), ["chess", "class"])


class ClusterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = seeded()
        cls.stats = cluster(cls.conn, NOW)

    def same(self, a, b):
        return story_of(self.conn, a) == story_of(self.conn, b)

    def test_known_same_events_join(self):
        self.assertTrue(self.same("Norway ousts Nobel", "Norway's lawmakers oust"))
        self.assertTrue(self.same("Russia strikes shopping centre", "Four killed in Russian attack on Kyiv"))
        self.assertTrue(self.same("El Niño phenomenon", "Strongest El Nino on record"))
        self.assertTrue(self.same("مقتل وإصابة ضباط سوريين", "مقتل أربعة ضباط سوريين"))

    def test_unrelated_stay_apart(self):
        self.assertFalse(self.same("Five things that could shape", "Five-year-old boy drowns"))
        self.assertFalse(self.same("Damon Albarn", "Jensen Huang to face the US Senate"))

    def test_every_article_assigned(self):
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM articles WHERE story_id IS NULL").fetchone()[0], 0)

    def test_languages_never_mix(self):
        mixed = self.conn.execute(
            "SELECT COUNT(*) FROM articles a JOIN stories s ON s.id = a.story_id WHERE a.lang <> s.lang").fetchone()[0]
        self.assertEqual(mixed, 0)


class WindowTests(unittest.TestCase):
    T = "Earthquake hits central Turkey killing dozens"

    def test_sliding_24h_from_last_article(self):
        conn = fresh()
        add(conn, self.T, "a", NOW)
        add(conn, self.T, "b", NOW + timedelta(hours=20))
        add(conn, self.T, "c", NOW + timedelta(hours=40))  # 20h after the last one: joins
        cluster(conn, NOW + timedelta(hours=41))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0], 1)

    def test_gap_over_24h_starts_new_story(self):
        conn = fresh()
        add(conn, self.T, "a", NOW)
        add(conn, self.T, "b", NOW + timedelta(hours=25))
        cluster(conn, NOW + timedelta(hours=26))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0], 2)

    def test_72h_cap_from_first_article(self):
        conn = fresh()
        for h in (0, 20, 40, 60, 75):
            add(conn, self.T, f"s{h}", NOW + timedelta(hours=h))
        cluster(conn, NOW + timedelta(hours=76))
        rows = conn.execute("SELECT id, first_seen, last_seen FROM stories ORDER BY id").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["last_seen"], to_iso(NOW + timedelta(hours=60)))
        self.assertEqual(rows[1]["first_seen"], to_iso(NOW + timedelta(hours=75)))

    def test_incremental_runs_respect_window(self):
        conn = fresh()
        add(conn, self.T, "a", NOW)
        cluster(conn, NOW)
        add(conn, self.T, "b", NOW + timedelta(hours=5))
        cluster(conn, NOW + timedelta(hours=6))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0], 1)

    def test_same_title_other_language_not_joined(self):
        conn = fresh()
        add(conn, "Gaza Gaza Gaza", "a", NOW, "en")
        add(conn, "Gaza Gaza Gaza", "b", NOW, "ar")
        cluster(conn, NOW)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0], 2)


class LeadTests(unittest.TestCase):
    def count(self, conn):
        return conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0]

    def test_shared_lead_joins_differently_worded_headlines(self):
        conn = fresh()
        lead = "Nidal Hasan faces a firing squad over the Fort Hood shooting."
        add(conn, "Army set for first execution since 1961", "a", NOW, snippet=lead)
        add(conn, "Court refuses to halt Hasan death", "b", NOW, snippet=lead)
        cluster(conn, NOW)
        self.assertEqual(self.count(conn), 1)

    def test_shared_headline_words_with_unrelated_leads_stay_apart(self):
        conn = fresh()
        add(conn, "Iran says US strait claim is false", "a", NOW,
            snippet="A fighter jet crashed and its pilot was rescued by a drone boat.")
        add(conn, "Iran may reopen strait if US accepts rights", "b", NOW,
            snippet="The nuclear watchdog and the secretary general discussed enrichment talks.")
        cluster(conn, NOW)
        self.assertEqual(self.count(conn), 2)

    def test_old_stories_rebuilt_once(self):
        conn = fresh()
        add(conn, "Floods hit Valencia region", "a", NOW)
        add(conn, "Chess champion retires", "b", NOW)
        cluster(conn, NOW)
        # Pretend an older method merged both into one story.
        keep = story_of(conn, "Floods")
        gone = story_of(conn, "Chess")
        conn.execute("UPDATE articles SET story_id = ?", (keep,))
        conn.execute("UPDATE story_sources SET story_id = ?", (keep,))
        conn.execute("DELETE FROM stories WHERE id = ?", (gone,))
        # A story whose article was already cleaned up must survive untouched.
        conn.execute("INSERT INTO stories (id, lang, rep_title, first_seen, last_seen)"
                     " VALUES (99, 'en', 'archived', ?, ?)", (to_iso(NOW), to_iso(NOW)))
        conn.execute("INSERT INTO story_sources (story_id, source_name, url, title) VALUES (99,'a','https://x/old','t')")
        conn.execute("PRAGMA user_version = 0")
        conn.commit()
        self.assertEqual(cluster(conn, NOW), {"joined": 0, "new_stories": 2})
        self.assertNotEqual(story_of(conn, "Floods"), story_of(conn, "Chess"))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM stories WHERE id = 99").fetchone()[0], 1)
        self.assertEqual(cluster(conn, NOW), {"joined": 0, "new_stories": 0})


class ConsistencyTests(unittest.TestCase):
    def test_counts_match_story_sources(self):
        conn = seeded()
        cluster(conn, NOW)
        bad = conn.execute(
            "SELECT COUNT(*) FROM stories s WHERE source_count <>"
            " (SELECT COUNT(DISTINCT source_name) FROM story_sources ss WHERE ss.story_id = s.id)").fetchone()[0]
        self.assertEqual(bad, 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM story_sources").fetchone()[0],
                         conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0])

    def test_rerun_idempotent(self):
        conn = seeded()
        cluster(conn, NOW)
        snap = conn.execute("SELECT id, story_id FROM articles ORDER BY id").fetchall()
        n = conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0]
        self.assertEqual(cluster(conn, NOW), {"joined": 0, "new_stories": 0})
        self.assertEqual(conn.execute("SELECT id, story_id FROM articles ORDER BY id").fetchall(), snap)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0], n)


class CalibrationTests(unittest.TestCase):
    def test_fifty_cross_source_pairs(self):
        conn = seeded()
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "pairs.csv"
            self.assertEqual(export_pairs(conn, path), 50)
            rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
        self.assertEqual(len(rows), 50)
        self.assertTrue(all(r["source_a"] != r["source_b"] for r in rows))
        sims = [float(r["similarity"]) for r in rows]
        self.assertGreaterEqual(sum(s >= 0.3 for s in sims), 5)   # clear matches are present
        self.assertGreaterEqual(sum(s < 0.1 for s in sims), 3)    # and clear non-matches
        self.assertEqual(len({(r["title_a"], r["title_b"]) for r in rows}), 50)

    def test_evaluate(self):
        rows = [{"similarity": s, "same_story": y} for s, y in
                [(0.8, "نعم"), (0.5, "yes"), (0.4, "1"), (0.35, "لا"), (0.2, "no"), (0.1, "0"), (0.3, "")]]
        res = {r["threshold"]: r for r in evaluate(rows)}
        self.assertEqual((res[0.4]["tp"], res[0.4]["fp"], res[0.4]["fn"]), (3, 0, 0))
        self.assertEqual(res[0.3]["fp"], 1)
        self.assertEqual(best(evaluate(rows))["threshold"], 0.4)

    def test_evaluate_file_skips_unlabelled(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "l.csv"
            with open(p, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["similarity", "same_story"])
                w.writerows([[0.9, "نعم"], [0.1, "لا"], [0.5, ""]])
            _, n = evaluate_file(p)
        self.assertEqual(n, 2)


if __name__ == "__main__":
    unittest.main()
