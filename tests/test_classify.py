import unittest
from datetime import datetime, timedelta, timezone

from gp.classify import EXACT, KEYWORDS, PRIORITY, choose, classify, score_story
from gp.cluster import cluster, tokens
from gp.normalize import normalize_title
from gp.iptc import TOP_LEVEL
from gp.timeutil import to_iso
from tests.test_cluster import NOW, fresh, seeded


def art(title, lang="en", snippet=None):
    return {"title": title, "lang": lang, "snippet": snippet}


def topic(title, lang="en", snippet=None):
    return choose(score_story([art(title, lang, snippet)]))


class TaxonomyTests(unittest.TestCase):
    def test_seventeen_top_level(self):
        self.assertEqual(len(TOP_LEVEL), 17)
        self.assertTrue(all(c.startswith("medtop:") and c.endswith("000000") for c in TOP_LEVEL))

    def test_rules_cover_every_topic_once(self):
        self.assertEqual(sorted(KEYWORDS), sorted(TOP_LEVEL))
        self.assertEqual(sorted(PRIORITY), sorted(TOP_LEVEL))
        for code, by_lang in KEYWORDS.items():
            self.assertTrue(by_lang["en"] and by_lang["ar"], code)


class RuleTests(unittest.TestCase):
    def test_english_examples(self):
        cases = {
            "Earthquake kills dozens in eastern Turkey": "medtop:03000000",
            "Russian missile strikes hit Kharkiv overnight": "medtop:16000000",
            "Man found guilty of murder after three-week trial": "medtop:02000000",
            "Liverpool beat Arsenal in Premier League thriller": "medtop:15000000",
            "Parliament passes new election law": "medtop:11000000",
            "Measles outbreak spreads as hospitals fill": "medtop:07000000",
            "Inflation falls as markets rally": "medtop:04000000",
        }
        for title, code in cases.items():
            self.assertEqual(topic(title), code, title)

    def test_arabic_examples_with_affixes(self):
        cases = {
            "زلزال بقوة 6 درجات يضرب جنوب تركيا": "medtop:03000000",
            "غارات إسرائيلية على جنوب لبنان": "medtop:16000000",
            "المحكمة تقضي بسجن متهم بالفساد": "medtop:02000000",
            "المنتخب المغربي يفوز في مباراة ودية": "medtop:15000000",
            "البرلمان يصادق على قانون الانتخابات": "medtop:11000000",
            "تفشي الكوليرا في مخيمات اللاجئين": "medtop:07000000",
        }
        for title, code in cases.items():
            self.assertEqual(topic(title, "ar"), code, title)

    def test_misreadings_seen_on_the_live_site(self):
        cases = [
            ("China's electric vehicle price war is coming to Britain", "en", "medtop:04000000"),
            ("Masked Manchester United protesters stop team bus", "en", "medtop:15000000"),
            ("Chelsea beat Liverpool 3-0 but Barcola sent off", "en", "medtop:15000000"),
            ("بالفيديو.. مراوغة شيكو بانزا تشعل وسائل التواصل الاجتماعي", "ar", "medtop:15000000"),
            ("الزيدي يطلق برنامج عودة النازحين", "ar", "medtop:14000000"),
            ("تشلسي يُحرم من ركلتي جزاء", "ar", "medtop:15000000"),
        ]
        for title, lang, code in cases:
            self.assertEqual(topic(title, lang), code, title)
        self.assertNotEqual(topic("Keep AI under human control or risk extinction"), "medtop:06000000")
        self.assertNotEqual(topic("اجتماع وزاري في الرياض", "ar"), "medtop:14000000")
        self.assertEqual(topic("The war is over"), "medtop:16000000")

    def test_not_sport_seen_on_the_live_site(self):
        # 2026-12-08: these reached the Sports filter through stems shared with other words.
        sport = "medtop:15000000"
        cases = [
            ("من قاعات المحاكم إلى عائلات المفقودين.. مسار العدالة الانتقالية في سوريا", "ar"),  # انتقالات
            ("أوكاسيو كورتيز تستبعد خوض سباق الرئاسة الأميركية", "ar"),                          # سباق
            ("تونس تجمع العالم.. الدورة الأولى للمؤتمر الدولي للإبداع", "ar"),                   # الدوري
            ("أصالة توقف الغناء بسبب هجوم حوثي على الرياض", "ar"),                               # الرياضة
            ("كيف حوّل رياض يونس نجاحه الطبي إلى رعاية للآخرين؟", "ar"),                          # الرياضة
            ("Girl awarded medal for heroism during Southport attack", "en"),                     # medal
            ("Gas proposal a 'litmus test' for the government", "en"),                             # tests
            ("Postcard finally arrives 37 years after being sent", "en"),                          # sent off
            ("'My goal is to get to Saudi Arabia': the east Africans trapped in Yemen", "en"),     # goal
            ("Union 'made a sport of' disruptions at worksites", "en"),
        ]
        for title, lang in cases:
            self.assertNotEqual(topic(title, lang), sport, title)

    def test_sport_still_found_with_exact_words(self):
        sport = "medtop:15000000"
        for title, lang in [
            ("الدوري الإسباني: ريال مدريد يتعثر أمام بلباو", "ar"),
            ("ترشيح هاري كين لجائزة شخصية العام الرياضية", "ar"),
            ("السنغال تحتج على جوائز \"كاف\"", "ar"),
            ("Ligue 1: Marseille up to second place", "en"),
            ("Pretorius becomes youngest to sweep Test, T20, and ODI 100s", "en"),
        ]:
            self.assertEqual(topic(title, lang), sport, title)

    def test_phrases_do_not_shrink_to_one_word(self):
        # A stop word inside a phrase is dropped by the tokenizer, so "sent off" would
        # match every "sent". Such phrases belong in EXACT.
        for code, by_lang in KEYWORDS.items():
            for lang, words in by_lang.items():
                for w in words:
                    n = len(normalize_title(w, lang).split())
                    self.assertTrue(tokens(w, lang), w)
                    if n > 1:
                        self.assertGreater(len(tokens(w, lang)), 1, w)
        for code, by_lang in EXACT.items():
            self.assertIn(code, KEYWORDS)

    def test_tie_goes_to_priority(self):
        # disaster (drowns, floods) vs weather (winter storm): equal title score
        self.assertEqual(choose({"medtop:17000000": 2, "medtop:03000000": 2}), "medtop:03000000")

    def test_no_hit_or_weak_hit_unclassified(self):
        self.assertIsNone(topic("Liberland or Liber-dream: Inside the attempt"))
        self.assertIsNone(choose({"medtop:04000000": 1}))  # one snippet hit only

    def test_word_inside_word_does_not_match(self):
        # "war" must not fire on "award" / "warm"
        self.assertNotEqual(topic("Warm welcome as award goes to young author"), "medtop:16000000")

    def test_snippet_counts_less_than_title(self):
        s = score_story([art("Minister visits hospital", snippet="The election campaign continues")])
        self.assertEqual(s["medtop:07000000"], 2)
        self.assertEqual(s["medtop:11000000"], 3)  # "minister" in title + "election" in snippet


