from datetime import date, datetime
import json
from unittest import TestCase
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from collector.community_review import assess_pending, evaluate
from collector.sources import PublicHTML


class CommunityReviewTests(TestCase):
    def setUp(self):
        self.url = "https://school.example/experience"
        self.event = {
            "id": "12345", "date": "2026-12-19", "time": "10:00", "status": "scheduled",
            "title": "オープンキャンパス", "official_url": self.url,
        }
        self.today = date(2026, 12, 7)

    def test_ai_gets_only_the_matching_official_session(self):
        page = PublicHTML()
        page.feed("""
            <h1>オープンキャンパス</h1>
            <p>開催日 2026年12月19日 10:00</p><p>プログラミングの体験授業</p>
            <p>開催日 2026年12月19日 15:00</p><p>音楽制作の模擬講義</p>
        """)
        page.close()
        page.flush()
        model = Mock()
        model.complete.return_value = {"verdict": "supported", "reason": "午前の体験内容に使用分野が明記されています。"}
        with patch("collector.community_review.read_html", return_value=(page, self.url)):
            result = evaluate(model, self.event, "it", self.today)
        self.assertEqual(result["verdict"], "supported")
        request = json.loads(model.complete.call_args.args[0]["messages"][1]["content"])
        self.assertIn("プログラミング", json.dumps(request["公式案内の本文"], ensure_ascii=False))
        self.assertNotIn("音楽制作", json.dumps(request["公式案内の本文"], ensure_ascii=False))

    def test_each_unchecked_public_target_gets_a_separate_review(self):
        targets = [("12345_it", "12345", "it", None), ("12345_event", "12345", "event", None),
                   ("unknown", "other", "it", None)]
        model = Mock()
        now = datetime(2026, 12, 7, 10, tzinfo=ZoneInfo("Asia/Tokyo"))
        with patch("collector.community_review.review_targets", return_value=targets), patch(
            "collector.community_review.evaluate", return_value={"verdict": "supported", "reason": "根拠あり"},
        ) as evaluate_item:
            results = assess_pending([self.event], {}, model, now)
            self.assertEqual(evaluate_item.call_count, 2)
            self.assertEqual(set(results), {"12345_it", "12345_event"})
            self.assertEqual(assess_pending([self.event], results, model, now), results)
            self.assertEqual(evaluate_item.call_count, 2)

    def test_evidence_does_not_fetch_a_different_school_or_an_unverified_path(self):
        model = Mock()
        shared_event = {**self.event, "official_url": "https://sites.google.com/site/first/oc"}
        with patch("collector.community_review.read_html") as fetch:
            for url in ("https://sites.google.com/site/second/oc", "https://other.example/experience",
                        "https://sites.google.com/site/first/oc?session=secret"):
                with self.subTest(url=url):
                    result = evaluate(model, shared_event, "evidence", self.today, {"url": url, "excerpt": ""})
                    self.assertEqual(result["verdict"], "conflict")
            fetch.assert_not_called()
            model.complete.assert_not_called()

    def test_a_quotation_that_is_absent_is_not_submitted_to_ai_as_verified_evidence(self):
        page = PublicHTML()
        page.feed("<h1>オープンキャンパス</h1><p>開催日 2026年12月19日 10:00</p>")
        page.close()
        page.flush()
        model = Mock()
        with patch("collector.community_review.read_html", return_value=(page, self.url)):
            result = evaluate(model, self.event, "evidence", self.today,
                              {"url": self.url, "excerpt": "プログラミングを体験します。"})
        self.assertEqual(result["verdict"], "unclear")
        model.complete.assert_not_called()
