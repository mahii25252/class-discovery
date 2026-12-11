"""Call the local llama-server, keeping request and response text in memory."""

from datetime import date
from http.client import HTTPException
import json
import math
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from collector.reviewed import valid_clock, valid_day
from trial.settings import BASELINE, HERE, LAST_DAY

PROMPT, GUIDE_A, GUIDE_B, GUIDE_C = (HERE / "prompt.txt").read_text(encoding="utf-8").strip().split("\n\n")
CLOCK = {"type": "string", "pattern": "^([01][0-9]|2[0-3]):[0-5][0-9]$"}
DATE = {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
A_FIELDS = {"date": DATE, "start": {"anyOf": [{"type": "null"}, CLOCK]}}
B_VALUE = {"anyOf": [{"type": "boolean"}, CLOCK]}
BATCH_SIZE = 8
C_OUTPUT_TOKENS = 32
# Count a rendered prompt once per page; leave space for variations in the date suffix.
C_PROMPT_LIMIT = 32768 - C_OUTPUT_TOKENS - 96
C_FIELDS = {"event": B_VALUE}
C_END = "</school-source-html>\n\n"
CHAT_OPTIONS = {"reasoning_effort": "none", "chat_template_kwargs": {"enable_thinking": False}}


class InferenceError(Exception):
    pass


class Deadline(Exception):
    pass


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def number(value):
    if type(value) in (int, float) and 0 <= value <= 1e12 and math.isfinite(value):
        return value
    return None


def schema(method, size):
    if method in ("B", "C"):
        fields = C_FIELDS if method == "C" else {str(number): B_VALUE for number in range(size)}
        return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}
    return {"type": "array", "items": {"type": "object", "properties": A_FIELDS,
                                       "required": list(A_FIELDS), "additionalProperties": False}}


def b_batch(items):
    return {"title": items[0]["title"], "candidates": {
        str(number): {key: item[key] for key in ("date", "heading", "excerpt")}
        for number, item in enumerate(items)}}


def c_prefix(audience, html):
    return (f"{PROMPT}\n{GUIDE_C}\n\n基準日: {BASELINE}。対象期間の末日: {LAST_DAY}。学校種: {audience}。\n"
            f"学校資料HTML\n<school-source-html>{html}{C_END}")


def c_question(day):
    value = date.fromisoformat(day)
    weekday = "月火水木金土日"[value.weekday()]
    return f"{value.year}年{value.month}月{value.day}日（{weekday}曜日）は、この学校の掲載すべき開催回ですか？"


