"""Verification of the public Issue boundary."""

import unittest
from unittest.mock import patch

from collector.discovery import anchored_school_site
from scripts.research_issue import request_fields, research


class IssueResearchTests(unittest.TestCase):
    def test_public_shared_host_stays_on_the_same_school(self):
        home = "https://sites.google.com/view/a-school/top"
        self.assertTrue(anchored_school_site(home, "https://sites.google.com/view/a-school/events"))
        self.assertFalse(anchored_school_site(home, "https://sites.google.com/view/b-school/events"))
        official = "https://city.example.jp/site/school-a/"
        self.assertFalse(anchored_school_site(official, "https://city.example.jp/site/school-b/events"))

    def test_submitted_url_is_not_a_research_input(self):
        fields = request_fields(
            "### 学校名\n岡山県立大学\n\n### 都道府県\n岡山県\n\n"
            "### 学校コード\nF133210109510\n\n### 公式ページのURL\nhttps://example.net/"
        )
        self.assertNotIn("公式ページのURL", fields)
        school = {"code": "F133210109510", "name": "岡山県立大学", "prefecture": "岡山",
                  "prefecture_code": "33", "kind": "university"}
        title = research({**fields, "学校コード": "F133210999999"}, [school], {}, {}, {})
        self.assertIn("一意に照合できません", title)
        sources = {"F133210109510": [{"url": "https://www.oka-pu.ac.jp/oc/", "kind": "calendar"}]}
        with patch("scripts.research_issue.is_public_host", return_value=True), patch(
            "scripts.research_issue.collect_school", return_value=({"events": []}, "updated")
        ) as collect:
            result = research(fields, [school], {}, sources, {})
        self.assertIn("https://www.oka-pu.ac.jp/oc/", result)
        self.assertNotIn("example.net", result)
        self.assertEqual(collect.call_args.args[1], sources["F133210109510"])


if __name__ == "__main__":
    unittest.main()
