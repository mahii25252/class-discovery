"""Exercise school shards and both scores against a fake llama-server."""

import argparse
from collections import Counter
from html import unescape
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from trial import run, score
from trial.candidates import TrialHTML, collect, excerpt_for
from trial.inference import PROMPT, SOURCE_END
from trial.settings import HERE, ROOT, read
from trial.verification import verify


class FakeLlama(BaseHTTPRequestHandler):
    messages = 0

    def log_message(self, *_args):
        pass

    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = request["messages"][0]["content"]
        schema = request["response_format"]["schema"]
        assert request["temperature"] == 0 and request["cache_prompt"]
        assert request["model"] in ("gemma-26b", "gemma-e4b")
        assert request["chat_template_kwargs"] == {"enable_thinking": False}
        assert schema["required"] == ["name", "start"] and schema["additionalProperties"] is False
        prefix, question = prompt.rsplit(SOURCE_END, 1)
        assert prefix.startswith(PROMPT) and prefix.count("<school-source>") == 1
        assert "学校名:" in prefix and "所在地:" in prefix and "向けが対象" in prefix
        material = prefix.split("<school-source>", 1)[1]
        assert "<script" not in material and "<style" not in material
        material = unescape(material)
        assert material.startswith("タイトル: ") and len(material) <= 1800
        day = re.match(r"\d+年\d+月(\d+)日（[月火水木金土日]曜日）", question)
        assert day and question.endswith("掲載すべき開催回ですか？")
        FakeLlama.messages += 1
        if int(day[1]) % 5 == 1:
            name = "本文にない架空の開催名"
        elif int(day[1]) % 5 == 2:
            name = next((word for word in ("学校説明会", "オープンキャンパス", "体験授業") if word in material), None)
        else:
            name = None
        result = {"name": name, "start": "23:59" if name else None}
        body = json.dumps({
            "choices": [{"message": {"content": json.dumps(result)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": len(prompt) // 2, "completion_tokens": 12},
            "timings": {"cache_n": len(PROMPT) // 2},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class MemoryLlama(FakeLlama):
    def setup(self):
        self.rfile, self.wfile = self.request

    def finish(self):
        pass


class MemoryHTTP:
    """Run the actual HTTP handler on bytes when the sandbox prevents binding a port."""

    def __init__(self):
        self.request = BytesIO()

    def sendall(self, data):
        self.request.write(data)

    def makefile(self, mode, *_args):
        assert mode == "rb"
        self.request.seek(0)
        response = BytesIO()
        MemoryLlama((self.request, response), ("127.0.0.1", 0), None)
        response.seek(0)
        return response

    def close(self):
        pass


def memory_connect(connection):
    assert connection.host == "127.0.0.1"
    connection.sock = MemoryHTTP()


def check(port, snapshots, directory):
    schools = HERE / "schools-dev.json"
    out = Path(directory) / "result.json"
    FakeLlama.messages = 0
    loads = []
    load_page = run.Pages.load

    def observe_load(cache, url):
        assert not FakeLlama.messages
        loads.append(url)
        return load_page(cache, url)

    with patch.object(sys, "argv", ["run.py", "--schools", str(schools), "--set", "dev", "--shard", "0/1",
                                    "--model", "gemma-26b", "--out", str(out), "--snapshot-dir", str(snapshots),
                                    "--port", str(port)]), patch.object(run.Pages, "load", observe_load):
        assert run.main() == 0
    output = read(out)
    assert output["set"] == "dev"
    assert Counter(loads) == Counter(url for school in read(schools) for url in school["pages"])
    for school in output["schools"].values():
        assert school["status"] == "complete" and all(row["status"] == "complete" for row in school["pages"])
        assert set(school["methods"]) == {"R", "E"}
        assert all(value["status"] == "complete" for value in school["methods"].values())
        expected = Counter((row["url"], day) for row in school["pages"] for day in row["candidates"])
        method = school["methods"]["E"]
        for key in ("decisions", "requests"):
            assert Counter((row["url"], row["date"]) for row in method[key]) == expected
        assert all("error" not in row for row in method["requests"])
        for row in method["decisions"]:
            if row["event"]:
                assert row["raw_event"] is True
            if row["reasons"] == ["start_not_in_excerpt"]:
                assert row["event"] and row["start"] is None
    scored = Path(directory) / "score.json"
    with patch.object(sys, "argv", ["score.py", "--config", str(HERE / "config.json"), "--out", str(scored), str(out)]):
        score.main()
    combined = read(scored)
    assert set(combined) == set(score.selected_sets(read(HERE / "config.json")["set"]))
    assert combined["test"]["gemma-26b"]["schools"]["missing_result"] == 100
    assert combined["test2"]["gemma-26b"]["schools"]["missing_result"] == 100
    summary = combined["dev"]["gemma-26b"]["methods"]
    assert set(summary) == set(score.METHODS)
    assert all(row["scored_schools"] == 40 for row in summary.values())
    assert summary["E"]["verification"]["reasons"]["name_not_in_excerpt"] > 0
    assert summary["E"]["verification"]["start_removed"] > 0
    assert summary["E"]["verification"]["model_null"] > 0
    assert summary["E_raw"]["false_positive"] > summary["E"]["false_positive"]
    raw = out.read_text(encoding="utf-8")
    assert all(f'"{key}"' not in raw for key in ("excerpt", "heading", "body", "evidence", "name"))
    assert "架空の開催名" not in raw
    print(f"40 dev schools: R/E, {FakeLlama.messages} model requests, raw/final scoring and exclusions OK")


def check_html(html, day="2027-02-20", name="学校説明会", start=None, limit=1800):
    page = TrialHTML()
    page.feed(html)
    page.close()
    page.flush()
    excerpt = excerpt_for(page.title, collect(page)[day], limit=limit)
    assert len(excerpt.text) <= limit
    school = {"name": "架空あおば高等学校", "kind": "high_school", "municipality": "杉並区"}
    return verify(name, start, excerpt, day, school)


def fixtures():
    assert check_html("<title>ＯＣ・春の説明会</title><p>2027/2/20</p><p>午後2時</p>",
                      name="OC— 春の説明会", start="14:00") == (True, "14:00", [])
    assert check_html("<title>学校説明会</title><p>2027/2/20 10:30</p>", start="15:00") \
        == (True, None, ["start_not_in_excerpt"])
    assert check_html("<h1>学校説明会</h1><p>2027/2/20</p>", name="本文にない学校説明会") \
        == (False, None, ["name_not_in_excerpt"])
    assert check_html("<h1>学校説明会</h1><h2>【中野】学校説明会</h2><p>2027/2/20 14:00</p>") \
        == (False, None, ["other_campus"])
    assert check_html("<h1>学校説明会</h1><h2>【中野】全校合同学校説明会</h2><p>2027/2/20</p>") \
        == (True, None, [])
    assert check_html("<h1>学校説明会</h1><h2>【杉並】学校説明会</h2><p>2027/2/20</p>") \
        == (True, None, [])
    assert check_html("<h1>学校説明会</h1><h2>【西ウィング】学校説明会</h2><p>2027/2/20</p>") \
        == (True, None, [])
    assert check_html("<h1>高校向け学校説明会</h1><h2>新5・6年生対象の学校説明会</h2><p>2027/2/20</p>") \
        == (False, None, ["junior_only"])
    assert check_html("<h1>学校説明会</h1><p>2027/2/20</p><p>対象: 小学生・中学生</p>") \
        == (True, None, [])
    assert check_html("<h1>学校説明会</h1><p>2027/2/20</p><p>対象</p><p>小学生</p>") \
        == (False, None, ["junior_only"])
    contents = "<h1>学校説明会</h1><p>学校説明会 2027/2/20、エントリー期間: 2027/2/1〜2/19</p>"
    assert check_html(contents, day="2027-02-19") == (False, None, ["administrative_date"])
    assert check_html(contents, day="2027-02-20") == (True, None, [])
    assert check_html("<title>学校説明会</title><h1>出願期間</h1><h2>日程</h2><p>2027/2/20</p>") \
        == (False, None, ["administrative_date"])
    assert check_html("<title>星見の集い</title><h1>学校説明会</h1><p>2027/2/20</p>",
                      name="星見の集い") == (True, None, [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots", type=Path, default=ROOT.parent / "review" / "pages")
    parser.add_argument("--http", action="store_true")
    args = parser.parse_args()
    fixtures()
    with TemporaryDirectory(dir=ROOT) as directory:
        if args.http:
            with ThreadingHTTPServer(("127.0.0.1", 0), FakeLlama) as server:
                Thread(target=server.serve_forever, daemon=True).start()
                try:
                    check(server.server_port, args.snapshots, directory)
                finally:
                    server.shutdown()
        else:
            with patch.object(HTTPConnection, "connect", memory_connect):
                check(8080, args.snapshots, directory)


if __name__ == "__main__":
    main()
