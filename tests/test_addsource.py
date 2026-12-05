import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import yaml

from gp.addsource import (FUNDING, FUNDING_TYPES, LANG, NAME, OWNER, URL, Rejected, add_source,
                          main, parse_issue)
from gp.fetch import Response, load_sources

ROOT = Path(__file__).parents[1]
NOW = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
BASE = [{"id": "bbc_en", "name": "BBC News", "lang": "en", "url": "https://feeds.bbci.co.uk/news/rss.xml",
         "owner": "BBC", "funding": "public"}]


def rss(title="Floods hit the coast", date="Fri, 04 Dec 2026 10:00:00 GMT"):
    return (f"<rss version='2.0'><channel><item><title>{title}</title><link>https://x.org/1</link>"
            f"<pubDate>{date}</pubDate></item></channel></rss>").encode()


def body(**over):
    f = {NAME: "Example News", URL: "https://www.example.org/rss", LANG: "en — English",
         OWNER: "bbc", FUNDING: "public — إعلام عام", **over}
    return "\r\n\r\n".join(f"### {k}\r\n\r\n{v}" for k, v in f.items())


def serve(data=rss(), status=200):
    return lambda url, headers: Response(status, {}, data)


class AddSourceTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "sources.json"
        self.path.write_text(json.dumps(BASE, indent=2) + "\n", encoding="utf-8")

    def add(self, text=None, get=None):
        return add_source(self.path, parse_issue(text or body()), get or serve(), NOW)

    def rejected(self, text=None, get=None):
        before = self.path.read_bytes()
        with self.assertRaises(Rejected):
            self.add(text, get)
        self.assertEqual(self.path.read_bytes(), before)

    def test_valid_request_is_appended_and_loadable(self):
        self.assertIn("Example News", self.add())
        added = load_sources(self.path)[-1]
        self.assertEqual((added.id, added.name, added.lang, added.funding),
                         ("example_en", "Example News", "en", "public"))
        self.assertEqual(added.owner, "BBC")  # existing spelling reused

    def test_arabic_feed(self):
        self.add(body(**{LANG: "ar — العربية", NAME: "مصدر"}), serve(rss("فيضانات تضرب الساحل")))
        self.assertEqual(load_sources(self.path)[-1].lang, "ar")

    def test_second_source_on_same_host_gets_new_id(self):
        self.add()
        self.add(body(**{NAME: "Other", URL: "https://example.org/other"}))
        self.assertEqual(load_sources(self.path)[-1].id, "example2_en")

    def test_rejections_leave_file_untouched(self):
        self.rejected(body(**{NAME: "bbc news"}))
        self.rejected(body(**{URL: "https://feeds.bbci.co.uk/news/rss.xml/"}))
        self.rejected(body(**{URL: "file:///etc/passwd"}))
        self.rejected(body(**{OWNER: "_No response_"}))
        self.rejected(body(**{LANG: "tr"}))
        self.rejected(body(**{FUNDING: "other"}))
        self.rejected(get=serve(b"<html><body>home page</body></html>"))
        self.rejected(get=serve(status=404))
        self.rejected(get=serve(rss("فيضانات تضرب الساحل")))  # Arabic feed declared English
        self.rejected(get=serve(rss(date="Mon, 05 Jan 2026 10:00:00 GMT")))
        self.rejected("free text, not the form")

    def test_command_exit_code_and_reply(self):
        out = Path(self.dir.name) / "reply.md"
        self.assertEqual(main(["--sources", str(self.path), "--out", str(out)]), 2)
        self.assertIn("لم يُضف", out.read_text(encoding="utf-8"))


class FormTests(unittest.TestCase):
    def test_form_matches_parser(self):
        form = yaml.safe_load((ROOT / ".github/ISSUE_TEMPLATE/add-source.yml").read_text(encoding="utf-8"))
        fields = {b["attributes"]["label"]: b["attributes"] for b in form["body"] if b["type"] != "markdown"}
        self.assertEqual(set(fields), {NAME, URL, LANG, OWNER, FUNDING})
        self.assertEqual(tuple(o.split(" ")[0] for o in fields[FUNDING]["options"]), FUNDING_TYPES)
        self.assertEqual([o.split(" ")[0] for o in fields[LANG]["options"]], ["ar", "en"])

    def test_workflow_guards(self):
        text = (ROOT / ".github/workflows/add-source.yml").read_text(encoding="utf-8")
        wf = yaml.safe_load(text)
        title = yaml.safe_load((ROOT / ".github/ISSUE_TEMPLATE/add-source.yml").read_text(encoding="utf-8"))["title"]
        self.assertIn(f"'{title.strip()}'", wf["jobs"]["add"]["if"])
        for step in wf["jobs"]["add"]["steps"]:
            self.assertNotIn("github.event.issue.body", step.get("run", ""))
            self.assertNotIn("github.event.issue.title", step.get("run", ""))
        self.assertIn("collaborators/$who/permission", text)


class ButtonTests(unittest.TestCase):
    def test_dashboard_links_to_form(self):
        page = (ROOT / "docs/index.html").read_text(encoding="utf-8")
        self.assertIn("/issues/new?template=add-source.yml", page)
