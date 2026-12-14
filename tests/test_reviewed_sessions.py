from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import URLError

from collector import __main__ as collector
from collector import reviewed
from collector.registry import write_json
from collector.robots import url_key
from collector.reviewed import (
    ReviewedRequests, inherit_ids, load_reviewed, valid_evidence_dates, watch_page, watch_reviewed,
)
from collector.reviewed_dates import evidence_date_check
from collector.reviewed_html import ReviewedHTML
from collector.reviewed_recurrence import japanese_holidays, recurrence_title, recurring_slot_indices
from collector.sources import PublicHTML, collect_page
from collector.schedule_html import bind_schedule_evidence
from scripts.import_reviewed_sessions import import_school, load_labels, main, merge_sessions, reason_summary

CODE = "D123456789012"
HOME = "https://school.example.jp/schools/school-a/"
URL = HOME + "events"
NOW = datetime(2026, 12, 10, 12, tzinfo=timezone(timedelta(hours=9)))
SCHOOL = {"code": CODE, "name": "テスト校", "kind": "high_school", "address": ""}
SESSION = {
    "date": "2026-12-12", "start": "10:00", "name": "学校説明会",
    "status": "scheduled", "url": URL, "evidence": "１２月１２日（土） 学校説明会",
}


def page(html):
    parsed = PublicHTML()
    parsed.feed(html)
    parsed.close()
    parsed.flush()
    return parsed


def raw_session(**values):
    return {"certainty": "sure", **SESSION, **values}


def snapshot(**values):
    return {"home": HOME, "pages": [URL], "seen": ["12-12", "12-15"], "checked_at": NOW.isoformat(),
            "sessions": [SESSION], **values}


