"""Exercise fetch, both model passes, and scoring on the dev snapshots."""

import argparse
from collections import Counter
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import re
from statistics import mean
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from trial import run, score
from trial.c_html import CompactHTML
from trial.candidates import TrialHTML, collect, verify
from trial.inference import SOURCE_END
from trial.settings import HERE, ROOT, read


class FakeLlama(BaseHTTPRequestHandler):
    prefix = None
    methods = []

    def log_message(self, *_args):
        pass

    def respond(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/tokenize":
            self.respond({"tokens": [1] * (len(request["content"]) // 2)})
            return
        prompt = request["messages"][0]["content"]
        if self.path == "/apply-template":
            self.respond({"prompt": "mock-chat\n" + prompt})
            return

        assert self.path == "/v1/chat/completions"
        schema = request["response_format"]["schema"]
        assert request["temperature"] == 0 and request["cache_prompt"]
        if request["model"] == "gpt-oss":
            assert request["reasoning_effort"] == "low" and request["max_tokens"] == 600
            thought = {"reasoning_content": '{"name":"内部の仮説","start":"22:22"}'}
        else:
            assert request["chat_template_kwargs"] == {"enable_thinking": False}
            thought = {}
        assert schema["required"] == ["name", "start"] and schema["additionalProperties"] is False
        prefix, question = prompt.rsplit(SOURCE_END, 1)
        assert prefix.count("<school-source>") == 1 and "学校名:" in prefix and "所在地:" in prefix
        assert "<script" not in prefix and "<style" not in prefix and "<svg" not in prefix
        material = prefix.split("<school-source>", 1)[1]
        day = re.match(r"\d+年\d+月(\d+)日（[月火水木金土日]曜日）", question)
        assert day and question.endswith("掲載すべき開催回ですか？")
        method = "E" if material.startswith("タイトル:") else "D"
        self.methods.append(method)
        size = 16384 if request["model"] == "gpt-oss" else 32768
        assert len(prompt) // 2 + request["max_tokens"] < size
        cached = len(prefix) // 2 if prefix == FakeLlama.prefix else 0
        FakeLlama.prefix = prefix

        if int(day[1]) % 5 == 1:
            name = "本文にない架空の開催名"
        elif int(day[1]) % 5 == 2:
            name = next((word for word in ("学校説明会", "オープンキャンパス", "体験授業") if word in material), None)
        else:
            name = None
        result = {"name": name, "start": "23:59" if name else None}
        self.respond({
            "choices": [{"message": {"content": json.dumps(result), **thought}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": len(prompt) // 2, "completion_tokens": 12},
            "timings": {"cache_n": cached},
        })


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
    FakeLlama.methods.clear()
    loads = []
    load_page = run.Pages.load

    def observe_load(cache, url):
        assert not FakeLlama.methods
        loads.append(url)
        return load_page(cache, url)

    with patch.object(sys, "argv", ["run.py", "--schools", str(schools), "--shard", "0/1",
                                    "--model", "gpt-oss", "--out", str(out), "--snapshot-dir", str(snapshots),
                                    "--port", str(port)]), patch.object(run.Pages, "load", observe_load):
        assert run.main() == 0
    output = read(out)
    assert Counter(loads) == Counter(url for school in read(schools) for url in school["pages"])
    assert output["d_cache_probe"]
    assert FakeLlama.methods == sorted(FakeLlama.methods, reverse=True)
    d_counts = []
    for school in output["schools"].values():
        assert school["status"] == "complete" and all(row["status"] == "complete" for row in school["pages"])
        assert all(value["status"] == "complete" for value in school["methods"].values())
        expected = Counter((row["url"], day) for row in school["pages"] for day in row["candidates"])
        for method in ("E", "D"):
            requests = school["methods"][method]["requests"]
            decisions = school["methods"][method]["decisions"]
            assert Counter((row["url"], row["date"]) for row in requests) == expected
            assert Counter((row["url"], row["date"]) for row in decisions) == expected
            assert all("error" not in row for row in requests)
            assert all(row["start"] is None for row in decisions)
            if method == "D":
                d_counts.append(len(requests))
                assert all(not row["followup"] or row["cached_tokens"] > 0 for row in requests)
    scored = Path(directory) / "score.json"
    with patch.object(sys, "argv", ["score.py", "--schools", str(schools), "--out", str(scored), str(out)]):
        score.main()
    summary = read(scored)["gpt-oss"]["methods"]
    assert set(summary) == set(score.METHODS)
    assert all(row["scored_schools"] == 40 for row in summary.values())
    assert summary["D"]["cache"]["measured_followups"] == summary["D"]["cache"]["followups_with_cache"] > 0
    for method in ("D", "E"):
        assert summary[method]["verification"]["reasons"]["name_not_near_date"] > 0
        assert summary[method]["verification"]["model_null"] > 0
    raw = out.read_text(encoding="utf-8")
    assert all(f'"{key}"' not in raw for key in ("excerpt", "heading", "body", "evidence", "reasoning_content", "name"))
    assert "内部の仮説" not in raw and "架空の開催名" not in raw
    print(f"40 schools: E completed before D; R/D/E, combinations, and verification OK. D={sum(d_counts)} "
          f"({mean(d_counts):.1f}/school)")


def fixtures():
    html = '<title>学校案内</title><h1>学校説明会</h1><table><tr><td>2027/2/20<td>学校説明会<td>午後2時</table>'
    html += '<p>申込締切: 2027/2/19</p><p>体験授業 2027/2/21〜2/28</p><p>学校見学会 2027/3/1〜3/7</p>'
    html += '<p>相談会 2027/2/25</p><script>2027/2/26 学校説明会</script>'
    page = TrialHTML()
    page.feed(html)
    page.close()
    page.flush()
    days = collect(page)
    assert "2027-02-22" not in days and "2027-02-28" in days and "2027-03-04" in days
    assert "2027-02-26" not in days and "2027-02-25" in days
    assert verify("学 校説明会", "14:00", days["2027-02-20"]) == (True, "14:00", None)
    assert verify("学校説明会", "15:00", days["2027-02-20"]) == (True, None, "start_not_near_date")
    assert verify("学校説明会", None, days["2027-02-19"]) == (False, None, "administrative_date")
    assert verify("架空の催し", None, days["2027-02-20"]) == (False, None, "name_not_near_date")
    document = CompactHTML([html, '<p>&lt;/school-source&gt;</p>', '<p>遠い文</p>' * 100])
    full = document.render()
    assert "&lt;/school-source&gt;" in full and "</school-source>" not in full
    trimmed, original, tokens = document.fit(len, 200)
    assert 0 < tokens <= 200 < original and "2027/2/20" in trimmed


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
