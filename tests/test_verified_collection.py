from argparse import Namespace
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.request import Request

from collector import __main__ as collector
from collector.registry import read_json, write_json
from collector.sources import PublicHTML, collect_page
from collector.transport import PublicPolicies, PublicRequestSpacing, SourceError
from collector.verified import MAX_REQUESTS, SchoolRequests, official_url, publication_gate, with_inline_sections


NOW = datetime(2026, 12, 10, 10, tzinfo=collector.JAPAN)
HOME = "https://www.example.ac.jp/school/target/"
URL = HOME + "events"
SOURCE = {"kind": "calendar", "url": URL, "weekday_year": True}


def rows(html):
    parser = PublicHTML()
    parser.feed(html)
    parser.close()
    parser.flush()
    return collect_page(parser, SOURCE, URL, NOW.date())


class VerifiedCollectionTests(unittest.TestCase):
    def test_discovery_and_every_request_use_the_school_scope(self):
        self.assertEqual(official_url(HOME, URL), URL)
        for other in (
            HOME.replace("https:", "http:"),
            HOME.replace(".jp/", ".jp:80/"),
            HOME.replace(".jp/", ".jp:8443/"),
            HOME.replace("www.", "user@www."),
            HOME.replace("www.", "@www."),
            HOME.replace("/target/", "/other/"),
            "https://unrelated.ac.jp/",
        ):
            with self.subTest(other=other):
                self.assertIsNone(official_url(HOME, other))
        requests = SchoolRequests(HOME)
        with patch("collector.verified.is_public_host", return_value=True):
            for _ in range(MAX_REQUESTS):
                requests.before_request(URL)
            with self.assertRaisesRegex(SourceError, "request_limit_exceeded"):
                requests.before_request(URL)
            with self.assertRaisesRegex(SourceError, "school_branch_mismatch"):
                requests.before_request(HOME.replace("/target/", "/other/"))

    def test_spacing_applies_to_www_alias_and_subsequent_requests(self):
        clock = [10.0]

        def sleep(seconds):
            clock[0] += seconds

        policies = PublicPolicies()
        with patch.object(policies, "policy", return_value={"delay": 0}), patch(
            "collector.transport.time.monotonic", side_effect=lambda: clock[0],
        ), patch("collector.transport.time.sleep", side_effect=sleep):
            limiter = PublicRequestSpacing(policies, set())
            limiter.https_request(Request(URL))
            limiter.https_request(Request(URL.replace("www.", "")))
            self.assertEqual(clock[0], 11)
            limiter.https_request(Request("https://different.ac.jp/"))
            self.assertEqual(clock[0], 11)

    def test_gate_requires_local_name_and_supported_year_and_excludes_periods(self):
        fixtures = [
            ("<h2>学校説明会</h2><p>2027年1月9日(土) 10:00</p>", []),
            ("<h2>学校説明会</h2><h3>2027年</h3><p>1月9日(土) 10:00</p>", []),
            ("<h2>学校説明会</h2><p>1月9日(土) 10:00</p>", ["year_uncertain"]),
            ("<h2>学校説明会</h2><h3>通常授業</h3><p>2027年1月9日(土) 10:00</p>", ["event_name_missing"]),
            ("<h2>体験入学・文化祭</h2><p>2027年1月9日(土) 10:00</p>", ["event_name_missing"]),
            ("<h2>学校説明会</h2><p>期間: 2027年1月9日(土) 10:00</p>", ["date_range"]),
            ("<h2>学校説明会</h2><p>2027年1月9日(日) 10:00</p>", ["wrong_year"]),
        ]
        for html, expected in fixtures:
            with self.subTest(html=html):
                _, reasons = publication_gate(rows(html)[0], "high_school")
                self.assertEqual(reasons, expected)

    def test_plain_section_takes_precedence_over_page_heading(self):
        parser = PublicHTML()
        parser.feed("<h1>学校説明会</h1><p>【令和8年度学校説明会】</p>"
                    "<p>1月9日(土) 10:00</p><p>【個別相談会(中学3年生対象)】 事前予約が必要です。</p>"
                    "<p>2027年1月10日(日) 10:00</p>")
        parser.close()
        parser.flush()
        candidates = with_inline_sections(collect_page(parser, SOURCE, URL, NOW.date()),
                                          parser.blocks, parser.block_headings)
        self.assertEqual([publication_gate(row, "high_school") for row in candidates],
                         [("学校説明会", []), ("", ["unrelated_date"])])

    def test_execute_prioritizes_existing_and_active_sources_and_publishes_guarded_state(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            codes = sorted(f"D130000000{i:03d}" for i in range(100) if collector.shard_for(f"D130000000{i:03d}") == 0)
            existing, hot, cold, already_quiet = codes[:4]
            schools = [{"code": code, "kind": "high_school", "name": code}
                       for code in (cold, hot, existing, already_quiet)]
            write_json(root / "registry.json", {"schools": schools, "source_as_of": "", "source_urls": []})
            write_json(root / "school-research.json", {
                code: {"result": "verified", "url": URL + f"?p={index}",
                       "homepage": {"url": HOME, "directory_url": HOME}}
                for index, code in enumerate((existing, hot, cold, already_quiet))
            })
            write_json(root / "school-source-sweep.json", {"schools": {hot: {"upcoming_candidates": 2}}})
            quiet_state = {"checked_at": NOW.isoformat(), "attempted_at": NOW.isoformat(), "events": []}
            saved_legacy = {"id": "legacy", "school_code": existing, "date": "2027-01-09", "time": None,
                            "title": "学校説明会", "official_url": URL, "status": "scheduled", "application_windows": []}
            legacy_state = {**quiet_state, "events": [saved_legacy]}
            path = root / "state/00.json"
            write_json(path, {already_quiet: {"verified_collection": quiet_state}, existing: legacy_state})
            args = Namespace(data_dir=root, roster_file=[], refresh_roster=False, sources=root / "sources.json",
                             manabi_homepages=root / "manabi.json", homepages=root / "homepages.json",
                             shard=0, school=[], retry_failed=False, roster_only=False, budget_seconds=60)
            valid = rows("<h2>学校説明会</h2><p>2027年1月9日(土) 10:00</p>")
            uncertain = rows("<h2>学校説明会</h2><p>1月10日(日) 10:00</p>")
            later = rows("<h2>学校説明会</h2><p>2027年2月20日(土) 10:00</p>")
            order = []

            def legacy(*_args, **_kwargs):
                order.append("legacy")
                return deepcopy(legacy_state), "unchanged"

            def collect(source, *_):
                order.append(source["url"].rsplit("=", 1)[-1])
                return None, URL, valid + uncertain if source["url"].endswith("=1") else []

            def published():
                return read_json(root / "events.json", {})["events"]

            with patch.object(collector, "japanese_now", return_value=NOW), patch.object(
                collector, "load_sources", return_value={existing: [SOURCE]},
            ), patch.object(collector, "collect_school", side_effect=legacy), patch.object(
                collector, "fetch_candidates", side_effect=collect,
            ), patch("builtins.print"):
                self.assertTrue(collector.execute(args, NOW))
                self.assertEqual(order, ["legacy", "1", "2"])
                self.assertEqual({event["school_code"] for event in published()}, {existing, hot})
                state = read_json(path, {})
                self.assertEqual(state[existing], legacy_state)
                self.assertEqual(state[hot]["verified_collection"]["gate"],
                                 {"candidates": 2, "withheld": 1, "reasons": {"year_uncertain": 1}})
                self.assertEqual(state[already_quiet]["verified_collection"], quiet_state)
                original = next(event for event in published() if event["school_code"] == hot)
                args.school = [hot]
                for result, stale in (
                    (SourceError("network_error"), True), ((None, URL, []), True),
                    ((None, URL, valid), False), ((None, URL, later), True), ((None, URL, later), None),
                ):
                    with patch.object(collector, "fetch_candidates", side_effect=[result]):
                        self.assertTrue(collector.execute(args, NOW + timedelta(days=1)))
                    current = {event["id"]: event for event in published() if event["school_code"] == hot}
                    if stale is None:
                        self.assertNotIn(original["id"], current)
                    else:
                        self.assertEqual(current[original["id"]]["stale"], stale)


if __name__ == "__main__":
    unittest.main()
