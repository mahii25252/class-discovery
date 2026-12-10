from datetime import date, datetime
import unittest
from unittest.mock import patch

from collector import __main__ as collector
from collector.schedule import exclusion_reason
from collector.sources import PublicHTML, collect_page

DAY = date(2026, 12, 10)
NOW = datetime(2026, 12, 10, 12, tzinfo=collector.JAPAN)
SCHOOL = {"code": "test", "name": "架空高校", "kind": "high_school"}
SOURCE = {"kind": "calendar", "url": "https://school.example/oc", "weekday_year": True}
FIRST = "<p>開催日 2026年12月12日(土) 10:00 学校説明会</p>"
SECOND = "<p>開催日 2026年12月19日(土) 14:00 学校説明会</p>"
NOTICE = "<p>悪天候による学校説明会の中止は12月11日(金)16時までにお知らせします。</p>"


def page(html):
    parser = PublicHTML()
    parser.feed(html)
    parser.close()
    parser.flush()
    return parser


def collect(html, previous=None, *, sources=(SOURCE,), kind="high_school", strict=False):
    with patch.object(collector, "read_html", side_effect=lambda s: (page(html), s["url"])):
        return collector.collect_school({**SCHOOL, "kind": kind}, sources, previous or {}, DAY, NOW, strict=strict)


