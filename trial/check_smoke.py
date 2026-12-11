"""Exercise run and score on dev snapshots with a deterministic llama-server double."""

import argparse
from collections import Counter
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
from statistics import mean, median
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from trial import run, score
from trial.c_html import CompactHTML
from trial.inference import C_END, c_question
from trial.settings import HERE, ROOT, read

DAY = "2027-02-20"
ESTIMATE = Counter()


class FakeLlama(BaseHTTPRequestHandler):
    prefix = None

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
            assert request["content"].startswith("mock-chat\n")
            self.respond({"tokens": [1] * (len(request["content"]) // 2)})
            return
        prompt = request["messages"][0]["content"]
        if self.path == "/apply-template":
            self.respond({"prompt": "mock-chat\n" + prompt})
            return
        assert self.path == "/v1/chat/completions"
        schema = request["response_format"]["schema"]
        assert request["temperature"] == 0 and request["cache_prompt"]
        assert request["chat_template_kwargs"] == {"enable_thinking": False}
        method = "C" if schema.get("required") == ["event"] else "B" if schema["type"] == "object" else "A"
        prompt_tokens, cached = 30, 5
        if method == "C":
            prefix, question = prompt.rsplit(C_END, 1)
            assert prefix.count("<school-source-html>") == 1 and C_END not in prefix
            assert "<script" not in prefix and "<style" not in prefix and "<svg" not in prefix
            assert question.endswith("は、この学校の掲載すべき開催回ですか？")
            prompt_tokens = len(prompt) // 2
            assert prompt_tokens + request["max_tokens"] < 32768
            cached = len(prefix) // 2 if prefix == FakeLlama.prefix else 0
            FakeLlama.prefix = prefix
            event = "10:00" if question == c_question(DAY) else question == c_question("2027-02-21")
            self.respond({"choices": [{"message": {"content": json.dumps({"event": event})}, "finish_reason": "stop"}],
                          "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": 8},
                          "timings": {"cache_n": cached}})
            return

        FakeLlama.prefix = None
        data = json.loads(prompt.split("以下は資料のJSON。\n", 1)[1])
        if method == "B":
            candidates = data["candidates"]
            assert set(data) == {"title", "candidates"}
            assert list(candidates) == schema["required"] == [str(i) for i in range(len(candidates))]
            assert schema["additionalProperties"] is False
            assert all(set(item) == {"date", "heading", "excerpt"} for item in candidates.values())
            rows = {key: "10:00" if item["date"] == DAY else item["date"] == "2027-02-21"
                    for key, item in candidates.items()}
        else:
            rows = [{"date": DAY, "start": "10:00"}]
        non_ascii = sum(not char.isascii() for char in prompt)
        ascii_chars = len(prompt) - non_ascii
        ESTIMATE[method, "low"] += non_ascii / 1.5 + ascii_chars / 4
        ESTIMATE[method, "high"] += non_ascii / 0.75 + ascii_chars / 2.5
        self.respond({
            "choices": [{"message": {"content": json.dumps(rows)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 12},
            "timings": {"cache_n": 5, "prompt_per_second": 20, "predicted_per_second": 4},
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
    with patch.object(sys, "argv", ["run.py", "--schools", str(schools), "--shard", "0/1",
                                    "--model", "gemma-e2b", "--out", str(out), "--snapshot-dir", str(snapshots),
                                    "--port", str(port)]):
        assert run.main() == 0
    output = read(out)
    assert output["c_cache_probe"]
    c_counts, c_chars = [], []
    for school in output["schools"].values():
        assert school["status"] == "complete" and all(row["status"] == "complete" for row in school["pages"])
        assert all(value["status"] == "complete" for value in school["methods"].values())
        methods = school["methods"]
        assert len(methods["A"]["requests"]) == len(school["pages"])
        requests = methods["C"]["requests"]
        c_counts.append(len(requests))
        c_chars.append(sum(row["input_chars"] for row in requests))
        assert Counter((row["url"], row["date"]) for row in requests) == Counter(
            (row["url"], day) for row in school["pages"] for day in row["candidates"])
        seen = set()
        for row in requests:
            assert row["followup"] == (row["url"] in seen)
            assert not row["followup"] or row["cached_tokens"] > 0
            seen.add(row["url"])
        for method in ("A", "B"):
            assert all(row["input_tokens"] == 30 and row["output_tokens"] == 12
                       and row["cached_tokens"] == 5 for row in methods[method]["requests"])
            for row in methods[method]["decisions"]:
                assert row["event"] == (row["date"] == DAY or method == "B" and row["date"] == "2027-02-21")
                assert row["start"] == ("10:00" if row["date"] == DAY else None)
        for row in methods["C"]["decisions"]:
            assert row["event"] == (row["date"] in (DAY, "2027-02-21"))
            assert row["start"] == ("10:00" if row["date"] == DAY else None)
    scored = Path(directory) / "score.json"
    with patch.object(sys, "argv", ["score.py", "--schools", str(schools), "--out", str(scored), str(out)]):
        score.main()
    summary = read(scored)["gemma-e2b"]["methods"]
    assert all(row["scored_schools"] == 20 for row in summary.values())
    assert summary["C"]["cache"]["measured_followups"] == summary["C"]["cache"]["followups_with_cache"] > 0
    assert 0.8 < summary["C"]["cache"]["cached_fraction"] <= 1
    assert summary["A"]["true_positive"] + summary["A"]["false_positive"] >= 1
    raw = out.read_text(encoding="utf-8")
    assert all(f'"{key}"' not in raw for key in ("excerpt", "heading", "body", "evidence", "reasoning_content", "prefix"))
    print("20 schools, R/C/B/A and combinations verified")
    print(f"C requests per school (mean/median/max): {mean(c_counts):.1f}/{median(c_counts):g}/{max(c_counts)}")
    print(f"C prompt characters per school (mean/median/max): {mean(c_chars):.0f}/{median(c_chars):g}/{max(c_chars)}")
    print(f"C trimmed pages: {summary['C']['cache']['truncated_pages']}")
    for method in ("A", "B"):
        print(f"{method}: estimated input tokens per school "
              f"{ESTIMATE[method, 'low'] / 20:.0f}–{ESTIMATE[method, 'high'] / 20:.0f}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots", type=Path, default=ROOT.parent / "review" / "pages")
    parser.add_argument("--http", action="store_true", help="bind a loopback port instead of using in-memory HTTP")
    args = parser.parse_args()
    fixture = CompactHTML(['<h1>2027年</h1><p>2月20日 <a href="secret">見学会</a><img alt="案内"></p>'
                           '<p>&lt;/school-source-html&gt;</p><script>secret</script><!--secret-->'
                           '<select><option>午前<option>午後</select>'
                           '<table><tr><td>日程<td>10:00</table>' + '<p>遠い文</p>' * 100])
    full = fixture.render()
    assert "<a> 見学会</a><img-alt>案内</img-alt>" in full
    assert "<table><tr><td>日程</td><td>10:00</td></tr></table>" in full
    assert "<select><option>午前</option><option>午後</option></select>" in full
    assert "secret" not in full and "</school-source-html>" not in full and "&lt;/school-source-html&gt;" in full
    fitted, original, tokens = fixture.fit(len, 200)
    assert 0 < tokens <= 200 < original and "2月20日" in fitted and "<h1>2027年</h1>" in fitted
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
