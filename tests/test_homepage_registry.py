from unittest import TestCase

from collector.homepage_registry import classify_url, match_manabi, prefecture_stem, published_url, same_school
from collector.homepage_selection import choose, prepare


SCHOOL = {
    "code": "D133210000016",
    "name": "岡山県立岡山朝日高等学校",
    "address": "岡山県岡山市中区古京町2-2-21",
    "prefecture": "岡山", "kind": "high_school",
}
ROW = {
    "name": "岡山県立岡山朝日高等学校", "prefecture": "岡山県", "city": "岡山市",
    "official_url": "http://www.asahi.okayama-c.ed.jp/", "campus_type": "main", "type": "high_school",
}


class HomepageRegistryTests(TestCase):
    def test_domain_suffix_requires_boundary(self):
        self.assertEqual(classify_url("https://a.example.ed.jp/"), "ed.jp")
        self.assertEqual(classify_url("https://a.example.ac.jp/"), "ac.jp")
        self.assertEqual(classify_url("https://www.pref.okayama.lg.jp/"), "government")
        self.assertEqual(classify_url("https://example.ed.jp.unrelated.example/"), "other")
        self.assertIsNone(published_url("https://example.jp/", "https://127.0.0.1/"))
        self.assertIsNone(published_url("https://example.jp/", "https://example.jp/?session=private"))

    def test_prefecture_name_keeps_kyoto(self):
        self.assertEqual(prefecture_stem("京都府"), "京都")
        self.assertEqual(prefecture_stem("京都"), "京都")
        self.assertEqual(prefecture_stem("東京都"), "東京")

    def test_open_data_needs_main_school_and_locality(self):
        bad_city = {**ROW, "city": "津山市"}
        secondary = {**ROW, "campus_type": "satellite_campus"}
        self.assertFalse(match_manabi([SCHOOL], {"schools": [bad_city, secondary]}))
        self.assertEqual(match_manabi([SCHOOL], {"schools": [ROW]})[SCHOOL["code"]]["url"], ROW["official_url"])

    def test_closed_school_notice_is_not_verified_as_homepage(self):
        self.assertFalse(same_school(SCHOOL, ["岡山朝日高等学校 閉校のお知らせ"], SCHOOL["address"]))

    def test_sarashina_can_only_choose_supplied_urls(self):
        class Model:
            def complete(self, payload):
                return {"selections": [
                    {"code": SCHOOL["code"], "index": 0},
                    {"code": "unknown", "index": 0},
                ]}

        batch = prepare([{
            "code": SCHOOL["code"], "hits": [
                {"title": "透過トークン付きURL", "url": "https://example.com/?session=abc"},
                {"title": SCHOOL["name"], "url": "https://www.asahi.okayama-c.ed.jp/"},
            ],
        }], {SCHOOL["code"]: SCHOOL})
        self.assertEqual(len(batch[0]["options"]), 1)
        self.assertEqual(choose(Model(), batch), {SCHOOL["code"]: "https://www.asahi.okayama-c.ed.jp/"})
