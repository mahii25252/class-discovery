from collections import defaultdict
from datetime import date
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Lock
import unittest
from unittest.mock import patch

from collector.registry import read_json, write_json
from collector.robots import url_key
from collector.transport import RobotsDenied
from scripts.import_reviewed_sessions import allowed_previous, import_school, main as import_reviewed
from scripts.review.fetch_pages import load_targets, save_school
from scripts.review.run_review import run_batch

DAY = date(2026, 12, 10)
CODE = "D123456789012"
OTHER = "D123456789013"
HOME = "https://school.example/"
URL = HOME + "events/"
DETAIL = URL + "detail"
BLOCKED = URL + "private"
SCHOOL = {"code": CODE, "name": "見本高等学校", "kind": "high_school", "official_homepage": HOME,
          "sources": [{"kind": "calendar", "url": URL}]}
LISTING = """<h1>学校説明会</h1>
    <table><tr><th>開催日</th><th>開催時刻</th></tr><tr><td>2026年12月12日(土)</td><td>10:00</td></tr></table>
    <p><a href="detail">12月12日(土) 学校説明会の詳細</a></p>
    <p><a href="private">12月19日(土) 学校説明会の詳細</a></p>
    <p><a href="/login">説明会への申込</a></p>"""
SESSION = {"name": "学校説明会", "type": "school_info", "date": "2026-12-12", "start": "10:00",
           "certainty": "sure", "status": "scheduled", "url": URL, "evidence": "2026年12月12日(土)"}


class ReviewToolsTests(unittest.TestCase):
    def test_selection_from_published_and_discovered_feeds(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            write_json(root / "schools.json", {"schools": [SCHOOL, {**SCHOOL, "code": OTHER}]})
            write_json(root / "events.json", {"events": [{"school_code": CODE}]})
            write_json(root / "school-source-sweep.json", {"schools": {OTHER: {"result": "review", "url": URL}}})
            for selection, expected in (("published", [CODE]), ("discovered", [OTHER])):
                targets, _ = load_targets(root, root / "sources.json", [selection], [])
                self.assertEqual([school["code"] for school in targets], expected)

    def test_capture_import_and_skip_unchanged_pages(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            bodies = {URL: LISTING, DETAIL: "<h1>学校説明会</h1><p>2026年12月12日(土) 10:00</p>"}
            requested = []

            def fetch(url, hosts, *, before_request):
                before_request(url)
                requested.append(url)
                if url == BLOCKED:
                    raise RobotsDenied(url)
                return bodies[url].encode(), "utf-8", url

            def save(where, previous=None, reviewed=()):
                pages = where / "pages"
                pages.mkdir(parents=True)
                with patch("scripts.review.fetch_pages.read_public", side_effect=fetch), patch(
                    "scripts.review.fetch_pages.is_public_host", return_value=True,
                ):
                    return save_school(pages, SCHOOL, {}, DAY, previous, reviewed, set(), defaultdict(Lock))[1]

            first = root / "first"
            self.assertEqual(save(first), "ready")
            school = first / "pages" / CODE
            self.assertCountEqual(requested, [URL, DETAIL, BLOCKED])
            self.assertIn("2026年12月12日(土)", (school / "pages.txt").read_text())
            manifest = read_json(school / "pages.json", {})["pages"]
            self.assertEqual([page["denied_url"] for page in manifest if "denied_url" in page], [BLOCKED])
            result = import_school({"code": CODE, "readable": True, "sessions": [SESSION]},
                                   school, DAY.isoformat(), [], excluded={url_key(BLOCKED)})
            self.assertEqual([session["start"] for session in result["sessions"]], ["10:00"])
            self.assertEqual(save(root / "repeat", first, {CODE}), "unchanged")
            self.assertEqual(save(root / "third", root / "repeat"), "unchanged")
            bodies[DETAIL] += "<p>受付の変更</p>"
            self.assertEqual(save(root / "updated", first, {CODE}), "ready")
            previous = {"version": 1, "schools": {CODE: result}}
            self.assertEqual(allowed_previous(previous, set())[CODE], result)
            self.assertEqual(allowed_previous(previous, {url_key(URL)})[CODE]["sessions"], [])

            unchanged = root / "repeat"
            prior_file, output = root / "previous.json", root / "checked.json"
            write_json(prior_file, previous)
            write_json(unchanged / "capture.json", {"baseline": DAY.isoformat()})
            write_json(unchanged / "robots-denied.json", [BLOCKED])
            with patch.object(sys, "argv", [
                "import_reviewed_sessions", "--review-dir", str(unchanged), "--baseline", DAY.isoformat(),
                "--previous", str(prior_file), "--output", str(output),
            ]), patch("builtins.print"):
                import_reviewed()
            self.assertEqual(read_json(output, {}), previous)

    def test_batch_reads_local_pages_and_writes_checked_result(self):
        with TemporaryDirectory() as temp:
            work = Path(temp)
            source = work / "pages" / CODE
            source.mkdir(parents=True)
            (work / "labels").mkdir()
            (work / "logs").mkdir()
            write_json(source / "school.json", SCHOOL)
            (source / "pages.txt").write_text("公式の学校説明会", encoding="utf-8")

            def codex(command, **options):
                self.assertIn("read-only", command)
                self.assertIn("sandbox_workspace_write.network_access=false", command)
                self.assertIn(DAY.isoformat(), options["input"])
                self.assertIn(CODE, options["input"])
                out = Path(command[command.index("--output-last-message") + 1])
                self.assertTrue((out.parent / "pages" / CODE / "pages.txt").is_file())
                write_json(out, {"batch": "r001", "schools": [{"code": CODE, "readable": True, "sessions": [SESSION]}]})
                return type("Result", (), {"returncode": 0})()

            with patch("scripts.review.run_review.subprocess.run", side_effect=codex):
                status = run_batch(work, "codex", "r001", [CODE], DAY.isoformat(), 1, "@BASELINE@ @SCHOOLS@")
            self.assertEqual(status, "ok")
            label = read_json(work / "labels" / "r001.json", {})
            self.assertEqual(label["schools"][0]["sessions"], [SESSION])
