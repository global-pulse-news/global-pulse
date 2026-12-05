import unittest

from gp.normalize import SNIPPET_MAX, canonical_url, clean_snippet, normalize_title


class SnippetTests(unittest.TestCase):
    def test_long_text_is_capped(self):
        out = clean_snippet("word " * 200)
        self.assertLessEqual(len(out), SNIPPET_MAX)
        self.assertTrue(out.endswith("…"))

    def test_long_arabic_capped(self):
        out = clean_snippet("كلمة عربية طويلة " * 100)
        self.assertLessEqual(len(out), SNIPPET_MAX)

    def test_unbroken_text_capped(self):
        self.assertLessEqual(len(clean_snippet("x" * 1000)), SNIPPET_MAX)

    def test_exact_limit_untouched(self):
        s = "a" * SNIPPET_MAX
        self.assertEqual(clean_snippet(s), s)

    def test_html_and_images_removed(self):
        out = clean_snippet('<p>Hello <img src="x.jpg"/> <b>world</b> &amp; Bennett&#039;s</p>')
        self.assertEqual(out, "Hello world & Bennett's")
        self.assertNotIn("<", out)

    def test_empty(self):
        self.assertIsNone(clean_snippet(""))
        self.assertIsNone(clean_snippet("<p> </p>"))


class UrlTests(unittest.TestCase):
    def test_tracking_removed(self):
        self.assertEqual(
            canonical_url("https://www.bbc.com/arabic/articles/c30?at_medium=RSS&at_campaign=rss"),
            "https://www.bbc.com/arabic/articles/c30",
        )
        self.assertEqual(
            canonical_url("https://www.aljazeera.com/news/x?traffic_source=rss#top"),
            "https://www.aljazeera.com/news/x",
        )

    def test_meaningful_query_kept(self):
        self.assertEqual(canonical_url("https://EX.com/a?id=5&utm_source=x"), "https://ex.com/a?id=5")


class TitleTests(unittest.TestCase):
    def test_arabic_variants_match(self):
        a = normalize_title("إطلاقُ مبادرةٍ جديدة في الأردنّ", "ar")
        b = normalize_title("اطلاق مبادرة جديده في الاردن", "ar")
        self.assertEqual(a, b)

    def test_tatweel_and_alef_maqsura(self):
        self.assertEqual(normalize_title("مصطفـــى", "ar"), normalize_title("مصطفي", "ar"))

    def test_english_case_and_punct(self):
        self.assertEqual(normalize_title("‘Strongest El Nino’ — UN warns!", "en"), "strongest el nino un warns")


if __name__ == "__main__":
    unittest.main()