class PipelineTests(unittest.TestCase):
    def test_fixtures_classified_and_review_view(self):
        conn = seeded()
        cluster(conn, NOW)
        stats = classify(conn, NOW)
        total = conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0]
        self.assertEqual(stats["classified"] + stats["unclassified"], total)
        self.assertGreaterEqual(stats["classified"] / total, 0.7)
        review = conn.execute("SELECT COUNT(*) FROM review_unclassified").fetchone()[0]
        self.assertEqual(review, stats["unclassified"])
        bad = conn.execute("SELECT COUNT(*) FROM stories WHERE iptc_code IS NOT NULL AND iptc_code NOT IN (%s)"
                           % ",".join("?" * len(TOP_LEVEL)), list(TOP_LEVEL)).fetchone()[0]
        self.assertEqual(bad, 0)

    def test_known_fixture_stories(self):
        conn = seeded()
        cluster(conn, NOW)
        classify(conn, NOW)

        def code(part):
            return conn.execute("SELECT s.iptc_code FROM stories s JOIN articles a ON a.story_id = s.id"
                                " WHERE a.title LIKE ?", (f"%{part}%",)).fetchone()[0]
        self.assertEqual(code("Norway ousts Nobel"), "medtop:11000000")
        self.assertEqual(code("Russia strikes shopping centre"), "medtop:16000000")
        self.assertEqual(code("Early flu surge"), "medtop:07000000")
        self.assertEqual(code("Bielle-Biarrey"), "medtop:15000000")
        self.assertEqual(code("نيبال: حصيلة ضحايا فيضانات"), "medtop:03000000")

    def test_closed_story_keeps_code_after_articles_deleted(self):
        conn = fresh()
        old = NOW - timedelta(days=40)
        conn.execute("INSERT INTO stories (id,lang,rep_title,iptc_code,first_seen,last_seen) VALUES (1,'en','x',?,?,?)",
                     ("medtop:15000000", to_iso(old), to_iso(old)))
        conn.commit()
        classify(conn, NOW)
        self.assertEqual(conn.execute("SELECT iptc_code FROM stories").fetchone()[0], "medtop:15000000")

    def test_rerun_stable(self):
        conn = seeded()
        cluster(conn, NOW)
        classify(conn, NOW)
        before = conn.execute("SELECT id, iptc_code FROM stories ORDER BY id").fetchall()
        classify(conn, NOW)
        self.assertEqual(conn.execute("SELECT id, iptc_code FROM stories ORDER BY id").fetchall(), before)


if __name__ == "__main__":
    unittest.main()
