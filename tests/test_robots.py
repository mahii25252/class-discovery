from collections import Counter
from datetime import date, datetime
from email.message import Message
from io import BytesIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import HTTPSHandler
from urllib.response import addinfourl

from collector import __main__ as catalog
from collector.discovery import read_page
from collector.registry import read_json, write_json
from collector.source_sweep import homepage_redirect_hosts
from collector.transport import PublicPolicies, RobotsDenied, SourceError, USER_AGENT, read_public

HOME = "https://school.example"
OTHER = "https://other.example"
HOSTS = {"school.example", "other.example"}
ROBOTS = HOME + "/robots.txt"
NOW = datetime(2026, 12, 10, tzinfo=catalog.JAPAN)


class RobotsTests(unittest.TestCase):
    def setUp(self):
        self.policies = PublicPolicies()
        self.routes = {}
        self.clock = 1000.0
        self.requests = []
        patches = (
            patch("collector.transport.PUBLIC_POLICIES", self.policies),
            patch.object(catalog, "PUBLIC_POLICIES", self.policies),
            patch.object(HTTPSHandler, "https_open", side_effect=self.open),
            patch("collector.transport.time.monotonic", side_effect=lambda: self.clock),
            patch("collector.transport.time.time", side_effect=lambda: self.clock),
            patch("collector.transport.time.sleep", side_effect=self.sleep),
        )
        for mock in patches:
            mock.start()
            self.addCleanup(mock.stop)

    def sleep(self, seconds):
        self.clock += seconds

    def open(self, request):
        url = request.full_url
        self.requests.append((url, self.clock))
        self.assertEqual(request.get_header("User-agent"), USER_AGENT)
        route = self.routes[url]
        if isinstance(route, Exception):
            raise route
        status, body = route
        headers = Message()
        if status == 302:
            headers["Location"] = body
        response = addinfourl(BytesIO(body.encode()), headers, url, status)
        response.msg = ""
        return response

    def fetch(self, path):
        return read_public(HOME + path, HOSTS)

    def test_named_groups_wildcards_query_and_percent_encoding(self):
        self.routes.update({
            ROBOTS: (200, """User-agent: *
Disallow: /
User-agent: SchoolEventCatalog
Disallow: /private*
Allow: /private/info$
Disallow: /日程
Disallow: /event?draft=*
User-agent: schooleventcatalog
Disallow: /private/info$
"""),
            HOME + "/public": (200, "ok"),
            HOME + "/private/info": (200, "ok"),
        })
        for path in ("/private/post", "/private/info?draft=1", "/event?draft=2", "/%e6%97%a5%e7%a8%8b"):
            with self.subTest(path=path), self.assertRaises(RobotsDenied):
                self.fetch(path)
        self.assertEqual(self.fetch("/private/info")[0], b"ok")
        self.assertEqual(self.fetch("/public")[0], b"ok")
        self.assertEqual([url for url, _ in self.requests], [ROBOTS, HOME + "/private/info", HOME + "/public"])

    def test_404_allows_and_successful_rules_are_reused_for_a_day(self):
        self.routes.update({ROBOTS: (404, ""), HOME + "/event": (200, "open")})
        self.fetch("/event")
        snapshot = self.policies.snapshot()
        self.policies.restore(snapshot)
        self.fetch("/event")
        self.assertEqual(Counter(url for url, _ in self.requests)[ROBOTS], 1)
        self.clock += 86400
        self.routes[ROBOTS] = (200, "User-agent: *\nDisallow: /event")
        with self.assertRaises(RobotsDenied):
            self.fetch("/event")
        self.assertEqual(Counter(url for url, _ in self.requests)[ROBOTS], 2)

    def test_denial_and_temporary_failure_do_not_fetch_school_pages(self):
        for failure in ((401, ""), (403, ""), (503, ""), URLError("offline")):
            with self.subTest(failure=failure):
                self.policies.restore({})
                self.policies.failures.clear()
                self.requests.clear()
                self.routes[ROBOTS] = failure
                reason = "robots_disallowed" if isinstance(failure, tuple) and failure[0] < 500 else "robots_unavailable"
                for _ in range(2):
                    with self.assertRaisesRegex(SourceError, reason):
                        read_page(HOME + "/event", HOSTS)
                self.assertEqual([url for url, _ in self.requests], [ROBOTS])
                self.assertEqual(self.policies.excludes(HOME + "/event"), reason == "robots_disallowed")

    def test_redirect_rechecks_destination_and_keeps_denied_source_out_of_feeds(self):
        self.routes.update({
            ROBOTS: (404, ""),
            HOME + "/old": (302, OTHER + "/event"),
            OTHER + "/robots.txt": (200, "User-agent: *\nDisallow: /event"),
        })
        with self.assertRaises(RobotsDenied):
            self.fetch("/old")
        self.assertEqual([url for url, _ in self.requests], [ROBOTS, HOME + "/old", OTHER + "/robots.txt"])
        self.assertTrue(self.policies.excludes(HOME + "/old"))
        reloaded = PublicPolicies()
        reloaded.restore(self.policies.snapshot())
        self.assertTrue(reloaded.excludes(HOME + "/old"))
        self.assertNotIn(HOME + "/old", repr(self.policies.snapshot()))

    def test_homepage_redirect_checks_robots_at_each_new_host(self):
        middle = "https://middle.example"
        self.routes.update({
            ROBOTS: (404, ""),
            HOME + "/": (302, middle + "/"),
            middle + "/robots.txt": (200, "User-agent: *\nCrawl-delay: 3"),
            middle + "/": (302, OTHER + "/"),
            OTHER + "/robots.txt": (200, "User-agent: *\nDisallow: /"),
        })
        with patch("collector.source_sweep.public_host", return_value=True):
            with self.assertRaises(RobotsDenied):
                read_public(HOME + "/", {"school.example"}, redirect_hosts=homepage_redirect_hosts)
        self.assertEqual(self.requests, [
            (ROBOTS, 1000), (HOME + "/", 1001), (middle + "/robots.txt", 1001),
            (middle + "/", 1004), (OTHER + "/robots.txt", 1004),
        ])

    def test_crawl_delay_and_one_page_cap_across_workflow_shards(self):
        self.routes.update({
            ROBOTS: (200, "User-agent: *\nCrawl-delay: 2.5"),
            HOME + "/one": (200, "first"), HOME + "/two": (200, "second"),
            OTHER + "/robots.txt": (200, "User-agent: *\nCrawl-delay: 120"),
            OTHER + "/one": (200, "first"),
        })
        self.policies.restore({}, "workflow:1")
        self.fetch("/one")
        self.fetch("/two")
        self.assertEqual([time for _, time in self.requests], [1000, 1002.5, 1005])
        read_public(OTHER + "/one", HOSTS)
        with self.assertRaisesRegex(SourceError, "robots_crawl_delay_limit"):
            read_public(OTHER + "/two", HOSTS)
        new_process = PublicPolicies()
        new_process.restore(self.policies.snapshot(), "workflow:1")
        with patch("collector.transport.PUBLIC_POLICIES", new_process):
            with self.assertRaisesRegex(SourceError, "robots_crawl_delay_limit"):
                read_public(OTHER + "/two", HOSTS)
        self.assertNotIn(OTHER + "/two", [url for url, _ in self.requests])

    def test_temporary_failure_keeps_previously_confirmed_session(self):
        self.routes[ROBOTS] = (503, "")
        saved_event = {
            "id": "saved", "school_code": "test", "date": "2026-12-19", "title": "学校説明会",
            "time": None, "official_url": HOME + "/event", "status": "scheduled", "application_windows": [],
        }
        saved = {"checked_at": NOW.isoformat(), "events": [saved_event], "extraction_method": "sarashina"}
        school = {"code": "test", "kind": "high_school"}
        refreshed, result = catalog.collect_school(
            school, [{"kind": "calendar", "url": saved_event["official_url"]}], saved, date(2026, 12, 10), NOW,
        )
        self.assertEqual(result, "failed")
        self.assertEqual(refreshed["error"], "robots_unavailable")
        self.assertEqual(refreshed["events"], [saved_event])
        self.assertEqual(list(catalog.public_events(refreshed["events"])), [saved_event])

    def test_collector_only_reads_official_pages(self):
        code = "D123456789012"
        url = HOME + "/event"
        self.routes.update({
            ROBOTS: (404, ""),
            url: (200, "<h2>学校説明会</h2><p>開催日 2026年12月19日(土) 10:00</p>"),
        })
        with TemporaryDirectory() as temp:
            root = Path(temp)
            write_json(root / "registry.json", {
                "schools": [{"code": code, "name": "テスト校", "kind": "high_school"}],
                "source_as_of": None, "source_urls": [],
            })
            sources = root / "sources.json"
            write_json(sources, {code: [{"kind": "calendar", "url": url}]})
            arguments = ["collector", "--data-dir", temp, "--sources", str(sources), "--school", code]
            with patch.object(sys, "argv", arguments), patch.object(
                catalog, "japanese_now", return_value=NOW,
            ), patch("builtins.print"):
                catalog.main()
            event, = read_json(root / "events.json", {})["events"]
            self.assertEqual(event["official_url"], url)
            self.assertEqual([target for target, _ in self.requests], [ROBOTS, url])
            self.assertIn("school.example", read_json(root / "state" / "robots.json", {})["hosts"])

    def test_publish_hides_disallowed_events_and_preserves_historical_assessments(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            url = HOME + "/event"
            denied = HOME + "/denied"
            self.routes[ROBOTS] = (200, "User-agent: *\nDisallow: /denied")
            with self.assertRaises(RobotsDenied):
                self.fetch("/denied")
            event = {"id": "current", "date": "2026-12-19", "school_code": "test", "status": "scheduled",
                     "time": None, "official_url": url, "title": "学校説明会", "application_windows": []}
            history = {"review_assessments": {"ref": {"verdict": "supported"}},
                       "activity_rechecks": {"current": {"activity": "present"}},
                       "activity_recheck_cursor": {"name": "previous"}}
            write_json(root / "events.json", {**history, "past_events": [
                {**event, "id": "past", "date": "2026-12-09", "official_url": denied},
            ]})
            catalog.publish(root, {"schools": [{"code": "test"}], "source_as_of": None, "source_urls": []},
                            {"test": [{"url": url}]}, {"test": {"checked_at": NOW.isoformat(), "events": [
                                event, {**event, "id": "denied", "official_url": denied},
                            ]}}, NOW, {})
            feed = read_json(root / "events.json", {})
            self.assertEqual([item["id"] for item in feed["events"]], ["current"])
            self.assertEqual(feed["past_events"], [])
            self.assertEqual({key: feed[key] for key in history}, history)
