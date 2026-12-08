from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from collector.discovery import discover_school
from collector.registry import read_json, write_json
from collector.source_sweep import SHARDS, combine, merge, sitemap_event_urls


class SourceSweepTests(TestCase):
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
