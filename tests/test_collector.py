import csv
from datetime import date, datetime
import io
import json
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

from collector.__main__ import (
    JAPAN, RECHECK_BLOCKERS, archived_events, collect_school, event_records, model_selection, official_text_selection,
    published_status, shard_for,
)
from collector.registry import parse_csv
from collector.sources import PublicHTML, collect_page, date_spans
from collector.transport import Sarashina, SourceError, check_destination

TODAY = date(2026, 12, 5)
SCHOOL = {"code": "H133310000168", "name": "架空専門学校", "kind": "vocational_school"}
CALENDAR = {"kind": "calendar", "url": "https://school.example/oc", "weekday_year": True}
FORM = {"kind": "form", "url": "https://school.example/form", "weekday_year": True}


def candidates(html, source=CALENDAR):
    parser = PublicHTML()
    parser.feed(html)
    parser.close()
    parser.flush()
    return [{**row, "id": str(i)} for i, row in enumerate(collect_page(parser, source, source["url"], TODAY))]


class FakeModel:
    calls = 0

    def extract(self, school, items):
        self.calls += 1
        return [{
            "id": item["id"],
            "title": "根拠にないイベント名",
            "deadline_indexes": list(range(len(item["deadline_options"]))),
        } for item in items]


class CollectorTests(unittest.TestCase):
    def test_archive_preserves_recent_announcements_and_hides_registration(self):
        saved = {"id": "one", "date": "2026-12-05", "checked_at": "2026-12-05T09:00:00+09:00",
                 "status": "open", "registration_url": "https://school.example/form"}
        cancelled = {**saved, "checked_at": "2026-12-05T10:00:00+09:00", "status": "cancelled"}
        candidates = [cancelled, {**saved, "id": "today", "date": "2026-12-07"},
                      {**saved, "id": "old", "date": "2025-12-01"}]
        result = archived_events([saved], candidates, date(2026, 12, 7))
        self.assertEqual(result, [{**cancelled, "registration_url": None}])
        self.assertEqual(saved["registration_url"], "https://school.example/form")

    def test_roster_excludes_closed_and_unrelated_schools(self):
        text = io.StringIO()
        wr = csv.writer(text)
        wr.writerow(["文部科学省　学校コード一覧"])
        wr.writerow(["学校コード", "学校種", "都道府県番号", "学校名", "学校所在地", "属性情報\n廃止年月日"])
        wr.writerow(["H133310000168", "H1(専修)", "33(岡山)", "架空専門学校", "岡山市", ""])
        wr.writerow(["H133310000169", "H1(専修)", "33(岡山)", "廃止済み", "岡山市", "2026-04-01"])
        wr.writerow(["B133310000000", "B1(小学校)", "33(岡山)", "小学校", "岡山市", ""])
        records = list(parse_csv(text.getvalue().encode("utf-8-sig")))
        self.assertEqual([(e["code"], e["kind"]) for e in records], [(SCHOOL["code"], "vocational_school")])
        self.assertIn(shard_for(records[0]["code"]), range(12))

    def test_form_uses_active_event_options_and_rolls_over_year(self):
        rows = candidates('''
        <select><option value="">選択</option>
          <option value="open">12月12日(土) 10:00 オープンキャンパス</option>
          <option disabled value="closed">1月16日(土) 10:00 オープンキャンパス</option>
          <option value="next">1月23日(土) 10:00 オープンキャンパス</option>
          <option value="other">2月6日(土) 10:00 個別相談会</option>
        </select>
        <select><option value="not_event">3月13日(土) オープンキャンパス</option></select>
        ''', FORM)
        self.assertEqual([row["date"] for row in rows], ["2026-12-12", "2027-01-23"])
        self.assertEqual({row["status"] for row in rows}, {"open"})
        self.assertEqual(date_spans("1月23日 10:00", TODAY, weekday_inference=True), [])

    def test_deadlines_stay_with_their_events(self):
        rows = candidates("""
        <p>開催日 2027年1月16日(土) 10:00〜12:00 体験授業</p>
        <p>一次募集 締切 1月5日18:00</p>
        <p>二次募集 締切 1月13日24:00</p>
        <p>開催日 2027年1月23日(土) 14:00〜16:00 体験授業</p>
        <p>入学願書の締切 1月21日</p>
        <p>申込期限 前日まで</p>
        """)
        self.assertEqual(
            [[opt["deadline"] for opt in row["deadline_options"]] for row in rows],
            [["2027-01-05 18:00", "2027-01-13 24:00"], ["2027-01-22"]],
        )
        self.assertEqual([d["label"] for d in rows[0]["deadline_options"]], ["一次募集", "二次募集"])

    def test_admissions_dates_do_not_enter_the_catalog(self):
        rows = candidates("""
        <h1>2026年度オープンキャンパス</h1>
        <p>※各日、前日までにご予約下さい。</p>
        <p>2026年12月19日(土) 10:00〜12:30</p>
        <h3>一般入試日</h3>
        <p>第1回 2026年12月12日(土)</p>
        <h4>第2回</h4>
        <p>2027年2月20日(土)</p>
        <h3>次回オープンキャンパス</h3>
        <p>2027年3月13日(土) 10:00〜12:30</p>
        """, {**CALENDAR, "common_deadlines": True})
        self.assertEqual([item["date"] for item in rows], ["2026-12-19", "2027-03-13"])
        self.assertEqual([item["deadline_options"][0]["deadline"] for item in rows], ["2026-12-18", "2027-03-12"])

    def test_same_day_sessions_and_form_disagreement(self):
        rows = candidates("""
        <p>開催日 2026/12/12(土) 10:00〜12:30</p>
        <p>開催日 2026/12/12(土) 14:00〜16:30</p>
        <p>開催日 2027/3/9(火) 10:00〜12:30</p>
        """)
        form = candidates('<select><option>12月12日(土) 10:00 オープンキャンパス</option></select>', FORM)[0]
        rows.append({**form, "id": "form"})
        by_day = {day: [item for item in rows if item["date"] == day] for day in {row["date"] for row in rows}}
        selected = model_selection(SCHOOL, rows, FakeModel())
        events = event_records(SCHOOL, by_day, selected, TODAY, True)
        self.assertEqual([(event["time"], event["status"]) for event in events], [
            ("10:00〜12:30", "open"), ("14:00〜16:30", "needs_review"), ("10:00〜12:30", "needs_review"),
        ])
        self.assertEqual(events[0]["registration_url"], FORM["url"])
        self.assertEqual(events[0]["title"], "オープンキャンパス")

    def test_api_is_skipped_without_a_source_change(self):
        fresh = candidates('<select><option>12月12日(土) 10:00 オープンキャンパス</option></select>', FORM)
        model = FakeModel()
        now = datetime(2026, 12, 5, 12, tzinfo=JAPAN)
        with patch("collector.__main__.gather", return_value={"2026-12-12": fresh}):
            first, result = collect_school(SCHOOL, [FORM], {}, model, TODAY, now)
            self.assertEqual(result, "updated")
            second, result = collect_school(SCHOOL, [FORM], first, model, TODAY, now)
        self.assertEqual(result, "unchanged")
        self.assertEqual(second["events"], first["events"])
        self.assertEqual(model.calls, 1)
        with patch("collector.__main__.gather", return_value={"2026-12-12": fresh}):
            refreshed, result = collect_school(SCHOOL, [FORM], second, model, TODAY, now, force_model=True)
        self.assertEqual(result, "updated")
        self.assertTrue(refreshed["model_checked_now"])
        self.assertEqual(model.calls, 2)

    def test_forbidden_model_uses_only_explicit_official_events(self):
        rows = candidates(
            "<h2>オープンキャンパス</h2><p>12月12日(土) 10:00 受付中</p>"
            "<h2>学内行事</h2><p>12月13日(日) 10:00</p>"
        )
        both_days = {row["date"]: [row] for row in rows}
        model = Sarashina("test-key")
        forbidden = HTTPError("https://api.sarashina.ai/", 403, "Forbidden", {}, None)
        now = datetime(2026, 12, 5, 12, tzinfo=JAPAN)
        with patch("collector.__main__.gather", return_value=both_days), patch.object(
            model, "complete", side_effect=forbidden
        ) as complete:
            first, result = collect_school(SCHOOL, [CALENDAR], {}, model, TODAY, now)
            collect_school(SCHOOL, [CALENDAR], {}, model, TODAY, now)
        self.assertEqual(result, "updated")
        self.assertEqual(first["model_error"], "sarashina_http_403")
        self.assertEqual([(event["date"], event["status"]) for event in first["events"]],
                         [("2026-12-12", "needs_review")])
        self.assertEqual(complete.call_count, 1)

    def test_only_sarashina_http_errors_stop_a_nationwide_recheck(self):
        now = datetime(2026, 12, 5, 12, tzinfo=JAPAN)
        rows = candidates('<p>開催日 12月12日(土) 10:00 オープンキャンパス</p>')
        source_error = HTTPError(CALENDAR["url"], 403, "Forbidden", {}, None)
        with source_error, patch("collector.__main__.gather", side_effect=source_error):
            record, outcome = collect_school(SCHOOL, [CALENDAR], {}, FakeModel(), TODAY, now, force_model=True)
        self.assertEqual(outcome, "failed")
        self.assertEqual(record["error"], "http_403")
        self.assertNotIn(record["error"], RECHECK_BLOCKERS)
        self.assertFalse(record["model_checked_now"])

        for status in (401, 403, 429):
            with self.subTest(status=status):
                model = Sarashina("test-key")
                api_error = HTTPError("https://api.sarashina.ai/", status, "API error", {}, None)
                with api_error, patch.object(model, "complete", side_effect=api_error), patch(
                    "collector.__main__.gather", return_value={"2026-12-12": rows}
                ):
                    record, _ = collect_school(SCHOOL, [CALENDAR], {}, model, TODAY, now, force_model=True)
                problem = record.get("error") or record.get("model_error")
                self.assertEqual(problem, f"sarashina_http_{status}")
                self.assertIn(problem, RECHECK_BLOCKERS)

    def test_failed_refresh_keeps_old_data_but_drops_open_status(self):
        old = {
            "checked_at": "2026-12-04T16:00:00+09:00",
            "events": [{"status": "open", "application_windows": []}],
        }
        now = datetime(2026, 12, 5, 12, tzinfo=JAPAN)
        with patch("collector.__main__.gather", side_effect=SourceError("unexpected_redirect")):
            updated, result = collect_school(SCHOOL, [FORM], old, FakeModel(), TODAY, now)
        self.assertEqual(result, "failed")
        self.assertEqual(updated["checked_at"], old["checked_at"])
        self.assertEqual(published_status(updated["events"][0], updated, now)["status"], "needs_review")

    def test_date_only_deadline_last_through_that_day(self):
        now = datetime(2026, 12, 5, 19, tzinfo=JAPAN)
        record = {"checked_at": "2026-12-05T11:00:00+09:00"}
        event = {"status": "open", "application_windows": [
            {"deadline": "2026-12-05 18:00"},
            {"deadline": "2026-12-05"},
        ]}
        self.assertEqual(published_status(event, record, now)["status"], "open")
        self.assertEqual(published_status(event, record, now.replace(day=6, hour=1))["status"], "closed")

    def test_redirect_policy(self):
        check_destination("https://school.example/calendar", {"school.example"})
        for url in ("http://school.example/calendar", "https://other.example/", "https://me@school.example/calendar"):
            with self.assertRaises(SourceError):
                check_destination(url, {"school.example"})


