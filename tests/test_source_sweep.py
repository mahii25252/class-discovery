from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.request import Request

from collector.discovery import discover_school
from collector.homepage_registry import effective_homepages, published_url
from collector.registry import read_json, write_json
from collector.source_sweep import (
    SHARDS, combine, discover_target, homepage_redirect_hosts, merge, prepare, short_college_profiles, sitemap_event_urls,
)
from collector.transport import RestrictedRedirect, SourceError


class SourceSweepTests(TestCase):
    def test_verified_move_is_used_for_discovery_and_saved_until_registration_changes(self):
        code = "D100000000001"
        old = "https://old.example/"
        new = "https://new.example/school/"
        event = new + "opencampus/"
        name = "架空高等学校"
        target = {"code": code, "name": name, "registered_url": old, "home": {"url": old}, "seeds": []}
        with (
            patch("collector.source_sweep.public_host", return_value=True),
            patch("collector.source_sweep.read_page", side_effect=[
                (f'<title>ホーム - {name}</title><a href="{event}">オープンキャンパス</a>', new),
                ("<h1>オープンキャンパス</h1><p>開催日 2026年12月19日 10:00</p>", event),
            ]) as read,
        ):
            row = discover_target(target, date(2026, 12, 8))
        self.assertEqual((row["url"], row["upcoming_candidates"]), (event, 1))
        self.assertIs(read.call_args_list[0].kwargs["redirect_hosts"], homepage_redirect_hosts)
        self.assertEqual(read.call_args_list[1].kwargs, {})
        self.assertEqual(row["homepage"]["moved_from"], old)
        self.assertEqual(row["homepage"]["url"], new)
        with TemporaryDirectory() as temp:
            root = Path(temp)
            report, plan = root / "report.json", root / "plan.json"
            write_json(root / "registry.json", {"schools": [{"code": code, "name": name}]})
            write_json(root / "school-research.json", {code: {"homepage": {"url": old}}})
            write_json(report, {"schools": {code: row}})
            registered = {code: {"url": old}}
            with (
                patch("collector.source_sweep.load_sources", return_value={}),
                patch("collector.source_sweep.registered_homepages", return_value=registered),
            ):
                merge(report, root)
                prepare(root, plan)
            research = read_json(root / "school-research.json", {})
            self.assertEqual(research[code]["homepage"], row["homepage"])
            self.assertEqual(read_json(plan, {})["targets"][0]["home"], row["homepage"])
            changed = {code: {"url": "https://chosen.example/"}}
            self.assertEqual(effective_homepages(changed, research), changed)

    def test_school_mentions_do_not_authorize_a_move(self):
        old = "https://old.example/"
        new = "https://new.example/"
        name = "架空大学附属高等学校"
        target = {"name": name, "registered_url": old, "home": {"url": old}, "seeds": []}
        for title in (f"学校法人架空学園 | {name}", "架空大学", f"{name}北校", "Domain for sale"):
            with (
                self.subTest(title=title),
                patch("collector.source_sweep.public_host", return_value=True),
                patch("collector.source_sweep.read_page", return_value=(f"<title>{title}</title><h1>{name}</h1>", new)),
                patch("collector.source_sweep.event_sitemap", return_value=()),
            ):
                row = discover_target(target, date(2026, 12, 8))
                self.assertEqual(row["result"], "fetch_failed")
                self.assertNotIn("homepage", row)

    def test_redirect_hops_are_screened_before_they_enter_the_allowed_hosts(self):
        old = "https://old.example/"
        middle = "https://middle.example/"
        handler = RestrictedRedirect({"old.example"}, homepage_redirect_hosts)
        with patch("collector.source_sweep.public_host", side_effect=lambda host: "private" not in host):
            request = handler.redirect_request(Request(old), None, 302, "", {}, middle)
            self.assertEqual(request.full_url, middle)
            for url in ("https://private.example/", "http://middle.example/", "https://tandai.jp/",
                        "https://middle.example:80/", "https://middle.example/?session=secret"):
                with self.subTest(url=url), self.assertRaises(SourceError):
                    handler.redirect_request(request, None, 302, "", {}, url)
        self.assertNotIn("private.example", handler.hosts)
        with self.assertRaisesRegex(SourceError, "unexpected_redirect"):
            RestrictedRedirect({"old.example"}).redirect_request(Request(old), None, 302, "", {}, middle)

    def test_a_past_event_seed_does_not_hide_an_upcoming_sitemap_page(self):
        home = "https://school.example/"
        old = home + "old/opencampus/"
        current = home + "admissions/opencampus/"
        sitemap_index = f"<sitemapindex><sitemap><loc>{home}page-sitemap.xml</loc></sitemap></sitemapindex>"
        sitemap_page = f"<urlset><url><loc>{current}</loc></url><url><loc>https://unrelated.example/opencampus/</loc></url></urlset>"
        today = date(2026, 12, 8)
        with patch("collector.source_sweep.fetch_public_page", side_effect=[
            (sitemap_index, home + "sitemap.xml"), (sitemap_page, home + "page-sitemap.xml"),
        ]):
            sitemap = sitemap_event_urls(home)
        self.assertEqual(sitemap, (current,))
        pages = {
            home: "<h1>架空学校</h1>",
            old: "<h1>オープンキャンパス</h1><p>開催日 2026年11月10日 12:00</p>",
            current: "<h1>オープンキャンパス</h1><p>開催日 2026年12月19日 10:00</p>",
        }

        def fetch(url, _):
            return pages[url], url

        results = discover_school({"url": home}, today, 4, seeds=[old], fetch_page=fetch,
                                  sitemap=lambda _: sitemap, include_dates=True)
        self.assertEqual((results["url"], results["pages_checked"], results["upcoming_candidates"]), (current, 3, 1))

    def test_association_profile_supplies_only_the_named_school_homepage(self):
        school = {"code": "F200000000001", "name": "架空調理短期大学", "address": "大阪府架空市"}
        profile = "https://tandai.jp/university/fictional"
        home = "https://short-college.example/"
        html = (
            '<h1>架空調理短期大学</h1><table>'
            f'<tr><th>学校ホームページ</th><td><a href="{home}">詳細</a></td></tr>'
            '<tr><th>別の情報</th><td><a href="https://unrelated.example/">別の案内</a></td></tr>'
            '</table>'
        )
        with patch("collector.source_sweep.read_page", return_value=(html, profile)):
            self.assertEqual(short_college_profiles([school], {school["code"]: profile}), {
                school["code"]: {"url": home, "directory_url": profile},
            })
        google_site = "https://sites.google.com/view/school-example"
        self.assertEqual(published_url(google_site, google_site), google_site)
        self.assertIsNone(published_url(profile, profile))

    def test_report_covers_the_roster_and_preserves_registered_sources(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            plan = root / "plan.json"
            report = root / "report.json"
            code = "D100000000001"
            source = "https://school.example/opencampus/"
            result = {"url": source, "result": "verified", "pages_checked": 3, "upcoming_candidates": 0}
            write_json(plan, {"checked_at": "2026-12-08T12:00:00+09:00", "targets": [{"code": code, "shard": 0}]})
            for shard in range(SHARDS):
                write_json(root / f"school-sources-{shard}.json", {
                    "shard": shard, "results": {code: result} if shard == 0 else {},
                })
            combine(plan, root, report)
            self.assertEqual(read_json(report, {})["totals"]["verified_no_upcoming_candidates"], 1)
            saved = {code: {"source": {"kind": "calendar", "url": "https://school.example/calendar/"}}}
            write_json(root / "school-research.json", saved)
            write_json(root / "registry.json", {"schools": [{"code": code}]})
            with patch("collector.source_sweep.load_sources", return_value={}):
                merge(report, root)
            self.assertEqual(read_json(root / "school-research.json", {}), saved)
