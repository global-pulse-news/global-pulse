import sqlite3
import unittest
from datetime import datetime, timezone

from gp.db import cleanup, connect, init_db
from gp.timeutil import iso_ago

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
AGREED = {"articles", "stories", "story_sources", "fetch_log"}


def fresh():
    conn = connect(":memory:")
    init_db(conn)
    return conn


def tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def cols(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


class SchemaTests(unittest.TestCase):
    def test_tables_exist(self):
        self.assertEqual(tables(fresh()), AGREED | {"source_state"})

    def test_idempotent(self):
        conn = fresh()
        init_db(conn)
        init_db(conn)
        self.assertEqual(tables(conn), AGREED | {"source_state"})

    def test_agreed_columns(self):
        conn = fresh()
        self.assertTrue({"id", "title", "url", "source_name", "lang", "snippet", "published_at",
                         "fetched_at", "story_id"} <= cols(conn, "articles"))
        self.assertTrue({"id", "rep_title", "iptc_code", "importance", "rank_reason", "first_seen",
                         "last_seen", "source_count"} <= cols(conn, "stories"))
        self.assertTrue({"story_id", "source_name", "url", "title", "published_at"} <= cols(conn, "story_sources"))
        self.assertTrue({"source_name", "fetched_at", "status", "item_count", "error"} <= cols(conn, "fetch_log"))


class RedLineTests(unittest.TestCase):
    def test_snippet_over_300_rejected_by_db(self):
        conn = fresh()
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO articles (title,url,source_name,lang,snippet,fetched_at) VALUES (?,?,?,?,?,?)",
                ("t", "u", "s", "en", "x" * 301, iso_ago(NOW)),
            )

    def test_no_fulltext_or_image_columns(self):
        conn = fresh()
        forbidden = {"body", "content", "full_text", "text", "image", "image_url", "thumbnail", "html"}
        for t in AGREED:
            self.assertFalse(cols(conn, t) & forbidden, t)


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.conn = c = fresh()
        for sid, last in ((1, iso_ago(NOW, days=89)), (2, iso_ago(NOW, days=91))):
            c.execute("INSERT INTO stories (id,lang,rep_title,first_seen,last_seen) VALUES (?,?,?,?,?)",
                      (sid, "en", f"s{sid}", last, last))
            c.execute("INSERT INTO story_sources (story_id,source_name,url,title) VALUES (?,?,?,?)",
                      (sid, "BBC", f"http://x/{sid}", "t"))
        for i, days in enumerate((29, 31)):
            c.execute("INSERT INTO articles (title,url,source_name,lang,fetched_at,story_id) VALUES (?,?,?,?,?,1)",
                      ("t", f"http://a/{i}", "BBC", "en", iso_ago(NOW, days=days)))
        for days in (13, 15):
            c.execute("INSERT INTO fetch_log (source_name,fetched_at,status) VALUES ('BBC',?,'ok')",
                      (iso_ago(NOW, days=days),))
        c.commit()

    def count(self, table):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_cleanup(self):
        d = cleanup(self.conn, NOW)
        self.assertEqual(d, {"articles": 1, "stories": 1, "story_sources": 1, "fetch_log": 1})
        self.assertEqual(self.count("articles"), 1)
        self.assertEqual(self.count("stories"), 1)
        self.assertEqual([r[0] for r in self.conn.execute("SELECT story_id FROM story_sources")], [1])
        self.assertEqual(self.count("fetch_log"), 1)

    def test_story_sources_outlive_articles(self):
        cleanup(self.conn, NOW)
        self.conn.execute("DELETE FROM articles")
        self.assertEqual(self.count("story_sources"), 1)

    def test_second_run_deletes_nothing(self):
        cleanup(self.conn, NOW)
        self.assertEqual(set(cleanup(self.conn, NOW).values()), {0})


if __name__ == "__main__":
    unittest.main()
