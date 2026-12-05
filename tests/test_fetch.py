import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from gp.db import connect, init_db
from gp.fetch import Response, Source, fetch_source, http_get

FIX = Path(__file__).with_name("fixtures")
NOW = datetime(2026, 12, 3, 14, 30, tzinfo=timezone.utc)

OLD_ITEM_FEED = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>
<item><title>Fresh story</title><link>https://ex.com/fresh?at_medium=RSS</link>
<description>&lt;p&gt;Body &lt;img src="a.jpg"/&gt;&lt;/p&gt;</description>
<pubDate>Thu, 03 Dec 2026 12:00:00 GMT</pubDate></item>
<item><title>Download now</title><link>https://ex.com/app</link>
<pubDate>Wed, 30 Apr 2025 14:04:28 GMT</pubDate></item>
<item><title></title><link>https://ex.com/notitle</link></item>
</channel></rss>"""


def fresh():
    conn = connect(":memory:")
    init_db(conn)
    return conn


def serve(body: bytes, status=200, headers=None):
    return lambda url, h: Response(status, headers or {}, body)


def log(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM fetch_log ORDER BY id")]


class IngestTests(unittest.TestCase):
    def test_real_fixtures(self):
        conn = fresh()
        for name, lang in (("bbc_ar", "ar"), ("aj_ar", "ar"), ("f24_en", "en"), ("f24_ar", "ar")):
            src = Source(name, name.upper(), lang, "x")
            self.assertEqual(fetch_source(conn, src, NOW, serve((FIX / f"{name}.xml").read_bytes())), "ok")
        rows = conn.execute("SELECT * FROM articles").fetchall()
        self.assertGreaterEqual(len(rows), 90)
        for r in rows:
            self.assertTrue(r["title"] and r["source_name"] and r["url"].startswith("https://"))
            self.assertLessEqual(len(r["snippet"] or ""), 300)
            self.assertNotIn("<", r["snippet"] or "")
            self.assertNotIn("at_medium", r["url"])
        self.assertEqual({e["item_count"] > 0 for e in log(conn)}, {True})

    def test_rerun_dedupes(self):
        conn = fresh()
        src = Source("bbc_ar", "BBC عربي", "ar", "x")
        body = (FIX / "bbc_ar.xml").read_bytes()
        fetch_source(conn, src, NOW, serve(body))
        n = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
        fetch_source(conn, src, NOW + timedelta(hours=1), serve(body))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0], n)
        self.assertEqual(log(conn)[-1]["item_count"], 0)

    def test_old_and_untitled_skipped_snippet_cleaned(self):
        conn = fresh()
        fetch_source(conn, Source("t", "T", "en", "x"), NOW, serve(OLD_ITEM_FEED))
        rows = conn.execute("SELECT title, url, snippet FROM articles").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("Fresh story", "https://ex.com/fresh", "Body")])


class _Handler(BaseHTTPRequestHandler):
    seen = []

    def do_GET(self):
        _Handler.seen.append(dict(self.headers))
        if self.headers.get("If-None-Match") == '"v1"':
            self.send_response(304)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("ETag", '"v1"')
        self.send_header("Last-Modified", "Thu, 03 Dec 2026 12:00:00 GMT")
        self.end_headers()
        self.wfile.write(OLD_ITEM_FEED)

    def log_message(self, *a):
        pass


class ConditionalTests(unittest.TestCase):
    def test_etag_roundtrip_over_real_http(self):
        srv = HTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            conn = fresh()
            src = Source("loc", "Local", "en", f"http://127.0.0.1:{srv.server_port}/rss")
            self.assertEqual(fetch_source(conn, src, NOW, http_get), "ok")
            self.assertEqual(fetch_source(conn, src, NOW + timedelta(hours=1), http_get), "not_modified")
        finally:
            srv.shutdown()
            srv.server_close()
        second = _Handler.seen[-1]
        self.assertEqual(second.get("If-None-Match"), '"v1"')
        self.assertEqual(second.get("If-Modified-Since"), "Thu, 03 Dec 2026 12:00:00 GMT")
        self.assertEqual([(e["status"], e["item_count"]) for e in log(conn)], [("ok", 1), ("not_modified", 0)])


class BackoffTests(unittest.TestCase):
    def test_backoff_cycle(self):
        conn = fresh()
        src = Source("s", "S", "en", "x")

        def boom(url, h):
            raise OSError("connection reset")

        self.assertEqual(fetch_source(conn, src, NOW, boom), "error")
        self.assertEqual(fetch_source(conn, src, NOW + timedelta(minutes=30), boom), "skipped_backoff")
        self.assertEqual(fetch_source(conn, src, NOW + timedelta(hours=1), boom), "error")
        st = conn.execute("SELECT * FROM source_state").fetchone()
        self.assertEqual(st["consecutive_failures"], 2)
        self.assertEqual(st["next_attempt_at"], "2026-12-03T17:30:00Z")  # 2h after second failure
        self.assertEqual(fetch_source(conn, src, NOW + timedelta(hours=2), boom), "skipped_backoff")
        self.assertEqual(fetch_source(conn, src, NOW + timedelta(hours=3), serve(OLD_ITEM_FEED)), "ok")
        st = conn.execute("SELECT * FROM source_state").fetchone()
        self.assertEqual((st["consecutive_failures"], st["next_attempt_at"]), (0, None))
        errors = [e for e in log(conn) if e["status"] == "error"]
        self.assertEqual(len(errors), 2)
        self.assertIn("connection reset", errors[0]["error"])

    def test_http_500_and_garbage_are_errors(self):
        conn = fresh()
        self.assertEqual(fetch_source(conn, Source("a", "A", "en", "x"), NOW, serve(b"", 500)), "error")
        self.assertEqual(fetch_source(conn, Source("b", "B", "en", "x"), NOW, serve(b"<html>not a feed")), "error")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0], 0)

    def test_backoff_capped(self):
        from gp.fetch import backoff_hours
        self.assertEqual([backoff_hours(n) for n in (1, 2, 3, 5, 6, 20)], [1, 2, 4, 16, 24, 24])


if __name__ == "__main__":
    unittest.main()
