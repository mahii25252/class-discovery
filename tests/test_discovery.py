import unittest
from unittest.mock import patch
from datetime import date

from collector.discovery import anchored_school_site, clean_url, discover_school, index_directory, is_archive
from collector.sources import date_spans


class DiscoveryTests(unittest.TestCase):
    def test_directory_pairs_school_names_and_url_cells(self):
        html = """
        <table><tr><td>岡山朝日高等学校</td>
        <td><a href="http://www.asahi.okayama-c.ed.jp/">学校HP</a></td>
        <td><a href="https://example.net">SNS</a></td></tr></table>
        """
        directory = ("https://www.okayama-c.ed.jp/", "33", ("high_school",), "links")
        schools = [{
            "code": "D133210000016", "name": "岡山県立岡山朝日高等学校",
            "kind": "high_school", "prefecture_code": "33",
        }]
        with patch("collector.discovery.read_page", return_value=(html, directory[0])):
            records = index_directory(directory, schools)
        self.assertEqual(records[schools[0]["code"]]["url"], "https://www.asahi.okayama-c.ed.jp/")

    def test_annotated_government_link_matches_a_school(self):
        directory = ("https://www.mext.go.jp/directory", None, ("university",), "links")
        schools = [{"code": "F1001", "name": "架空大学", "kind": "university", "prefecture_code": "33"}]
        html = '<a href="https://kaku.example/">架空大学（※架空大学ウェブサイトへリンク）</a>'
        with patch("collector.discovery.read_page", return_value=(html, directory[0])):
            records = index_directory(directory, schools)
        self.assertEqual(records["F1001"]["url"], "https://kaku.example/")

    def test_scope_and_urls_with_tokens(self):
        home = "https://group.example/nishicho/"
        self.assertTrue(anchored_school_site(home, "https://www.group.example/nishicho/open-campus/"))
        self.assertFalse(anchored_school_site(home, "https://group.example/another/open-campus/"))
        self.assertFalse(anchored_school_site(home, "https://group.example.other.test/nishicho/"))
        self.assertIsNone(clean_url(home, "https://group.example/nishicho/?session=other"))
        self.assertIsNone(clean_url(home, "https://127.0.0.1/open-campus/"))

    def test_archived_articles_and_short_weekdays(self):
        self.assertTrue(is_archive("https://kaku.example/opencampus/?p=123"))
        self.assertTrue(is_archive("https://kaku.example/entrance/oc/202610mini.html"))
        self.assertFalse(is_archive("https://kaku.example/opencampus/?page_id=123"))
        rows = date_spans("12/19 土 9:30-12:30", date(2026, 12, 5), weekday_inference=True)
        self.assertEqual([str(row[2]) for row in rows], ["2026-12-19"])

    def test_ohara_campus_is_distinct_from_group_and_other_campuses(self):
        root = "https://www.o-hara.ac.jp/senmon/"
        home = root + "school/okayama_it/"
        self.assertTrue(anchored_school_site(home, home + "event/"))
        for wrong in (root, root + "opencampus/", root + "school/osaka_it/event/", home + "%2e%2e/osaka_it/event/"):
            self.assertFalse(anchored_school_site(home, wrong))
        self.assertFalse(anchored_school_site(root, home))
        other = "https://www.o-hara.ac.jp/osaka/senmon/school/okayama/"
        self.assertTrue(anchored_school_site(other, other + "event/"))
        self.assertFalse(anchored_school_site(other, home + "event/"))
        grad = "https://www.o-hara.ac.jp/grad/"
        self.assertTrue(anchored_school_site(grad, grad + "open-campus/"))

    def test_event_page_requires_readable_dates(self):
        home = {"url": "https://kaku.example/"}
        event = "https://kaku.example/opencampus/"
        initial = '<a href="/opencampus/">オープンキャンパス</a>'
        candidate = "<title>オープンキャンパス</title><p>開催日 2026年12月19日(土) 10:00〜12:00</p>"
        with patch("collector.discovery.read_page", side_effect=[(initial, home["url"]), (candidate, event)]):
            result = discover_school(home, date(2026, 12, 5), 2)
        self.assertEqual(result, {"result": "verified", "url": event, "pages_checked": 2})
        with patch("collector.discovery.read_page", side_effect=[(initial, home["url"]), ("<h1>オープンキャンパス</h1>", event)]):
            result = discover_school(home, date(2026, 12, 5), 2)
        self.assertEqual(result["result"], "review")


if __name__ == "__main__":
    unittest.main()
