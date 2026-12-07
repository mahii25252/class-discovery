import unittest
from datetime import date, datetime, timezone

from scripts.approve_event_tags import ranking_periods, supported_tags


class AutoReviewTests(unittest.TestCase):
    def test_requires_current_official_session_evidence(self):
        url = "https://school.example/opencampus"
        event = {
            "id": "event", "date": "2026-12-20", "status": "scheduled", "official_url": url,
            "title": "美容オープンキャンパス", "fields": ["beauty"],
            "activities": [{"text": "プログラミングの体験授業", "url": url}],
        }
        today = date(2026, 12, 7)
        self.assertEqual(supported_tags([event], today), {"event": {"it"}})
        for changed in (
            {"status": "cancelled"}, {"stale": True}, {"date": "2026-12-06"},
            {"activities": [{"text": "プログラミングの体験授業", "url": "https://unverified.example"}]},
            {"activities": [{"text": "体験授業・学校説明会", "url": url}]},
        ):
            with self.subTest(changed=changed):
                self.assertEqual(supported_tags([{**event, **changed}], today), {})

    def test_japan_monday_boundary(self):
        self.assertEqual(
            ranking_periods(datetime(2026, 12, 6, 14, 59, 59, tzinfo=timezone.utc)),
            ["day-2026-12-06", "week-2026-11-30", "all"],
        )
        self.assertEqual(
            ranking_periods(datetime(2026, 12, 6, 15, tzinfo=timezone.utc)),
            ["day-2026-12-07", "week-2026-12-07", "all"],
        )
