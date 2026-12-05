import unittest
from datetime import datetime, timedelta, timezone

from gp.db import connect, init_db
from gp.rank import HALF_LIFE_HOURS, rank
from gp.timeutil import to_iso

SOURCES = [
    {"name": "BBC News", "owner": "BBC", "funding": "public"},
    {"name": "DW News", "owner": "Deutsche Welle", "funding": "public"},
    {"name": "Sky News", "owner": "Comcast / Sky", "funding": "commercial"},
    {"name": "Sky Business", "owner": "Comcast / Sky", "funding": "commercial"},
]


class RankTests(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")
        init_db(self.conn)
        self.now = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.conn.close()

    def _add_story(self, title: str, last_seen: datetime, source_names: list[str]) -> int:
        ts = to_iso(last_seen)
        cur = self.conn.execute(
            "INSERT INTO stories (lang, rep_title, first_seen, last_seen, source_count) VALUES ('en', ?, ?, ?, ?)",
            (title, ts, ts, len(set(source_names))),
        )
        sid = cur.lastrowid
        for idx, name in enumerate(source_names):
            self.conn.execute(
                "INSERT INTO story_sources (story_id, source_name, url, title, published_at) VALUES (?, ?, ?, ?, ?)",
                (sid, name, f"https://example.com/{sid}/{idx}", title, ts),
            )
        self.conn.commit()
        return sid

    def _get(self, sid: int):
        return self.conn.execute("SELECT importance, rank_reason FROM stories WHERE id = ?", (sid,)).fetchone()

    def test_independent_owners_and_funding_diversity(self):
        s_single = self._add_story("Single", self.now, ["BBC News"])
        s_same_owner = self._add_story("Same owner", self.now, ["Sky News", "Sky Business"])
        s_same_funding = self._add_story("Same funding", self.now, ["BBC News", "DW News"])
        s_diverse = self._add_story("Diverse", self.now, ["BBC News", "Sky News"])

        rank(self.conn, sources=SOURCES, now=self.now)

        imp_single = self._get(s_single)["importance"]
        imp_same_owner = self._get(s_same_owner)["importance"]
        imp_same_funding = self._get(s_same_funding)["importance"]
        imp_diverse = self._get(s_diverse)["importance"]

        self.assertAlmostEqual(imp_single, imp_same_owner, places=4)
        self.assertGreater(imp_same_funding, imp_same_owner)
        self.assertGreater(imp_diverse, imp_same_funding)
        self.assertIn("owners=2 funding=2", self._get(s_diverse)["rank_reason"])

    def test_half_life_recency_decay(self):
        s_fresh = self._add_story("Fresh", self.now, ["BBC News"])
        s_old = self._add_story("Half-life", self.now - timedelta(hours=HALF_LIFE_HOURS), ["BBC News"])

        rank(self.conn, sources=SOURCES, now=self.now)

        self.assertAlmostEqual(self._get(s_fresh)["importance"], 1.0, places=4)
        self.assertAlmostEqual(self._get(s_old)["importance"], 0.5, places=4)

    def test_old_story_decays_on_later_run(self):
        sid = self._add_story("Event", self.now, ["BBC News", "Sky News"])
        rank(self.conn, sources=SOURCES, now=self.now)
        first_score = self._get(sid)["importance"]

        rank(self.conn, sources=SOURCES, now=self.now + timedelta(hours=24))
        later_score = self._get(sid)["importance"]

        self.assertAlmostEqual(later_score, first_score * 0.25, places=3)


if __name__ == "__main__":
    unittest.main()