from datetime import datetime, date, timezone, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from collector.date_judge.candidates import TrialHTML, collect, excerpt_for
from collector.date_judge.inference import InferenceError
from collector.date_judge.publication import model_additions
from collector.date_judge.queue import add_page_questions, prune_questions
from collector.date_judge.school_names import build_index, read_index, short_forms
from collector.date_judge.verification import verify
from collector.registry import write_json
from collector.reviewed import ReviewedRequests, cached_reviewed_page, publish_reviewed
from scripts.judge_school_dates import _question_order, judge

CODE = "D123456789012"
HOME = "https://school.example/"
URL = HOME + "events"
NOW = datetime(2026, 12, 10, 12, tzinfo=timezone(timedelta(hours=9)))
SCHOOL = {"code": CODE, "name": "テスト校", "kind": "high_school", "address": "岡山県岡山市"}


def parsed(body):
    page = TrialHTML()
    page.feed(body)
    page.close()
    page.flush()
    return page


def snapshot():
    return {"version": 1, "schools": {CODE: {"home": HOME, "pages": [URL], "seen": [],
            "checked_at": NOW.isoformat(), "sessions": []}}}


class DateJudgeTests(unittest.TestCase):
    def test_queue_skips_seen_and_already_queued_dates(self):
        page = parsed("<title>学校説明会</title><p>2026年12月12日 学校説明会</p><p>2026年12月20日 学校説明会</p>")
        snap = {"home": HOME, "pages": [URL], "seen": ["12-12"], "checked_at": NOW.isoformat(), "sessions": []}
        questions, stats = add_page_questions(SCHOOL, snap, page, URL, NOW,
                                              [{"url": URL, "date": "2026-12-20", "found_at": NOW.isoformat()}])
        self.assertEqual(len(questions), 1)
        self.assertEqual(stats["seen"], 1)
        self.assertEqual(stats["already_queued"], 1)

    def test_queue_drops_calendar_like_pages_over_limit(self):
        lines = "".join(f"<p>2026年12月{day}日 学校説明会</p>" for day in range(12, 25))
        page = parsed(f"<title>学校説明会</title>{lines}")
        snap = {"home": HOME, "pages": [URL], "seen": [], "checked_at": NOW.isoformat(), "sessions": []}
        questions, stats = add_page_questions(SCHOOL, snap, page, URL, NOW, [])
        self.assertEqual(questions, [])
        self.assertEqual(stats["too_many_dates"], 13)

    def test_queue_prunes_unwatched_expired_future_and_over_limit_items(self):
        snap = {"home": HOME, "pages": [URL], "seen": [], "checked_at": NOW.isoformat(), "sessions": []}
        old = [{"url": URL, "date": (NOW.date() + timedelta(days=day)).isoformat(),
                "found_at": NOW.isoformat()} for day in range(61)]
        old.extend([
            {"url": URL, "date": "2028-01-01", "found_at": NOW.isoformat()},
            {"url": HOME + "gone", "date": "2026-12-20", "found_at": NOW.isoformat()},
        ])
        kept = prune_questions(snap, old, NOW)
        self.assertEqual(len(kept), 60)
        self.assertEqual(kept[0]["date"], "2026-12-10")
        self.assertNotIn("2028-01-01", {item["date"] for item in kept})

    def test_short_school_names_follow_trial_rules(self):
        registry = [{"code": CODE, "name": "岡山県立大阪工業高等専門学校", "prefecture": "岡山県"}]
        index = build_index(registry)
        self.assertIn("大阪工業", index)
        self.assertEqual(short_forms(registry[0]["name"], "岡山県"), ("大阪工業",))
        self.assertEqual(read_index(Path("collector/date_judge/school-short-names.json"))[:1][0][0], "(専)中央自動車")

    def test_question_parser_uses_only_the_reviewed_response_cache(self):
        requests = ReviewedRequests(HOME, [URL])
        requests.responses[URL] = ("<title>学校説明会</title><p>2026年12月20日 学校説明会</p>".encode(), "utf-8", URL)
        page = cached_reviewed_page(requests, {"kind": "calendar", "url": URL}, TrialHTML)
        self.assertEqual(page.title, "学校説明会")
        self.assertEqual(requests.count, 0)

    def test_questions_are_ordered_by_found_at_then_school_code(self):
        items = [
            {"code": "D2", "found_at": "2026-12-11T00:00:00+09:00", "url": URL, "date": "2026-12-20"},
            {"code": "D1", "found_at": "2026-12-11T00:00:00+09:00", "url": URL, "date": "2026-12-20"},
            {"code": "D0", "found_at": "2026-12-10T00:00:00+09:00", "url": URL, "date": "2026-12-20"},
        ]
        ordered = sorted(items, key=_question_order)
        self.assertEqual([item["code"] for item in ordered], ["D0", "D1", "D2"])

    def test_verification_requires_event_name_and_rejects_application_date(self):
        page = parsed("<title>学校案内</title><p>2026年12月20日 学校説明会 10:00</p>")
        evidence = collect(page, date(2026, 12, 1), date(2027, 12, 1))["2026-12-20"]
        excerpt = excerpt_for(page.title, evidence)
        self.assertEqual(verify("学校説明会", "10:00", excerpt, "2026-12-20", SCHOOL)[0], True)
        self.assertEqual(verify("申込期間", None, excerpt, "2026-12-20", SCHOOL)[0], False)

    def test_verification_rejects_graduate_and_junior_high_pages_by_title(self):
        cases = [
            ("社会起業研究科 入試説明会 | 相模女子大学", "graduate_school", False),
            ("中学説明会日程 – 麴町学園女子中学校高等学校", "junior_only", False),
            ("学校説明会 – 麴町学園女子中学校高等学校", None, True),
            ("高校説明会・中学説明会 | 某学園", None, True),
        ]
        for title, reason, accepted in cases:
            page = parsed(f"<title>{title}</title><p>2026年12月20日 学校説明会 10:00</p>")
            evidence = collect(page, date(2026, 12, 1), date(2027, 12, 1))["2026-12-20"]
            result = verify("学校説明会", "10:00", excerpt_for(page.title, evidence), "2026-12-20", SCHOOL)
            self.assertEqual(result[0], accepted, title)
            if reason:
                self.assertEqual(result[2], [reason], title)

    def test_observation_mode_keeps_public_reviewed_events_unchanged(self):
        data = snapshot()["schools"][CODE]
        data["sessions"] = [{"date": "2026-12-20", "start": "10:00", "name": "学校説明会",
                             "status": "scheduled", "url": URL,
                             "evidence": "2026年12月20日 学校説明会"}]
        model = [{"code": CODE, "url": URL, "date": "2026-12-20", "decision": "accepted",
                  "name": "学校説明会", "start": "10:00"}]
        before = publish_reviewed(CODE, data, {}, [], NOW)
        after = publish_reviewed(CODE, data, {}, [], NOW, model_decisions=model)
        self.assertEqual(before, after)

    def test_fake_llama_end_to_end_saves_once_and_observation_is_off(self):
        class FakeLlamaServer:
            calls = 0

            def request(self, _prompt, telemetry):
                self.calls += 1
                telemetry["seconds"] = 0.01
                return "学校説明会", "10:00"

        client = FakeLlamaServer()
        with TemporaryDirectory() as temp:
            root = Path(temp)
            catalog = root / "catalog"
            (catalog / "state").mkdir(parents=True)
            write_json(catalog / "registry.json", {"schools": [SCHOOL]})
            write_json(catalog / "state" / "00.json", {CODE: {"reviewed_collection": {
                "questions": [{"url": URL, "date": "2026-12-20", "found_at": NOW.isoformat()}]}}})
            reviewed = root / "reviewed.json"
            write_json(reviewed, snapshot())
            output = root / "decisions.json"
            page = parsed("<title>学校説明会</title><p>2026年12月20日 学校説明会 10:00</p>")
            with patch("scripts.judge_school_dates.read_html", return_value=(page, URL)):
                summary = judge(catalog, reviewed, output, now=NOW, llama=client)
                self.assertEqual(summary["accepted"], 1)
                summary = judge(catalog, reviewed, output, now=NOW, llama=client)
            self.assertEqual(summary["already_judged"], 1)
            self.assertEqual(client.calls, 1)
            saved = json.loads(output.read_text())
            self.assertEqual(saved[0]["decision"], "accepted")
            self.assertNotIn("学校説明会", output.read_text().split('"name"')[0])
            self.assertEqual(model_additions(SCHOOL, saved, NOW.isoformat(), enabled=False), [])

    def test_inference_error_is_counted_but_not_saved(self):
        class FailingLlama:
            def request(self, _prompt, telemetry):
                telemetry["seconds"] = 0.02
                raise InferenceError("connection_failed")

        with TemporaryDirectory() as temp:
            root = Path(temp)
            catalog = root / "catalog"
            (catalog / "state").mkdir(parents=True)
            write_json(catalog / "registry.json", {"schools": [SCHOOL]})
            write_json(catalog / "state" / "00.json", {CODE: {"reviewed_collection": {
                "questions": [{"url": URL, "date": "2026-12-20", "found_at": "2026-12-10T00:00:00+09:00"}]}}})
            reviewed = root / "reviewed.json"
            write_json(reviewed, snapshot())
            output = root / "decisions.json"
            page = parsed("<title>学校説明会</title><p>2026年12月20日 学校説明会</p>")
            with patch("scripts.judge_school_dates.read_html", return_value=(page, URL)):
                summary = judge(catalog, reviewed, output, now=NOW, llama=FailingLlama())
            self.assertEqual(summary["inference_error"], 1)
            self.assertEqual(json.loads(output.read_text()), [])


if __name__ == "__main__":
    unittest.main()