if __name__ == "__main__":
    unittest.main()


class PublishedRowsTests(unittest.TestCase):
    def test_table_attaches_program_and_application_window_to_the_same_row(self):
        rows = candidates("""
          <h1>オープンキャンパス</h1>
          <table>
            <thead><tr><th>開催日</th><th>時間</th><th>開催名</th><th>体験内容</th><th>申込期間</th></tr></thead>
            <tbody>
              <tr><td>2027年1月16日</td><td>10:00〜11:30</td><td>ゲーム制作体験</td>
                <td>ロボット操作</td><td>12月21日 09:00〜1月13日 18:00</td></tr>
              <tr><td>2027年1月23日</td><td>14:00〜15:30</td><td>パスタ体験講座</td>
                <td>生地のこね方実習</td><td>1月10日〜1月20日</td></tr>
            </tbody>
          </table>
        """)
        self.assertEqual([row["date"] for row in rows], ["2027-01-16", "2027-01-23"])
        self.assertEqual(rows[0]["source_title"], "ゲーム制作体験")
        self.assertEqual(rows[0]["details"]["activities"][0]["text"], "ロボット操作")
        self.assertEqual(rows[1]["details"]["activities"][0]["text"], "生地のこね方実習")
        windows = [row["deadline_options"][0] for row in rows]
        self.assertEqual([item["opens_at"] for item in windows], ["2026-12-21 09:00", "2027-01-10"])
        self.assertEqual([item["deadline"] for item in windows], ["2027-01-13 18:00", "2027-01-20"])

    def test_inline_official_dates_do_not_publish_registration_dates_as_events(self):
        rows = candidates("""
          <p>オープンキャンパス 開催日 2026年12月12日 10:00
          申込期間 2026年12月7日〜2026年12月10日
          開催日 2026年12月19日 14:00
          申込期間 2026年12月14日〜2026年12月17日</p>
        """)
        self.assertEqual([(row["date"], row["time"]) for row in rows],
                         [("2026-12-12", "10:00"), ("2026-12-19", "14:00")])
        self.assertEqual([row["deadline_options"][0]["opens_at"] for row in rows], ["2026-12-07", "2026-12-14"])
        self.assertEqual([row["deadline_options"][0]["deadline"] for row in rows], ["2026-12-10", "2026-12-17"])

    def test_embedded_signup_options_keep_date_reception_and_form_time_separate(self):
        rows = candidates("""
          <p>12/9(水)17時半～受付</p>
          <p>この日はパスタを作ってみよう。</p>
          <h2>オープンキャンパスお申込みフォーム</h2>
          <p>お申し込みは開催前日の17：00までの受付です</p>
          <table><tr><th>参加希望日</th><td><select>
            <option value="">選択</option>
            <option value="first">12/9(水)17：45～ パスタ</option>
            <option value="second">12/19(土)デザート</option>
            <option disabled value="full">1/13(水)17：45～ カルボナーラ</option>
          </select></td></tr></table>
        """)
        options = [row for row in rows if row["form"]]
        self.assertEqual([row["evidence"] for row in options], ["12/9(水)17:45~ パスタ", "12/19(土)デザート"])
        records = event_records(SCHOOL, {
            day: [row for row in rows if row["date"] == day] for day in ["2026-12-09", "2026-12-19"]
        }, official_text_selection(rows), TODAY, False)
        self.assertEqual([event["date"] for event in records], ["2026-12-09", "2026-12-19"])
        self.assertIsNone(records[0]["time"])
        self.assertEqual(records[0]["reception_time"], "17:30")
        self.assertEqual(records[0]["form_time"], "17:45")
        self.assertEqual(records[0]["application_windows"][0]["deadline"], "2026-12-08 17:00")
        self.assertNotIn("reception_time", records[1])
        self.assertNotIn("form_time", records[1])
        self.assertEqual(records[1]["application_windows"][0]["deadline"], "2026-12-18 17:00")

        model = Sarashina("test-key")
        model_output = {"events": [{"id": options[0]["id"], "title": "", "time": "20:15", "deadline_indexes": [0]}]}
        with patch.object(model, "complete", return_value=model_output) as complete:
            selected = model_selection(SCHOOL, [options[0]], model)
        payload = json.loads(complete.call_args.args[0]["messages"][1]["content"])
        self.assertIsNone(payload["candidates"][0]["time"])
        self.assertEqual(payload["candidates"][0]["form_time"], "17:45")
        self.assertIn("17:45", payload["candidates"][0]["time_evidence"])
        record, = event_records(SCHOOL, {"2026-12-09": [options[0]]}, selected, TODAY, False)
        self.assertIsNone(record["time"])

    def test_timing_cues_prevent_swapping_clocks_or_joining_an_invalid_range(self):
        rows = candidates("""
          <h2>学校説明会</h2>
          <p>開催日 12/12(土) 当日受付 13:30 開始 14:00 終了 16:00</p>
          <p>開催日 12/19(土) 13:30〜13:00</p>
          <p>開催日 12/26(土) お申し込みは前日の17:00まで</p>
        """)
        self.assertEqual(rows[0]["reception_time"], "13:30")
        self.assertEqual(rows[0]["time"], "14:00")
        self.assertIsNone(rows[1]["time"])
        self.assertIsNone(rows[2]["time"])

    def test_split_registration_dates_do_not_hide_the_actual_school_sessions(self):
        page = """
          <h1>中学生の皆様へ</h1>
          <h3>第3回学校説明会</h3>
          <h4>日時</h4>
          <p>12月19日(土)</p>
          <ul>
            <li>受付:09:00<br>開始:09:20</li>
            <li>受付:10:20<br>開始:10:40</li>
          </ul>
          <h4>申込について</h4>
          <p>受付は終了しました。</p>
          <p>以下より12月8日(火)17:00までにお申し込みください。</p>
          <p>12月14日(月)以降に受付確定のメールを送信します。</p>
          <h3>学校説明会について</h3>
          <p>12月19日(土)</p>
          <p>申込期間:11月9日(月)17:00 ～<br>12月8日(火)17:00</p>
        """
        rows = candidates(page)
        self.assertEqual({row["date"] for row in rows}, {"2026-12-19"})
        records = event_records(SCHOOL, {"2026-12-19": rows}, official_text_selection(rows), TODAY, False)
        self.assertEqual(
            [(event["time"], event["title"], event["status"]) for event in records],
            [("09:20", "第3回学校説明会", "closed"), ("10:40", "第3回学校説明会", "closed")],
        )
        self.assertEqual(
            [event["application_windows"][0]["deadline"] for event in records],
            ["2026-12-08 17:00", "2026-12-08 17:00"],
        )
        one_full_session = candidates(page.replace("受付は終了しました。", "第1部は定員に達しました。"))
        self.assertEqual({row["status"] for row in one_full_session}, {"scheduled"})

    def test_standalone_start_does_not_become_a_deadline(self):
        rows = candidates("""
          <h1>オープンキャンパス</h1>
          <p>開催日：2026年12月12日 10:00</p>
          <p>申込開始日：2026年12月7日 09:00</p>
          <p>申込期限：2026年12月10日 18:00</p>
        """)
        self.assertEqual(len(rows), 1)
        self.assertEqual([row["deadline"] for row in rows[0]["deadline_options"]], [None, "2026-12-10 18:00"])
        result = event_records(SCHOOL, {"2026-12-12": rows}, official_text_selection(rows), TODAY, False)
        self.assertEqual(result[0]["application_windows"], [
            {"label": None, "url": CALENDAR["url"], "deadline": "2026-12-10 18:00",
             "opens_at": "2026-12-07 09:00", "condition": "fixed_deadline"},
        ])