class ImportReviewedTests(unittest.TestCase):
    def test_checks_proof_url_date_weekday_and_optional_details(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            other = HOME + "second"
            foreign = HOME.replace("school-a", "school-b") + "events"
            fixtures = {
                URL: "１２月１２日（土） 学校説明会\nプログラミング体験\n１２月１３日（月）\n12月14日(月) 中止",
                other: "12月15日(火)\nギフト券を進呈",
                foreign: SESSION["evidence"],
            }
            pages = []
            for i, (url, body) in enumerate(fixtures.items()):
                filename = f"{i}.html"
                (root / filename).write_text(f"<p>{body}</p>", encoding="utf-8")
                pages.append({"status": "saved", "file": filename, "final_url": url, "fetched_at": NOW.isoformat()})
            (root / "pages.txt").write_text("".join(f"## {url}\n{body}\n" for url, body in fixtures.items()),
                                            encoding="utf-8")
            write_json(root / "school.json", {"official_homepage": HOME, "sources": []})
            write_json(root / "pages.json", {"pages": pages})
            label = {"code": CODE, "readable": True, "traps": [{"date": "2026-12-16"}], "sessions": [
                raw_session(activities=[{"text": "プログラミング体験", "url": URL},
                                        {"text": "プログラミング体験", "url": other}],
                            benefits=[{"kind": "gift", "text": "ギフト券を進呈", "url": other}],
                            registration_url=foreign),
                raw_session(date="2026-12-13", evidence="１２月１３日（月）"),
                raw_session(date="2026-12-17"),
                raw_session(evidence="12月12日(土) 説明会"),
                raw_session(start="9:0"),
                raw_session(url=foreign),
                raw_session(status="cancelled"),
                raw_session(certainty="unsure"),
                raw_session(date="2026-12-09"),
            ]}
            log = []
            school = import_school(label, root, "2026-12-10", log)
            self.assertEqual(len(school["sessions"]), 1)
            self.assertIn("12-15", school["seen"])
            self.assertIn("2026-12-16", school["seen"])
            self.assertEqual(school["sessions"][0]["activities"], [{"text": "プログラミング体験", "url": URL}])
            self.assertEqual(school["sessions"][0]["benefits"][0]["kind"], "gift")
            self.assertCountEqual([row["reason"] for row in log], [
                "page_outside_scope", "registration_url_outside_scope", "source_url_corrected",
                "evidence_weekday", "evidence_date", "missing_excerpt", "invalid_time", "unverified_url",
                "cancelled", "unsure", "past",
            ])
            self.assertNotIn("registration_url", school["sessions"][0])

    def test_drops_denied_evidence_and_shortens_only_a_source_verified_excerpt(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            denied = HOME + "restricted"
            redirected = HOME + "redirected"
            original = "看護師の仕事に触れ、病院で使う道具の説明を聞きながら血圧測定や脈拍の数え方を練習する看護実習です。"
            missing = original + "予約不要です。"
            benefit = "ギフト券は事前に予約された参加者のうち条件に該当する方に当日の受付会場でお渡しします。"
            kept = "用" * 40
            lines = [SESSION["evidence"], original, benefit, kept]
            content = "\n".join(lines)
            manifests = []
            page_text = []
            for i, (requested, final) in enumerate(((URL, URL), (denied, redirected))):
                filename = f"{i}.html"
                (root / filename).write_text("".join(f"<p>{line}</p>" for line in lines), encoding="utf-8")
                manifests.append({"status": "saved", "file": filename, "url": requested, "final_url": final,
                                  "fetched_at": NOW.isoformat()})
                page_text.append(f"## {final}\n{content}\n")
            (root / "pages.txt").write_text("".join(page_text), encoding="utf-8")
            write_json(root / "school.json", {"official_homepage": HOME})
            write_json(root / "pages.json", {"pages": manifests})
            label = {"code": CODE, "readable": True, "sessions": [
                raw_session(activities=[{"text": original, "url": URL}, {"text": missing, "url": URL},
                                        {"text": kept, "url": URL}, {"text": original, "url": redirected}],
                            benefits=[{"kind": "gift", "text": benefit, "url": URL}]),
                raw_session(url=redirected, start="15:00"),
            ]}
            log = []
            result = import_school(label, root, "2026-12-10", log,
                                   excluded={url_key(denied + "#note")}, names={original: "看護体験", missing: "別の体験"})
            self.assertEqual(result["pages"], [URL])
            session, = result["sessions"]
            self.assertEqual(session["activities"], [{"text": "看護体験", "url": URL}, {"text": kept, "url": URL}])
            self.assertNotIn("benefits", session)
            self.assertCountEqual([entry["reason"] for entry in log], [
                "robots_disallowed_page", "robots_disallowed_session", "benefits_long_excerpt",
                "activities_missing_excerpt", "activities_robots_disallowed",
            ])
            public = reviewed.reviewed_event(CODE, session, "short")
            self.assertEqual(collector.supported_tags([public], NOW.date()), {"short": {"medical"}})

    def test_falls_back_to_allowed_html_attributes_and_decoded_json(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            form = HOME + "form"
            denied = HOME + "blocked"
            write_json(root / "school.json", {"official_homepage": HOME})
            bodies = {
                URL: "<p>予定一覧</p>",
                form: (
                    '<option value="2026-12-19">第3回</option>'
                    '<a href="?event_date=2026%2F12%2F20">選択</a>'
                    '<script type="application/json">{"class":"\\u30ed\\u30dc\\u30c3\\u30c8を作る",'
                    '"date":"2026-12-21"}</script>'
                    '<p>医療機器を使う<span>体験講座</span></p>'
                    '<p>交通費補助は<br><strong>対象地域のみ</strong></p>'
                    '<!-- 2026-12-23 -->'
                ),
                denied: '<input value="2026-12-22">',
            }
            manifest = []
            for index, (url, body) in enumerate(bodies.items()):
                filename = f"{index}.html"
                (root / filename).write_text(body, encoding="utf-8")
                manifest.append({"status": "saved", "file": filename, "final_url": url, "fetched_at": NOW.isoformat()})
            write_json(root / "pages.json", {"pages": manifest})
            # The second page has no section in this capped text export.
            (root / "pages.txt").write_text(f"## {URL}\n予定一覧\n", encoding="utf-8")
            label = {"code": CODE, "readable": True, "sessions": [
                raw_session(evidence='value="2026-12-19"', date="2026-12-19",
                            activities=[{"text": "ロボットを作る", "url": URL}],
                            benefits=[{"kind": "transport", "text": "交通費補助は\n対象地域のみ", "url": form}]),
                raw_session(evidence="event_date=2026/12/20", date="2026-12-20"),
                raw_session(evidence="2026-12-21", date="2026-12-18"),
                raw_session(evidence="2026-12-22", date="2026-12-22"),
                raw_session(evidence="2026-12-23", date="2026-12-23"),
                raw_session(evidence="医療機器を使う体験講座", date="2026-12-26"),
            ]}
            log = []
            school = import_school(label, root, "2026-12-10", log, excluded={url_key(denied)})
            self.assertEqual([(item["date"], item["url"]) for item in school["sessions"]],
                             [(day, form) for day in ("2026-12-19", "2026-12-20", "2026-12-26")])
            self.assertEqual(school["sessions"][0]["activities"], [{"text": "ロボットを作る", "url": form}])
            self.assertEqual(school["sessions"][0]["benefits"][0]["url"], form)
            self.assertIn("2026-12-21", school["seen"])
            self.assertNotIn("date_unobservable", school["sessions"][0])
            self.assertCountEqual([item["reason"] for item in log], [
                "robots_disallowed_page", "evidence_date", "missing_excerpt", "comment_only_excerpt",
                "date_unobservable", "month_not_in_excerpt", "excerpt_from_html",
                *(["excerpt_from_html", "source_url_corrected"] * 4),
            ])

    def test_reason_summary_has_unique_school_count_and_five_examples(self):
        log = [{"reason": "recurring_slots", "code": f"school{index % 2}", "date": str(index)}
               for index in range(7)]
        log.append({"reason": "merged", "code": "school0", "count": 4})
        summary = reason_summary(log)
        self.assertEqual(summary["recurring_slots"]["school_count"], 2)
        self.assertEqual(summary["recurring_slots"]["count"], 7)
        self.assertEqual(len(summary["recurring_slots"]["examples"]), 5)
        self.assertEqual(summary["merged"]["count"], 4)

    def test_linked_weekday_and_explicit_year(self):
        self.assertIsNone(valid_evidence_dates("12月15日（火）・17日（木）・18日（金）",
                                               datetime(2026, 12, 17).date()))
        self.assertEqual(valid_evidence_dates("2026-12-15 14:00 (水)", datetime(2026, 12, 15).date()),
                         "evidence_weekday")
        self.assertEqual(valid_evidence_dates("2025年12月12日", NOW.date().replace(day=12)), "evidence_date")
        self.assertIsNone(valid_evidence_dates("12月12日(土)／12/18(金)", NOW.date().replace(day=12)))

    def test_date_examples_and_actual_conflicts(self):
        accepted = [
            ("R9/1/9実施予定", "2027-01-09", False),
            ("202703.17(水)", "2027-03-17", False),
            ("202612.15Tue", "2026-12-15", False),
            ("2026 12.7~18 個別入試相談会", "2026-12-16", False),
            ("12/17・19オープンスクール開催", "2026-12-19", False),
            ("12月12日14:00～入試説明会", "2026-12-12", False),
            ("12月14日(月)から18日(金)", "2026-12-16", False),
            ("令和9年1月12日(火)～令和9年1月15日(金)", "2027-01-14", False),
            ("12月30日(水)〜1月3日(日)", "2027-01-02", False),
            ("第16回19日(土)受付中", "2026-12-19", True),
            ("13 (土) OC", "2027-03-13", True),
            ("16", "2027-01-16", True),
            ("13(残席僅か)", "2027-01-16", True),
            ("学校説明会を開催", "2027-01-16", True),
        ]
        for evidence, date_text, month_missing in accepted:
            with self.subTest(evidence=evidence):
                self.assertEqual(evidence_date_check(evidence, date.fromisoformat(date_text)), (None, month_missing))
        conflicts = [
            ("R9/1/9実施予定", "2026-01-09", "evidence_date"),
            ("16", "2027-01-17", "evidence_date"),
            ("第16回19日(土)受付中", "2026-12-16", "evidence_date"),
            ("202703.17(火)", "2027-03-17", "evidence_weekday"),
            ("12月14日(月)から18日(金)", "2026-12-19", "evidence_date"),
            ("12月14日(火)から18日(金)", "2026-12-17", "evidence_weekday"),
            ("13 (日) OC", "2027-03-13", "evidence_weekday"),
            ("(日) 学校説明会", "2027-03-13", "evidence_weekday"),
        ]
        for evidence, date_text, reason in conflicts:
            with self.subTest(evidence=evidence):
                self.assertEqual(evidence_date_check(evidence, date.fromisoformat(date_text))[0], reason)

    def test_later_batch_is_authoritative_even_if_unreadable(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            write_json(folder / "r2.json", {"schools": [{"code": CODE, "readable": True, "sessions": [SESSION]}]})
            label = {"code": CODE, "readable": False, "sessions": []}
            write_json(folder / "r10.json", {"schools": [label]})
            log = []
            self.assertEqual(load_labels(folder, log), {CODE: label})
            self.assertEqual(log, [{"code": CODE, "file": "r10.json", "reason": "superseded_school"}])

    def test_update_batch_supersedes_review_batch(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            review = {"code": CODE, "readable": True, "sessions": [SESSION]}
            updated = {**review, "sessions": [{**SESSION, "name": "更新後の説明会"}]}
            write_json(folder / "r999.json", {"schools": [review]})
            write_json(folder / "u001.json", {"schools": [updated]})
            self.assertEqual(load_labels(folder, []), {CODE: updated})

    def test_import_excludes_other_audiences_and_hides_blank_names(self):
        with TemporaryDirectory() as temp:
            scratchpad = Path(temp)
            review = scratchpad / "review"
            root = review / "pages" / CODE
            output, report = scratchpad / "calendar.json", scratchpad / "report.json"
            excluded_day = "2026-12-19"
            excluded = raw_session(date=excluded_day, name="留学生専用説明会", evidence="12月19日(土) 留学生専用説明会")
            own_slot = raw_session(date=excluded_day, start="14:00", name="留学生専用説明会",
                                   evidence="12月19日(土) どなたでも参加可")
            hidden = "この講座では学生が楽しく学べる環境がそろっていることを参加者全員に広く知ってもらいます。"
            benefit = "オープンキャンパスに初めて参加する方に交通費としてクオカードを受付でお渡しします。"
            kept = raw_session(activities=[{"text": hidden, "url": URL}],
                               benefits=[{"text": benefit, "url": URL, "kind": "transport"}])
            write_json(review / "labels" / "r1.json", {"schools": [
                {"code": CODE, "readable": True, "sessions": [excluded, own_slot, kept]},
            ]})
            write_json(root / "school.json", {"official_homepage": HOME})
            write_json(root / "pages.json", {"pages": [
                {"status": "saved", "file": "01.html", "final_url": URL, "fetched_at": NOW.isoformat()},
            ]})
            lines = [excluded["evidence"], own_slot["evidence"], kept["evidence"], hidden, benefit]
            (root / "01.html").write_text("".join(f"<p>{line}</p>" for line in lines), encoding="utf-8")
            (root / "pages.txt").write_text(f"## {URL}\n" + "\n".join(lines), encoding="utf-8")
            write_json(review / "activity-names.json", {hidden: "", benefit: ""})
            write_json(review / "audience-exclude.json", [
                {"code": CODE, "date": excluded_day, "start": "10:00", "name": excluded["name"], "why": "留学生専用"},
                {"code": CODE, "date": "2026-12-20", "start": None, "name": "差し替え前の回", "why": "留学生専用"},
            ])
            with patch("sys.argv", ["import_reviewed_sessions", "--scratchpad", str(scratchpad),
                                    "--baseline", "2026-12-10", "--output", str(output), "--report", str(report)]), \
                    patch("builtins.print"):
                main()
            imported = load_reviewed(output)[CODE]
            self.assertEqual([(row["date"], row["start"]) for row in imported["sessions"]],
                             [("2026-12-12", "10:00"), (excluded_day, "14:00")])
            self.assertNotIn("activities", imported["sessions"][0])
            self.assertNotIn("benefits", imported["sessions"][0])
            self.assertIn(excluded_day, imported["seen"])
            self.assertIn("2026-12-20", imported["seen"])
            summary = json.loads(report.read_text())["summary"]["reasons"]
            self.assertEqual(summary["other_audience"], 1)
            self.assertEqual(summary["activities_hidden_excerpt"], 1)
            self.assertEqual(summary["benefits_hidden_excerpt"], 1)
            rule_addition = {"id": "rule", "date": "2026-12-20", "title": "差し替え前の回",
                             "time": None, "status": "scheduled", "application_windows": []}
            state = {"additions": {"events": [rule_addition], "checked_at": NOW.isoformat()}}
            events, _ = reviewed.publish_reviewed(CODE, imported, state, [], NOW)
            self.assertCountEqual([row["date"] for row in events], ["2026-12-12", excluded_day])

    def test_overnight_import_with_day_only_and_gzip(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            write_json(root / "school.json", {"official_homepage": HOME})
            write_json(root / "pages.json", {"pages": [
                {"status": "saved", "file": "01.html", "final_url": URL, "fetched_at": NOW.isoformat()},
            ]})
            (root / "pages.txt").write_text(f"## {URL}\n# 2027年1月\n16\n", encoding="utf-8")
            raw = gzip.compress("<h2>2027年1月</h2><p>16</p>".encode())
            (root / "01.html").write_bytes(raw)
            label = {"code": CODE, "readable": True, "sessions": [
                raw_session(date="2027-01-16", evidence="16", start="15:00", end="11:00"),
            ]}
            log = []
            result = import_school(label, root, "2026-12-10", log)
            self.assertEqual(len(result["sessions"]), 1)
            session = result["sessions"][0]
            self.assertEqual(session["start"], "15:00")
            self.assertNotIn("end", session)
            self.assertNotIn("date_unobservable", session)
            self.assertCountEqual([entry["reason"] for entry in log], ["end_dropped", "month_not_in_excerpt"])

    def test_consultations_at_distinct_campuses_stay_distinct(self):
        items = [
            ({"type": "consultation"}, {**SESSION, "name": "個別相談会", "venue": venue, "start": start})
            for venue in ("本部キャンパス", "東キャンパス") for start in ("10:00", "11:00")
        ]
        records = merge_sessions(items)
        events, _ = reviewed.publish_reviewed(CODE, snapshot(sessions=records), {}, [], NOW)
        self.assertCountEqual([event["venue"] for event in events], ["本部キャンパス", "東キャンパス"])
        self.assertEqual({event["time"] for event in events}, {"10:00"})
        self.assertEqual(len({event["id"] for event in events}), 2)

    def test_consultation_slots_and_exact_duplicate_are_merged(self):
        slot = {**SESSION, "name": "個別相談会", "end": "10:30"}
        later = {**slot, "start": "11:00", "end": "11:30"}
        original = {**SESSION, "activities": [{"text": "ロボット製作", "url": URL}]}
        records = merge_sessions([({"type": "consultation"}, slot), ({"type": "consultation"}, later), ({}, original)])
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["end"], "11:30")
        self.assertIn("個別相談会", records[0]["name"])
        self.assertIn("学校説明会", records[0]["name"])
        self.assertEqual(records[0]["activities"], original["activities"])

    def test_corrupt_or_absent_snapshot_falls_back(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "school-reviewed-sessions.json"
            self.assertEqual(load_reviewed(path), {})
            path.write_text('{"version":1,', encoding="utf-8")
            self.assertEqual(load_reviewed(path), {})
            for invalid in (
                {"date": "2026-02-29"}, {"start": "10:70"}, {"benefits": ["gift"]},
                {"deadlines": [{"deadline": "2027-01-01T13:00", "url": URL, "text": "期限"}]},
                {"url": URL.replace("school-a", "school-b")},
            ):
                write_json(path, {"version": 1, "schools": {CODE: snapshot(sessions=[{**SESSION, **invalid}])}})
                self.assertEqual(load_reviewed(path), {})
            write_json(path, {"version": 1, "schools": {CODE: snapshot()}})
            self.assertEqual(load_reviewed(path), {CODE: snapshot()})


class WatchReviewedTests(unittest.TestCase):
    def test_local_notices_and_different_event(self):
        self.assertEqual(watch_page(page("<p>12月12日(土) 午前10:00</p><p>12月13日(日) 中止</p>"), SESSION),
                         "present")
        self.assertEqual(watch_page(page("<tr><td>12/12(土)</td><td>10:00〜12:00</td><td>満席</td></tr>"), SESSION),
                         "closed")
        self.assertEqual(watch_page(page("<div><h2>12月12日(土)</h2><p>開催延期</p></div>"), SESSION),
                         "cancelled")
        self.assertEqual(watch_page(page("<p>12/12(土) 満席</p><p>12/12(土) 開催中止</p>"), SESSION),
                         "cancelled")
        self.assertEqual(watch_page(page("<div>12月12日(土) 悪天候で中止の場合があります</div>"), SESSION),
                         "present")
        self.assertEqual(watch_page(page("<div>12月12日(土) 天候など状況によっては、中止・延期の場合もあります</div>"),
                                    SESSION), "present")
        self.assertEqual(watch_page(page("<div>12月12日(土) 10:00 / 14:00 満席</div>"), SESSION),
                         "present")
        self.assertEqual(watch_page(page("<div>2025年12月12日(金)</div>"), SESSION), "missing")

    def test_watch_recognizes_ranges_compact_dates_and_month_context(self):
        cases = [
            ("<p>R9/1/9実施予定</p>", "2027-01-09"),
            ("<p>202703.17(水)</p>", "2027-03-17"),
            ("<p>202612.15Tue</p>", "2026-12-15"),
            ("<p>令和9年1月12日(火)〜令和9年1月15日(金)</p>", "2027-01-13"),
            ("<p>12月14日(月)から18日(金)</p>", "2026-12-16"),
            ("<div><p>12月</p><ul><li>第16回19日(土)受付中</li></ul></div>", "2026-12-19"),
            ("<h2>3月</h2><p>13 (土) OC</p>", "2027-03-13"),
            ("<div><div>12月</div><div><p>14日〜17日 入試相談</p></div></div>", "2026-12-16"),
            ("<table><tr><th colspan='2'>1月</th></tr><tr><td>16</td><td>10:00</td></tr></table>", "2027-01-16"),
        ]
        for html, day in cases:
            with self.subTest(html=html):
                self.assertEqual(watch_page(page(html), {**SESSION, "date": day}), "present")
        self.assertEqual(watch_page(page("<h2>2月</h2><p>13 (土) OC</p>"),
                                    {**SESSION, "date": "2027-03-13"}), "missing")
        self.assertEqual(watch_page(page("<p>1/16(土)〜1/22(金)の平日</p>"),
                                    {**SESSION, "date": "2027-01-17"}), "missing")

    def test_unobservable_has_fixed_45_day_limit_and_checks_cancellation(self):
        session = {**SESSION, "date": "2027-03-13", "date_unobservable": True}
        sample = snapshot(sessions=[session])
        key = next(iter(reviewed.reviewed_session_records(CODE, sample)))
        days = (15, 44, 45, 46)
        with patch("collector.reviewed.read_html", return_value=(page("<p>詳細は添付資料を参照</p>"), URL)):
            watch = {}
            for age in days:
                now = NOW + timedelta(days=age)
                watch = watch_reviewed({key: session}, watch, now, ReviewedRequests(HOME, [URL]))
                events, _ = reviewed.publish_reviewed(CODE, sample, {"watch": watch}, [], now)
                self.assertEqual(bool(events), age <= 45)
                self.assertTrue(watch[key]["unconfirmed"])
                self.assertFalse(watch[key]["removed"])
                if events:
                    self.assertFalse(events[0]["stale"])
        self.assertEqual(watch_page(page("<p>学校説明会は開催中止です</p>"), session), "cancelled")
        self.assertEqual(watch_page(page("<h2>学校説明会</h2><p>開催中止</p>"), session), "cancelled")
        self.assertEqual(watch_page(page("<p>別の体験入学は中止です</p>"), session), "unconfirmed")
        with patch("collector.reviewed.read_html", side_effect=URLError("offline")):
            later = NOW + timedelta(days=21)
            watch = watch_reviewed({key: session}, watch, later, ReviewedRequests(HOME, [URL]))
            events, _ = reviewed.publish_reviewed(CODE, sample, {"watch": watch}, [], later)
            self.assertTrue(events[0]["stale"])

    def test_hidden_dates_keep_a_session_present(self):
        for html in (
            '<option value="2026-12-12">select</option>',
            '<input type="hidden" value="2026-12-12">',
            '<a href="?event_date=2026%2F12%2F12">予約する</a>',
            '<script type="application/json">{"date":"2026\\u002d12\\u002d12"}</script>',
            '<script>slots.push("2026/12/12");</script>',
        ):
            with self.subTest(html=html):
                parser = ReviewedHTML()
                parser.feed(html)
                parser.close()
                parser.flush()
                self.assertEqual(watch_page(parser, SESSION), "present")

    def test_two_misses_outage_and_reappearance(self):
        sessions = {"session": SESSION}
        missing = page("<p>日程を更新しました</p>")
        present = page("<p>12月12日(土) 学校説明会</p>")
        with patch("collector.reviewed.read_html", side_effect=[
            (missing, URL), URLError("offline"), (missing, URL), (missing, URL), (present, URL),
        ]):
            watch = {}
            for hours in (1, 2, 3, 4, 5):
                watch = watch_reviewed(sessions, watch, NOW + timedelta(hours=hours), ReviewedRequests(HOME, [URL]))
                self.assertEqual(bool(watch["session"].get("removed")), hours == 4)
            self.assertEqual(watch["session"]["misses"], 0)

    def test_new_day_has_to_pass_same_gate_and_be_absent_from_snapshot(self):
        def candidate(day, title):
            source = {"kind": "calendar", "url": URL}
            parsed = page(f"<p>2026年12月{day}日 {title} 10:00〜12:00</p>")
            return bind_schedule_evidence(collect_page(parsed, source, URL, NOW.date()), parsed)

        rows = candidate(15, "学校説明会") + candidate(19, "学校説明会") + candidate(20, "出願期間 学校説明会")
        with patch("collector.reviewed.read_html", return_value=(page("<p>12月12日(土) 学校説明会</p>"), URL)), \
                patch.object(reviewed, "fetch_candidates", return_value=(None, URL, rows)) as fetch:
            state = reviewed.collect_reviewed(SCHOOL, snapshot(), {}, NOW + timedelta(days=1))
        self.assertNotIn("parser_factory", fetch.call_args.kwargs)
        self.assertEqual([event["date"] for event in state["additions"]["events"]], ["2026-12-19"])

    def test_freshness_and_status_keep_the_same_id(self):
        sample = snapshot(sessions=[{**SESSION, "date": "2027-02-13", "status": "open"}])
        event_id = next(iter(reviewed.reviewed_session_records(CODE, sample)))
        before = [{"id": "retained", "date": "2027-02-13", "time": None}]
        for days, stale in [(7, False), (15, True)]:
            events, ids = reviewed.publish_reviewed(CODE, sample, {}, before, NOW + timedelta(days=days))
            self.assertEqual(ids[event_id], "retained")
            self.assertEqual(events[0]["stale"], stale)
            self.assertEqual(events[0]["status"], "needs_review" if stale else "open")
        checked_at = (NOW + timedelta(days=17)).isoformat()
        state = {"ids": ids, "watch": {event_id: {"checked_at": checked_at, "status": "closed"}}}
        events, _ = reviewed.publish_reviewed(CODE, sample, state, [], NOW + timedelta(days=18))
        self.assertEqual((events[0]["id"], events[0]["status"], events[0]["stale"]), ("retained", "closed", False))
        state["watch"][event_id]["status"] = "cancelled"
        self.assertEqual(reviewed.publish_reviewed(CODE, sample, state, [], NOW + timedelta(days=18))[0], [])


class ReviewedRecurrenceTests(unittest.TestCase):
    def make_items(self, days, kind="school_info"):
        return [
            ({"type": kind}, {**SESSION, "date": day.isoformat(),
                              "name": f"第{index}回・学校説明会（土）" if index % 2 else "学校 説明会（火）"})
            for index, day in enumerate(days, 1)
        ]

    def test_counts_distinct_days_in_a_28_day_window(self):
        first = date(2027, 1, 1)
        days = [first + timedelta(days=offset) for offset in (*range(9), 27)]
        self.assertEqual(recurrence_title("第３回・学校 説明会（土曜）"), recurrence_title("学校説明会"))
        self.assertEqual(recurring_slot_indices(self.make_items(days)), set(range(10)))
        self.assertFalse(recurring_slot_indices(self.make_items(days[:-1] + [days[-1] + timedelta(days=1)])))
        self.assertFalse(recurring_slot_indices(self.make_items([first] * 15)))
        self.assertFalse(recurring_slot_indices(self.make_items(days, "trial_class")))

    def test_known_recurring_title_does_not_resurface_through_rule_additions(self):
        school = snapshot(sessions=[], recurring_titles=[recurrence_title("学校説明会")])
        addition = {"id": "rule", "date": "2026-12-20", "title": "学校説明会（第5回）",
                    "time": None, "status": "scheduled", "application_windows": []}
        saved = {"additions": {"events": [addition], "checked_at": NOW.isoformat()}}
        self.assertEqual(reviewed.publish_reviewed(CODE, school, saved, [], NOW)[0], [])

    def test_preserves_only_specific_changing_programs_and_weekend_open_campus(self):
        days = [date(2027, 1, n) for n in (9, 10, 11, 12, 13, 14, 15, 16, 17, 18)]
        self.assertIn(date(2027, 1, 11), japanese_holidays(2027))
        self.assertIn(date(2026, 9, 22), japanese_holidays(2026))
        self.assertIn(date(2027, 3, 22), japanese_holidays(2027))
        self.assertFalse(recurring_slot_indices(self.make_items(days, "open_campus")))
        self.assertEqual(recurring_slot_indices(self.make_items([*days[:-2], date(2027, 1, 19),
                                                                date(2027, 1, 20)], "open_campus")),
                         set(range(10)))
        items = self.make_items(days)
        for (_, session), text in zip(items, ("ロボットを作る", "ゲームの音を作る", "体験授業", *(["血圧測定体験"] * 7))):
            session["activities"] = [{"text": text, "url": URL}]
        self.assertEqual(recurring_slot_indices(items), set(range(2, 10)))


class ReviewedIDTests(unittest.TestCase):
    def test_unique_slot_venue_and_single_session_fallback(self):
        def event(id_, day, time, venue=None):
            return {"id": id_, "date": f"2026-12-{day}", "time": time, "venue": venue}

        previous = [event("a", 12, "10:00"), event("b", 12, "14:00"), event("c", 13, None),
                    event("d", 14, "10:00", "東"), event("e", 14, "10:00", "西")]
        current = [event("1", 12, "14:00〜16:00"), event("2", 12, "10:00", "本館"),
                   event("3", 13, "12:00"), event("4", 14, "10:00", "西"),
                   event("5", 14, "10:00", "東")]
        expect = dict(zip("12345", "baced"))
        self.assertEqual(inherit_ids(current, previous, {}), expect)
        self.assertEqual(inherit_ids(current, [], deepcopy(expect)), expect)

    def test_persisted_binding_cannot_reuse_another_records_id(self):
        current = [
            {"id": "a", "date": "2026-12-12", "time": "10:00"},
            {"id": "b", "date": "2026-12-12", "time": "12:00"},
        ]
        assigned = inherit_ids(current, [], {"a": "b"})
        self.assertEqual(assigned["a"], "b")
        self.assertRegex(assigned["b"], r"^[0-9a-f]{20}$")
        self.assertEqual(assigned, inherit_ids(current, [], assigned))

    def test_no_guess_on_ambiguous_previous_sessions(self):
        current = [{"id": "new", "date": "2026-12-12", "time": "10:00"}]
        prior = [{**current[0], "id": id_} for id_ in ("old1", "old2")]
        self.assertEqual(inherit_ids(current, prior, {}), {"new": "new"})
