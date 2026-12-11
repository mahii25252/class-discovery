"""Evaluate R, C, B and A on one zero-based shard."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import signal
import sys
import time

if not __package__:
    sys.path[0] = str(Path(__file__).resolve().parent.parent)

from collector.registry import SCHOOL_CODE, SCHOOL_TYPES
from collector.reviewed import absolute_https, start_time, valid_clock
from collector.transport import RobotsDenied, SourceError
from collector.verified import fetch_candidates, verified_publication
from trial.c_html import CompactHTML
from trial.candidates import collect, page_body
from trial.inference import BATCH_SIZE, C_PROMPT_LIMIT, Deadline, InferenceError, Llama, b_batch, c_prefix, c_question
from trial.pages import Pages, registered_sources
from trial.settings import BASELINE, LAST_DAY, MODELS, read, write

AUDIENCES = dict(zip(SCHOOL_TYPES, ("高等学校", "中等教育学校", "大学", "短期大学", "高等専門学校", "専門学校")))


def stop(_signum, _frame):
    raise Deadline()


def method_result():
    return {"status": "pending", "decisions": [], "requests": [], "seconds": 0}


def trial_school(school, result, snapshot, registered, model, shared, checkpoint):
    cache = Pages(school, registered.get(school["code"], []), snapshot, shared)
    loaded = {}
    for url in school["pages"]:
        page_data = {"url": url, "status": "pending", "candidates": []}
        result["pages"].append(page_data)
        start = time.monotonic()
        try:
            page, final = cache.load(url)
        except RobotsDenied:
            page_data["status"] = "robots_denied"
        except (OSError, ValueError):
            page_data["status"] = "unavailable"
        else:
            items, lines = collect(page)
            page_data.update(status="complete", candidates=sorted({item["date"] for item in items}))
            loaded[url] = (page, final, items, lines)
        finally:
            page_data["seconds"] = round(time.monotonic() - start, 3)
        checkpoint()

    if not loaded:
        result["status"] = "fetch_failed"
        return

    result["methods"]["R"] = rule(school["code"], cache, loaded)
    audience = AUDIENCES[school["code"][:2]]
    for method in ("C", "B", "A"):
        output = result["methods"][method]
        output["status"] = "running"
        start = time.monotonic()
        try:
            for url, (page, _, items, lines) in loaded.items():
                if method == "C":
                    run_c_page(model, audience, url, page, items, output)
                    checkpoint()
                    continue
                if method == "B":
                    batches = (b_batch(items[offset:offset + BATCH_SIZE])
                               for offset in range(0, len(items), BATCH_SIZE))
                else:
                    batches = ({"body": page_body(page, lines)},)
                for batch in batches:
                    infer(model, method, audience, url, batch, output)
                checkpoint()
        finally:
            output["seconds"] = round(time.monotonic() - start, 3)
        records = (*output["requests"], *output.get("pages", ()))
        output["status"] = "failed" if any("error" in record for record in records) else "complete"
        checkpoint()
    result["status"] = "complete"


def run_c_page(model, audience, url, page, items, output):
    dates = sorted({item["date"] for item in items})
    if not dates:
        return
    record = {"url": url}
    output.setdefault("pages", []).append(record)
    try:
        document = CompactHTML(page.source_parts)
    except (AssertionError, ValueError):
        record["error"] = "invalid_html"
        return
    question = c_question(dates[0])
    try:
        html, original_chars, tokens = document.fit(
            lambda text: model.count_prompt(c_prefix(audience, text) + question), C_PROMPT_LIMIT)
        if tokens > C_PROMPT_LIMIT:
            raise InferenceError("context_limit")
    except InferenceError as error:
        record["error"] = str(error)
        return
    record.update(html_chars=len(html), original_html_chars=original_chars, truncated=len(html) < original_chars)
    prefix = c_prefix(audience, html)
    for index, day in enumerate(dates):
        infer(model, "C", audience, url, {"prefix": prefix, "date": day}, output,
              date=day, followup=bool(index), input_chars=len(prefix) + len(c_question(day)))


def infer(model, method, audience, url, batch, output, **measurements):
    request = {"url": url, **measurements}
    output["requests"].append(request)
    try:
        rows = model.request(method, audience, batch, request)
    except InferenceError as error:
        request["error"] = str(error)
        return
    if method == "B":
        rows = ({"date": batch["candidates"][key]["date"], "event": value is not False,
                 "start": value if isinstance(value, str) else None} for key, value in rows.items())
    elif method == "C":
        value = rows["event"]
        rows = [{"date": batch["date"], "event": value is not False,
                 "start": value if isinstance(value, str) else None}]
    for row in rows:
        day = row["date"]
        if BASELINE.isoformat() <= day <= LAST_DAY.isoformat():
            event = row.get("event", True)
            output["decisions"].append({"url": url, "date": day, "event": event,
                                        "start": row["start"] if event else None})


def rule(code, cache, loaded):
    start = time.monotonic()
    output = method_result()
    rows, urls = [], {}
    for url, (_, final, _, _) in loaded.items():
        urls.setdefault(final, url)
        try:
            _, _, candidates = fetch_candidates(cache.source(url), BASELINE, cache, follow_links=False)
            rows.extend(candidates)
        except (OSError, SourceError):
            output["status"] = "failed"
    published = verified_publication({"code": code, "kind": SCHOOL_TYPES[code[:2]]}, {}, rows,
                                     datetime.now(timezone.utc).isoformat(), None, BASELINE)
    for event in published["events"]:
        if event["date"] <= LAST_DAY.isoformat() and event["status"] != "cancelled":
            clock = start_time(event)
            output["decisions"].append({"url": urls[event["official_url"]], "date": event["date"],
                                        "event": True, "start": clock if valid_clock(clock) else None})
    if output["status"] != "failed":
        output["status"] = "complete"
    output["seconds"] = round(time.monotonic() - start, 3)
    return output


def load_schools(path):
    schools = read(path)
    seen = set()
    for school in schools:
        code = school["code"]
        urls = school["pages"]
        if (not SCHOOL_CODE.fullmatch(code) or code[:2] not in SCHOOL_TYPES or code in seen
                or not urls or len(urls) != len(set(urls))
                or not all(absolute_https(url) for url in [school["home"], *urls])):
            raise ValueError("invalid school data")
        seen.add(code)
    return [{key: school[key] for key in ("code", "home", "pages")} for school in schools]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schools", type=Path, required=True)
    parser.add_argument("--shard", required=True, help="zero-based i/n")
    parser.add_argument("--model", choices=MODELS, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--budget-seconds", type=int, default=5 * 60 * 60)
    parser.add_argument("--request-timeout", type=int, default=180)
    parser.add_argument("--c-request-timeout", type=int, default=1800, help="allow longer CPU prefill for C")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--snapshot-dir", type=Path, help="local validation with saved HTML")
    args = parser.parse_args()
    try:
        index, total = map(int, args.shard.split("/"))
        if (not 0 <= index < total or not 1 <= args.port <= 65535
                or min(args.budget_seconds, args.request_timeout, args.c_request_timeout) <= 0):
            raise ValueError()
        schools = load_schools(args.schools)[index::total]
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("invalid shard, timeout or school data")

    work = {"model": args.model, "shard": args.shard, "schools": {
        school["code"]: {"status": "pending", "pages": [], "methods": {method: method_result()
                                                                     for method in ("R", "C", "B", "A")}}
        for school in schools}}
    args.out.parent.mkdir(parents=True, exist_ok=True)

    def checkpoint():
        write(args.out, work)

    checkpoint()
    started = time.monotonic()
    model = Llama(args.model, args.port, args.request_timeout, started + args.budget_seconds,
                  c_timeout=args.c_request_timeout)
    failed = False
    signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, args.budget_seconds)
    try:
        try:
            model.probe()
        except InferenceError as error:
            work["probe"] = str(error)
            print(f"モデルのJSON確認に失敗 ({error})", file=sys.stderr)
            return 1
        work["probe"] = "complete"
        try:
            work["c_cache_probe"] = model.probe_c_cache()
        except InferenceError:
            work["c_cache_probe"] = False
        if not work["c_cache_probe"]:
            print(f"{args.model}: 接続確認で方式Cのページキャッシュを検出できませんでした。")
        counts = Counter(url for school in schools for url in school["pages"])
        shared = {url: None for url, count in counts.items() if count > 1 and args.snapshot_dir is None}
        registered = registered_sources()
        for school in schools:
            result = work["schools"][school["code"]]
            result["status"] = "running"
            start = time.monotonic()
            try:
                trial_school(school, result, args.snapshot_dir, registered, model, shared, checkpoint)
            except Deadline:
                result["status"] = "budget"
                raise
            except Exception:
                failed = True
                result["status"] = "internal_error"
                print(f"{school['code']} の試行中に内部エラーが発生しました。", file=sys.stderr)
            finally:
                result["seconds"] = round(time.monotonic() - start, 3)
                checkpoint()
    except Deadline:
        print("実行時間の上限に到達しました。")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        work["seconds"] = round(time.monotonic() - started, 3)
        checkpoint()
    return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        # Exception messages can include URLs, source text or the runner's local paths.
        print("試行の内部エラー。結果ファイルを確認してください。", file=sys.stderr)
        sys.exit(1)
