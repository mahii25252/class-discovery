from datetime import datetime
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from collector import __main__ as collector
from collector.schedule_html import bind_schedule_evidence, structured_candidates
from collector.sources import PublicHTML
from collector.verified import MAX_REQUESTS, SchoolRequests, fetch_candidates


NOW = datetime(2026, 12, 10, 12, tzinfo=collector.JAPAN)
HOME = "https://school.example/school/local/"
URL = HOME + "events"
SOURCE = {"kind": "calendar", "url": URL, "weekday_year": True}
SCHOOL = {"code": "school", "name": "学校", "kind": "high_school", "address": "岡山県岡山市北区"}


def parse(html):
    page = PublicHTML()
    page.feed(html)
    page.close()
    page.flush()
    return page


def structured(html, school=SCHOOL):
    page = parse(html)
    rows = bind_schedule_evidence(structured_candidates(page, URL, NOW.date()), page)
    return collector.verified_publication(school, {}, rows, NOW.isoformat(), None, NOW.date())["events"]


class StructuredScheduleTests(unittest.TestCase):
    def test_table_roles_preserve_two_start_times_and_skip_other_clock_columns(self):
        html = """<h1>学校説明会</h1><table>
          <tr><th>日時</th><th>開催時間</th><th>集合時間</th><th>終了時間</th><th>申込期限</th></tr>
          <tr><td>2027年1月9日(土)</td><td>10:00~/14:00~</td><td>09:50~</td>
              <td>15:30~</td><td>2027年1月8日(金) 23:59</td></tr></table>
          <table><tr><th>申込期間</th><td>2027年1月6日(水)21:00 ~ 2027年1月8日(金)23:59</td></tr></table>"""
        events = structured(html)
        self.assertEqual({(e["date"], e["time"]) for e in events},
                         {("2027-01-09", "10:00"), ("2027-01-09", "14:00")})

    def test_card_with_two_timed_slots_and_an_untimed_schedule(self):
        events = structured("""<h1>OPEN CAMPUS</h1><h2>2027年開催日程</h2>
          <div><p>1/9(土)</p><p>午前の部 10:30~12:00</p><p>午後の部 13:00~15:00</p></div>
          <div><p>1/10(日)</p><p>集合時間 09:30</p></div>""")
        self.assertEqual({(e["date"], e["time"]) for e in events},
                         {("2027-01-09", "10:30〜12:00"), ("2027-01-09", "13:00〜15:00"),
                          ("2027-01-10", None)})

    def test_calendar_date_column_carries_the_year_to_every_cell(self):
        events = structured("""<h1>オープンキャンパス</h1><h2>2027年日程</h2><table>
          <tr><td>1/9 土</td><td>1/10 日</td><td>1/11 月・祝</td></tr></table>""")
        self.assertEqual({e["date"] for e in events}, {"2027-01-09", "2027-01-10", "2027-01-11"})

    def test_each_named_table_row_has_its_own_event_type(self):
        events = structured("""<h1>2027年 学校説明会</h1><table>
          <tr><td>学校説明会</td><td>1/9(土) 10:00~</td></tr>
          <tr><td>演奏会</td><td>1/10(日) 10:00~</td></tr></table>""")
        self.assertEqual([e["date"] for e in events], ["2027-01-09"])

    def test_only_the_elementary_slot_is_withheld(self):
        events = structured("""<h1>体験授業</h1><h2>日程</h2><p>2027年1月9日(土)</p>
          <p>午前の部 10:00~11:00</p><p>午後の部 13:30~15:00</p>
          <p>対象</p><p>午前の部:小学4~6年生</p><p>午後の部:中高生</p>""",
                            {**SCHOOL, "kind": "university"})
        self.assertEqual([e["time"] for e in events], ["13:30〜15:00"])

    def test_parallel_timetable_starts_after_reception(self):
        events = structured("""<h1>学校説明会</h1><p>日時:2027年1月9日(土) 9:00~12:00 (2部制)</p>
          <p>会場:情報科 第1教室</p><p>音楽科 第2教室</p>
          <table><tr><th>情報科</th><th>第1部</th><th>第2部</th></tr>
          <tr><td>受付</td><td>9:00</td><td>10:00</td></tr>
          <tr><td>学校説明</td><td>9:15</td><td>10:15</td></tr></table>
          <table><tr><th>音楽科</th><th>第1部</th><th>第2部</th></tr>
          <tr><td>受付</td><td>9:00</td><td>10:00</td></tr>
          <tr><td>学校説明</td><td>9:15</td><td>10:15</td></tr></table>""")
        self.assertEqual({(e["time"], e["venue"]) for e in events},
                         {(time, room) for time in ("09:15", "10:15") for room in ("第1教室", "第2教室")})

    def test_verified_calendar_follows_anchored_html_under_one_request_budget(self):
        visited = []
        children = [HOME + f"child/{i}/" for i in range(12)]
        wrong_branch = "https://school.example/school/other/events"

        def fetch(url, hosts, *, before_request):
            before_request(url)
            visited.append(url)
            self.assertIn(urlsplit(url).hostname, hosts)
            if url == URL:
                html = '<h1>学校説明会</h1><a href="' + wrong_branch + '">学校説明会</a>'
                html += "".join(f'<a href="{child}">学校説明会の詳細</a>' for child in children)
            else:
                html = "<h1>学校説明会</h1><p>2027年1月9日(土) 10:00~11:00</p>"
            return html.encode(), "utf-8", url

        with patch("collector.verified.read_public", side_effect=fetch), patch(
            "collector.verified.is_public_host", return_value=True
        ):
            requests = SchoolRequests(HOME)
            _, _, rows = fetch_candidates(SOURCE, NOW.date(), requests)
        self.assertEqual(len(visited), MAX_REQUESTS)
        self.assertEqual(requests.count, MAX_REQUESTS)
        self.assertNotIn(wrong_branch, visited)
        self.assertEqual({r["date"] for r in rows}, {"2027-01-09"})

    def test_official_refresh_preserves_reviewed_id_and_fingerprint(self):
        old = {"id": "existing", "date": "2026-12-19", "time": None, "status": "scheduled",
               "school_code": "school", "title": "学校説明会", "venue": None,
               "official_url": URL, "source_urls": [URL], "application_windows": []}
        previous = {"extraction_method": "sarashina", "fingerprint": "reviewed",
                    "checked_at": NOW.isoformat(), "events": [old]}
        page = parse("<h1>学校説明会</h1><p>2027年1月9日(土) 10:00~11:00</p>")
        with patch.object(collector, "read_html", return_value=(page, URL)):
            state, _ = collector.collect_school(SCHOOL, [SOURCE], previous, NOW.date(), NOW)
        self.assertIn(old, state["events"])
        self.assertEqual(state["fingerprint"], "reviewed")
        self.assertEqual(state["extraction_method"], "sarashina")
        self.assertIn("2027-01-09", {event["date"] for event in state["events"]})
        public = {event["id"]: event for event in collector.public_events(state["events"])}
        self.assertEqual(public["existing"], old)


if __name__ == "__main__":
    unittest.main()