class Llama:
    def __init__(self, model, port, timeout, deadline, *, c_timeout):
        self.url = f"http://127.0.0.1:{port}"
        self.model = model
        self.timeout = timeout
        self.c_timeout = c_timeout
        self.deadline = deadline
        self.opener = build_opener(ProxyHandler({}), LocalOnly())

    def post(self, path, data, *, cap=512_000, timeout=None):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise Deadline()
        body = json.dumps(data, ensure_ascii=False).encode("utf-8", errors="replace")
        request = Request(self.url + path, data=body,
                          headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=min(timeout or self.timeout, remaining)) as answer:
                body = answer.read(cap + 1)
            if len(body) > cap:
                raise InferenceError("response_too_large")
            return json.loads(body)
        except HTTPError as error:
            error.close()
            raise InferenceError(f"http_{error.code}") from None
        except TimeoutError:
            raise InferenceError("request_timeout") from None
        except (OSError, HTTPException):
            raise InferenceError("connection_failed") from None
        except (ValueError, UnicodeError):
            raise InferenceError("invalid_response_json") from None

    def count_prompt(self, text):
        try:
            formatted = self.post("/apply-template", {
                "messages": [{"role": "user", "content": text}], **CHAT_OPTIONS,
            }, cap=16 * 1024 ** 2)["prompt"]
            tokens = self.post("/tokenize", {
                "content": formatted, "add_special": True, "parse_special": True,
            }, cap=16 * 1024 ** 2)["tokens"]
            if isinstance(tokens, list):
                return len(tokens)
        except (KeyError, TypeError):
            pass
        raise InferenceError("invalid_tokenization_response")

    def request(self, method, audience, data, telemetry):
        if method == "C":
            return self.complete("C", data["prefix"] + c_question(data["date"]), 1, telemetry)
        if method == "B":
            guide = GUIDE_B
            mode = ""
            size = len(data["candidates"])
        else:
            guide = GUIDE_A
            mode = "掲載する開催回だけ date（YYYY-MM-DD）と start を返す。該当なしは []。\n"
            size = 0
        material = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        material = material.replace("<", r"\u003c").replace(">", r"\u003e")
        text = (f"{PROMPT}\n{guide}\n\n基準日: {BASELINE}。対象期間の末日: {LAST_DAY}。学校種: {audience}。\n"
                f"{mode}\n以下は資料のJSON。\n{material}")
        return self.complete(method, text, size, telemetry)

    def complete(self, method, text, size, telemetry, *, timeout=None):
        start = time.monotonic()
        maximum = {"A": 1600, "B": 16 * size + 16, "C": C_OUTPUT_TOKENS}[method]
        timeout = timeout or (self.c_timeout if method == "C" else self.timeout)
        try:
            response = self.post("/v1/chat/completions", {
                "model": self.model, "messages": [{"role": "user", "content": text}],
                "temperature": 0, "cache_prompt": True, **CHAT_OPTIONS,
                "max_tokens": maximum, "response_format": {"type": "json_schema", "schema": schema(method, size)},
            }, timeout=timeout)
        finally:
            telemetry["seconds"] = round(time.monotonic() - start, 3)

        try:
            usage = response.get("usage", {})
            timings = response.get("timings", {})
            cached = number(timings.get("cache_n"))
            if cached is None:
                cached = number(usage.get("prompt_tokens_details", {}).get("cached_tokens"))
            telemetry.update(input_tokens=number(usage.get("prompt_tokens")),
                             output_tokens=number(usage.get("completion_tokens")),
                             cached_tokens=cached,
                             prompt_tokens_per_second=number(timings.get("prompt_per_second")),
                             generation_tokens_per_second=number(timings.get("predicted_per_second")))
            choice, = response["choices"]
            message = choice["message"]
            if message.get("reasoning_content"):
                raise InferenceError("thinking_enabled")
            if choice.get("finish_reason") == "length":
                raise InferenceError("output_truncated")
            if "<think>" in message["content"] or "<|channel>thought" in message["content"]:
                raise InferenceError("thinking_enabled")
            rows = json.loads(message["content"])
        except (AttributeError, KeyError, TypeError, ValueError):
            raise InferenceError("invalid_content_json") from None

        if method in ("B", "C"):
            if (not isinstance(rows, dict) or rows.keys() != schema(method, size)["properties"].keys()
                    or not all(type(value) is bool or valid_clock(value) for value in rows.values())):
                raise InferenceError("invalid_output_schema")
        elif not isinstance(rows, list) or not all(
                isinstance(row, dict) and row.keys() == A_FIELDS.keys() and valid_day(row["date"])
                and (row["start"] is None or valid_clock(row["start"])) for row in rows):
            raise InferenceError("invalid_output_schema")
        return rows

    def probe(self):
        data = b_batch([{"date": "2027-02-20", "title": "", "heading": "", "excerpt": "2月20日 申込締切"}])
        self.request("B", "高等学校", data, {})

    def probe_c_cache(self):
        audience = "高等学校"
        first, second = "2027-02-20", "2027-02-21"
        body = "".join(f"<p>開催日程を掲載しています。案内番号 {number}。</p>" for number in range(48))
        prefix = c_prefix(audience, body)
        self.complete("C", prefix + c_question(first), 1, {}, timeout=self.timeout)
        followup = {}
        self.complete("C", prefix + c_question(second), 1, followup, timeout=self.timeout)
        rules_tokens = self.count_prompt(c_prefix(audience, "") + c_question(second))
        return (followup.get("cached_tokens") or 0) > rules_tokens
