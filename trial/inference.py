"""Call a local llama-server and retain only numeric inference telemetry."""

from datetime import date
from html import escape
from http.client import HTTPException
import json
import math
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from collector.reviewed import valid_clock
from trial.settings import BASELINE, HERE, LAST_DAY

PROMPT = (HERE / "prompt.txt").read_text(encoding="utf-8").strip()
SOURCE_END = "</school-source>\n\n"
NULL = {"type": "null"}
CLOCK = {"type": "string", "pattern": "^([01][0-9]|2[0-3]):[0-5][0-9]$"}
FIELDS = {"name": {"anyOf": [NULL, {"type": "string", "minLength": 1, "maxLength": 120}]},
          "start": {"anyOf": [NULL, CLOCK]}}
SCHEMA = {"type": "object", "properties": FIELDS, "required": list(FIELDS), "additionalProperties": False}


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


def prefix(school, material):
    name = escape(school["name"], quote=False)
    city = escape(school["municipality"], quote=False)
    return (f"{PROMPT}\n\n基準日: {BASELINE}。対象期間の末日: {LAST_DAY}。\n"
            f"学校名: {name}。所在地: {city}。{school['audience']}\n"
            f"学校資料\n<school-source>{escape(material, quote=False)}{SOURCE_END}")


def question(day):
    value = date.fromisoformat(day)
    weekday = "月火水木金土日"[value.weekday()]
    return f"{value.year}年{value.month}月{value.day}日（{weekday}曜日）は、この学校の掲載すべき開催回ですか？"


class Llama:
    def __init__(self, model, port, timeout, deadline):
        self.url = f"http://127.0.0.1:{port}"
        self.model = model
        self.timeout = timeout
        self.deadline = deadline
        self.opener = build_opener(ProxyHandler({}), LocalOnly())

    def post(self, path, data):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise Deadline()
        body = json.dumps(data, ensure_ascii=False).encode("utf-8", errors="replace")
        request = Request(self.url + path, data=body, headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=min(self.timeout, remaining)) as answer:
                reply = answer.read(512_001)
            if len(reply) > 512_000:
                raise InferenceError("response_too_large")
            return json.loads(reply)
        except HTTPError as error:
            error.close()
            raise InferenceError(f"http_{error.code}") from None
        except TimeoutError:
            raise InferenceError("request_timeout") from None
        except (OSError, HTTPException):
            raise InferenceError("connection_failed") from None
        except ValueError:
            raise InferenceError("invalid_response_json") from None

    def request(self, text, telemetry):
        start = time.monotonic()
        try:
            response = self.post("/v1/chat/completions", {
                "model": self.model, "messages": [{"role": "user", "content": text}],
                "temperature": 0, "cache_prompt": True, "reasoning_effort": "none",
                "chat_template_kwargs": {"enable_thinking": False},
                "max_tokens": 128, "response_format": {"type": "json_schema", "schema": SCHEMA},
            })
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
            if choice.get("finish_reason") == "length":
                raise InferenceError("output_truncated")
            message = choice["message"]
            if message.get("reasoning_content"):
                raise InferenceError("thinking_enabled")
            result = json.loads(message["content"])
        except (AttributeError, KeyError, TypeError, ValueError):
            raise InferenceError("invalid_content_json") from None
        if (not isinstance(result, dict) or result.keys() != FIELDS.keys()
                or not (result["name"] is None or isinstance(result["name"], str) and 1 <= len(result["name"]) <= 120)
                or not (result["start"] is None or valid_clock(result["start"]))):
            raise InferenceError("invalid_output_schema")
        return result["name"], result["start"]