class ScheduleSafetyTests(unittest.TestCase):
    def test_head_candidate_ids_and_fingerprint_are_identical(self):
        html = "<h1>学校説明会</h1><h2>開催案内</h2>" + FIRST + NOTICE
        with patch.object(collector, "read_html", return_value=(page(html), SOURCE["url"])):
            candidates = collector.gather([SOURCE], DAY)
        # Values from running this fixture through 0ca49f3.
        self.assertEqual({day: [r["id"] for r in rows] for day, rows in candidates.items()}, {
            "2026-12-11": ["3432ff131e6520bdd212"], "2026-12-12": ["efec9b4a1c8087647fa3"],
        })
        state, outcome = collect(html)
        self.assertEqual(outcome, "updated")
        self.assertEqual(collector.EXTRACTOR_REVISION, 3)
        self.assertEqual(state["fingerprint"], "9f8450ec949fee2d7fa23fde30f54cb931cac10b0d5a779297a4dfadb52e3f1b")
        self.assertEqual([r["date"] for r in state["events"]], ["2026-12-12"])
        self.assertEqual(state["schedule_exclusions"][0]["reasons"], ["notice_or_deadline"])

    def test_unchanged_filters_matching_saved_events_and_keeps_unmatched(self):
        html = "<h1>学校説明会</h1>" + FIRST + NOTICE
        with patch.object(collector, "review_schedule", side_effect=lambda events, *_: {"events": events}):
            state, _ = collect(html)
        unmatched = {**state["events"][0], "id": "unmatched", "time": "09:00"}
        unmatched_day = {**unmatched, "id": "another-day", "date": "2026-12-20"}
        state["events"].extend([unmatched, unmatched_day])
        reviewed, outcome = collect(html, state)
        self.assertEqual(outcome, "unchanged")
        self.assertEqual({e["id"] for e in reviewed["events"]}, {state["events"][1]["id"], "unmatched", "another-day"})
        self.assertEqual(reviewed["schedule_exclusions"][0]["date"], "2026-12-11")

    def test_duplicate_core_candidate_keeps_both_headings_as_evidence(self):
        body = "<p>開催日 12/12(土) 10:00</p>"
        html = "<h1>学校説明会</h1><h2>配信期間</h2>" + body + "<h2>来場</h2>" + body
        result, _ = collect(html)
        self.assertEqual([e["date"] for e in result["events"]], ["2026-12-12"])

    def test_only_unambiguous_date_roles_are_excluded(self):
        cases = {
            "delivery_period": "<h2>配信期間</h2><p>開催日 12/12(土) 10:00</p>",
            "past_report": "<h2>開催レポート</h2><p>開催日 12/12(土) 10:00</p>",
            "junior_school": "<h2>中学校説明会</h2><p>開催日 12/12(土) 10:00</p>",
            "other_activity": "<p>冬期受験講習会</p><p>12/12(土) 10:00</p>",
            "external_fair": "<p>12/12(土) 10:00 進路相談会(外部企業主催)</p>",
            "wrong_year": "<p>開催日 2026年12月12日(日) 10:00 学校説明会</p>",
        }
        for reason, fragment in cases.items():
            with self.subTest(reason=reason):
                result, _ = collect("<h1>学校説明会</h1>" + fragment)
                self.assertEqual(result["events"], [])
                self.assertEqual(result["schedule_exclusions"][0]["reasons"], [reason])

    def test_preserves_joint_events_and_years_without_conflicting_evidence(self):
        for fragment in (
            "<h2>中学校・高校合同</h2>" + FIRST,
            "<p>学校説明会と受験講習会 12/12(土) 10:00</p>",
            "<p>学校説明会 12/12(土) 10:00。開催レポートはこちら</p>",
            "<p>学校説明会 12/12(土) 10:00、後日動画配信</p>",
            "<p>学校説明会 開催日 12/12(土) 10:00 申込期限 前日まで</p>",
            "<h2>2028年度入学希望者対象</h2><p>学校説明会 2/21(日) 10:00</p>",
            "<h2>2026年度オープンキャンパス</h2><p>開催日 令和9年3月20日(土) 13:00</p>",
            "<p>学校説明会 7/18(日) 10:00</p>",
        ):
            with self.subTest(fragment=fragment):
                result, _ = collect("<h1>学校説明会</h1>" + fragment)
                self.assertEqual(len(result["events"]), 1)

    def assert_date_evidence_is_retained(self, html, day, kind="high_school"):
        rows = collect_page(page(html), SOURCE, SOURCE["url"], DAY)
        matching = [row for row in rows if row["date"] == day]
        self.assertTrue(matching)
        for row in matching:
            for proof in row["schedule_proof"]:
                self.assertIsNone(exclusion_reason(row, kind, proof))
        result, _ = collect(html, kind=kind)
        self.assertIn(day, {event["date"] for event in result["events"]})

    def test_review_examples_keep_their_event_dates(self):
        cases = (
            ("high_school", "2026-12-12", "<h2>学校説明会</h2><p>12月12日(土) 9:30より受付開始 10:00開会</p>"),
            ("high_school", "2026-12-12", "<h2>学校説明会</h2><p>学校説明会 12月12日(土) 9:30より受付開始</p>"),
            ("high_school", "2026-12-12", "<h2>2027年度 高校入試説明会・学校説明会</h2><p>学校説明会 12月12日(土) 10:00</p>"),
            ("high_school", "2026-12-12", "<h2>令和9年度 生徒募集 学校説明会</h2><p>12月12日(土) 10:00 学校説明会</p>"),
            ("vocational_school", "2026-12-12", "<h2>2027年度オープンキャンパス</h2><p>12月12日(土) 10:00 オープンキャンパス</p>"),
            ("vocational_school", "2027-01-17", "<h2>オープンキャンパス2026</h2><p>オープンキャンパス 1月17日(日) 10:00</p>"),
            ("vocational_school", "2027-02-07", "<h2>2026年オープンキャンパス日程</h2><p>オープンキャンパス 2月7日(日) 10:00</p>"),
            ("vocational_school", "2027-01-17", "<h1>OPEN CAMPUS 2026 オープンキャンパス</h1><h2>1月</h2><p>1月17日(日) 10:00 オープンキャンパス</p>"),
            ("vocational_school", "2026-12-12", "<h2>2025年度 進路実績</h2><h3>オープンキャンパス</h3><p>オープンキャンパス 12月12日(土) 10:00</p>"),
            ("high_school", "2026-12-12", "<h2>オープンスクール</h2><p>昨年大好評で開催しました オープンスクール 12月12日(土) 10:00</p>"),
        )
        for kind, day, html in cases:
            with self.subTest(html=html):
                self.assert_date_evidence_is_retained(html, day, kind)

    def test_junior_mentions_do_not_exclude_high_school_events(self):
        cases = (
            "中学3年生対象 12/12(土) 10:00 中学入試の相談コーナーも併設",
            "学校説明会 12/12(土) 10:00 小学生対象の工作体験も同時開催",
            "小学生対象の説明会に関する資料も配りますが、学校説明会は12/12(土) 10:00",
            "中高合同学校説明会 12/12(土) 10:00 小学生対象の相談もあります",
            "中学3年生対象の学校説明会 12/12(土) 10:00",
            "中学三年生と保護者の学校説明会 12/12(土) 10:00",
        )
        for index, row in enumerate(cases):
            with self.subTest(row=row):
                heading = "中学校説明会" if index >= 4 else "学校説明会"
                self.assert_date_evidence_is_retained(f"<h2>{heading}</h2><p>{row}</p>", "2026-12-12")

    def test_fair_mentions_do_not_exclude_school_events(self):
        cases = (
            "12/12(土) 10:00 進路相談会ブースも併設",
            "外部主催の合同進路相談会出展の案内も配ります 12/12(土) 10:00",
            "12/12(土) 10:00 学校説明会・外部主催の合同進路相談会も案内",
            "12/12(土) 10:00 進路相談会(主催 本校)を併催",
            "12/12(土) 10:00 進路相談会ブース付き",
        )
        for row in cases:
            with self.subTest(row=row):
                self.assert_date_evidence_is_retained(f"<h2>学校説明会</h2><p>{row}</p>", "2026-12-12")

    def test_other_activity_mentions_do_not_exclude_school_events(self):
        cases = (
            "12/12(土) 10:00 受験講習会付き",
            "12/12(土) 10:00 礼拝行事も見学できます",
            "12/12(土) 10:00 ハンドベル定期演奏会を併催",
            "12/12(土) 10:00 学校説明会と就職相談会",
            "12/12(土) 10:00 同窓会総会への参加案内も配布します",
        )
        for row in cases:
            with self.subTest(row=row):
                self.assert_date_evidence_is_retained(f"<h2>学校説明会</h2><p>{row}</p>", "2026-12-12")

    def test_delivery_mentions_do_not_exclude_in_person_events(self):
        cases = (
            "<p>動画視聴期間とは別に、対面の学校説明会を12/12(土) 10:00から行います</p>",
            "<h2>配信期間</h2><h3>来場日程</h3><p>12/12(土) 10:00</p>",
            "<p>動画配信期間は後日ご案内、学校説明会は12/12(土) 10:00です</p>",
            "<p>12/12(土) 10:00 学校説明会、配信期間は後日お知らせ</p>",
            "<p>「配信期間の確認方法」の説明を含む対面開催 12/12(土) 10:00</p>",
        )
        for fragment in cases:
            with self.subTest(fragment=fragment):
                self.assert_date_evidence_is_retained("<h1>学校説明会</h1>" + fragment, "2026-12-12")

    def test_old_year_requires_a_matching_weekday_and_event_context(self):
        html = "<h2>2021年オープンキャンパス</h2><p>7月18日(日) 10:00 オープンキャンパス</p>"
        result, _ = collect(html)
        self.assertEqual(result["schedule_exclusions"][0]["reasons"], ["wrong_year"])
        self.assert_date_evidence_is_retained(
            "<h2>2021年度 進路実績</h2><h3>オープンキャンパス</h3><p>7月18日(日) 10:00</p>", "2027-07-18"
        )
        self.assert_date_evidence_is_retained(
            "<h1>2026</h1><h2>オープンキャンパス2025</h2><p>12月12日 10:00</p>", "2026-12-12"
        )
        result, _ = collect("<h2>2026年度学校説明会</h2><p>2026 5 月 9 日 (土) 9:00</p>")
        self.assertEqual(result["schedule_exclusions"][0]["reasons"], ["wrong_year"])

    def test_only_the_date_described_as_completed_is_a_report(self):
        result, _ = collect("<h2>学校説明会</h2><p>12/12(土) 10:00、学校説明会を開催しました。</p>")
        self.assertEqual(result["schedule_exclusions"][0]["reasons"], ["past_report"])
        result, _ = collect("<h2>オープンキャンパス</h2><p>12/12(土) 10:00 看護学科オープンキャンパスを開催しました。</p>")
        self.assertEqual(result["schedule_exclusions"][0]["reasons"], ["past_report"])
        self.assert_date_evidence_is_retained(
            "<h2>学校説明会</h2><p>学校説明会 12/12(土) 10:00、前回は体育館で開催しました。</p>", "2026-12-12"
        )
        self.assert_date_evidence_is_retained(
            "<h2>学校説明会の開催レポートと次回案内</h2><p>開催日 12/12(土) 10:00</p>", "2026-12-12"
        )
        self.assert_date_evidence_is_retained(
            "<h2>学校説明会 開催レポート</h2><h3>次回の開催日程</h3><p>開催日 12/12(土) 10:00</p>", "2026-12-12"
        )

    def test_clears_the_misparsed_time_only(self):
        result, _ = collect("<p>学校説明会 12/12(土) 受付:午後1時~ 開始:午後1時30分~</p>")
        self.assertEqual([(e["date"], e["time"]) for e in result["events"]], [("2026-12-12", None)])
        self.assertNotIn("schedule_exclusions", result)

    def test_preserves_reviewed_events_and_rejections_across_a_changed_fingerprint(self):
        state, _ = collect(FIRST)
        state["extraction_method"] = "sarashina"
        state["events"][0]["activities"] = [{"text": "英語体験", "url": SOURCE["url"]}]
        with patch.object(collector, "read_html", return_value=(page(FIRST + SECOND), SOURCE["url"])):
            rejected = collector.gather([SOURCE], DAY)["2026-12-19"][0]
        state["model_rejections"] = [collector.rejection_key(rejected)]
        changed = FIRST + SECOND + "<p>申込期限 前日まで</p><p>開催日 2027年1月16日(土) 10:00 学校説明会</p>"
        result, outcome = collect(changed, state, strict=True)
        self.assertEqual(outcome, "updated")
        self.assertEqual([r["date"] for r in result["events"]], ["2026-12-12", "2027-01-16"])
        self.assertEqual(result["events"][0], state["events"][0])
        self.assertEqual(result["model_rejections"], state["model_rejections"])
        self.assertEqual(result["fingerprint"], state["fingerprint"])

    def test_historical_rejection_still_blocks_an_automatic_form_option(self):
        form = {**SOURCE, "kind": "form"}
        html = "<h1>学校説明会</h1><select><option>12/12(土) 10:00 学校説明会</option></select>"
        with patch.object(collector, "read_html", return_value=(page(html), SOURCE["url"])):
            rejected = collector.gather([form], DAY)["2026-12-12"][0]
        state = {"model_rejections": [collector.rejection_key(rejected)]}
        result, _ = collect(html, state, sources=(form,))
        self.assertEqual(result["events"], [])

    def test_pending_historical_rejections_do_not_remove_an_existing_session(self):
        old, _ = collect(FIRST)
        old["extraction_method"] = "sarashina"
        with patch.object(collector, "read_html", return_value=(page(FIRST + SECOND), SOURCE["url"])):
            by_day = collector.gather([SOURCE], DAY)
        old["pending_model_rejections"] = [collector.rejection_key(row) for rows in by_day.values() for row in rows]
        updated, _ = collect(FIRST + SECOND, old)
        self.assertEqual(updated["events"], old["events"])
        self.assertEqual(updated["pending_model_rejections"], old["pending_model_rejections"])
