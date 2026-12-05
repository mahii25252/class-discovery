from datetime import date
from unittest import TestCase

from collector.__main__ import add_display_details
from collector.event_details import event_metadata, metadata
from collector.sources import PublicHTML, collect_page

DAY = date(2026, 12, 5)
URL = "https://school.example/events"


class EventDetailsTests(TestCase):
    def test_merges_public_program_and_eligibility_for_the_correct_day(self):
        p = PublicHTML()
        p.feed("""<h1>オープンキャンパス</h1>
            <h2>2026年12月12日(土)</h2>
            <p>2026年12月12日(土) 10:00 オープンキャンパス</p>
            <h3>体験授業</h3><p>プログラミングでゲームを作ってみよう。</p>
            <p>参加者にQUOカード1,000円分をプレゼント</p><p>対象：事前予約した高校生</p>
            <h2>2026年12月19日(土)</h2>
            <p>2026年12月19日(土) 10:00 オープンキャンパス</p>""")
        p.close()
        p.flush()
        rows = collect_page(p, {"kind": "calendar"}, URL, DAY)
        choices = [event_metadata([row], "オープンキャンパス") for row in rows if row["start"] == "10:00"]
        self.assertIn("it", choices[0]["fields"])
        self.assertIn("ゲーム", choices[0]["activities"][0]["text"])
        self.assertIn("事前予約した高校生", choices[0]["benefits"][0]["text"])
        self.assertNotIn("benefits", choices[-1])

    def test_bare_invitation_or_link_does_not_become_a_benefit_or_program(self):
        details = metadata([
            ("交通費補助はこちら", False),
            ("オープンスクールは体験授業を実施しません。", False),
            ("体験授業&学校説明会", False),
        ], URL)
        self.assertEqual(details, {"activities": [], "benefits": []})

    def test_ambiguous_same_day_does_not_assign_another_session(self):
        e = {"date": "2026-12-12", "time": None, "title": "オープンキャンパス", "official_url": URL}
        row = {"url": URL, "details": {"benefits": [{"text": "初回参加でギフト券", "kind": "gift", "url": URL}]}}
        self.assertNotIn("benefits", add_display_details([e], {e["date"]: [
            {**row, "start": "10:00"}, {**row, "start": "15:00"},
        ]})[0])
