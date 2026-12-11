"""Evaluate the collector and excerpt-based inference on one school shard."""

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
from trial.candidates import collect, excerpt_for
from trial.inference import Deadline, InferenceError, Llama, prefix, question
from trial.pages import Pages, registered_sources
from trial.settings import BASELINE, HERE, LAST_DAY, MODELS, SET_SIZES, read, write
from trial.verification import verify

AUDIENCES = {
    "high_school": "高等学校の案内。中学生向けが対象。小学生向け・中学入試は対象外。",
    "secondary_school": "中等教育学校の案内。中学生向けが対象。小学生向け・中学入試は対象外。",
    "technical_college": "高等専門学校の案内。中学生向けが対象。小学生向け・中学入試は対象外。",
    "university": "大学の案内。高校生向けが対象。",
    "junior_college": "短期大学の案内。高校生向けが対象。",
    "vocational_school": "専門学校の案内。高校生向けが対象。",
}


def stop(_signum, _frame):
    raise Deadline()


def method_result():
    return {"status": "pending", "decisions": [], "requests": [], "seconds": 0}


def prepare(school, result, snapshot, registered, shared):
    cache = Pages(school, registered.get(school["code"], []), snapshot, shared)
    loaded = []
    for url in school["pages"]:
        record = {"url": url, "status": "pending", "candidates": []}
        result["pages"].append(record)
        start = time.monotonic()
        try:
            page, final = cache.load(url)
        except RobotsDenied:
            record["status"] = "robots_denied"
        except (OSError, ValueError):
            record["status"] = "unavailable"
        else:
            days = collect(page)
            record.update(status="complete", candidates=list(days))
            loaded.append((url, final, page.title, days))
        finally:
            record["seconds"] = round(time.monotonic() - start, 3)
    return cache, loaded


def judge(school, url, title, days, model, output):
    for day, occurrences in days.items():
        excerpt = excerpt_for(title, occurrences)
        text = prefix(school, excerpt.text) + question(day)
        request = {"url": url, "date": day, "input_chars": len(text)}
        output["requests"].append(request)
        try:
            name, proposed_start = model.request(text, request)
        except InferenceError as error:
            request["error"] = str(error)
            raw, accepted, start, reasons = None, False, None, ["inference_error"]
        else:
            raw = name is not None
            accepted, start, reasons = verify(name, proposed_start, excerpt, day, school)
        output["decisions"].append({"url": url, "date": day, "raw_event": raw,
                                    "event": accepted, "start": start, "reasons": reasons})


def judge_school(school, result, pages, model, checkpoint):
    output = result["methods"]["E"]
    output["status"] = "running"
    start = time.monotonic()
    try:
        for url, _, title, days in pages:
            judge(school, url, title, days, model, output)
            checkpoint()
        output["status"] = "failed" if any("error" in row for row in output["requests"]) else "complete"
    finally:
        output["seconds"] = round(time.monotonic() - start, 3)


def rule(school, cache, loaded):
    code = school["code"]
    start = time.monotonic()
    output = method_result()
    rows, urls = [], {}
    for url, final, _, _ in loaded:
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
    identities = read(HERE / "school-identities.json")
    schools = []
    seen = set()
    for school in read(path):
        code = school["code"]
        urls = school["pages"]
        if (not SCHOOL_CODE.fullmatch(code) or code[:2] not in SCHOOL_TYPES or code in seen
                or not urls or len(urls) != len(set(urls))
                or not all(absolute_https(url) for url in [school["home"], *urls])):
            raise ValueError("invalid school data")
        seen.add(code)
        schools.append({"code": code, "home": school["home"], "pages": urls,
                        "kind": SCHOOL_TYPES[code[:2]], "audience": AUDIENCES[SCHOOL_TYPES[code[:2]]], **identities[code]})
    return schools


def run_shard(schools, work, model, snapshot, checkpoint):
    urls = Counter(url for school in schools for url in school["pages"])
    shared = {url: None for url, count in urls.items() if count > 1 and snapshot is None}
    registered = registered_sources()
    prepared = {}
    caches = {}
    failed = False
    results = work["schools"]
    for phase in ("fetch", "R", "E"):
        for school in schools:
            code = school["code"]
            result = results[code]
            if result["status"] in ("fetch_failed", "internal_error"):
                continue
            start = time.monotonic()
            try:
                if phase == "fetch":
                    result["status"] = "running"
                    caches[code], prepared[code] = prepare(school, result, snapshot, registered, shared)
                    if not prepared[code]:
                        result["status"] = "fetch_failed"
                elif phase == "R":
                    result["methods"]["R"] = rule(school, caches.pop(code), prepared[code])
                else:
                    judge_school(school, result, prepared.pop(code), model, checkpoint)
                    result["status"] = "complete"
            except Deadline:
                result["status"] = "budget"
                raise
            except Exception:
                failed = True
                result["status"] = "internal_error"
                print(f"{code} の試行中に内部エラーが発生しました。", file=sys.stderr)
            finally:
                result["seconds"] = round(result.get("seconds", 0) + time.monotonic() - start, 3)
                checkpoint()
        if phase == "R":
            caches.clear()
            shared.clear()
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schools", type=Path, required=True)
    parser.add_argument("--set", choices=SET_SIZES)
    parser.add_argument("--shard", required=True, help="zero-based i/n")
    parser.add_argument("--model", choices=MODELS, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--budget-seconds", type=int, default=5 * 60 * 60)
    parser.add_argument("--request-timeout", type=int, default=180)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--snapshot-dir", type=Path, help="local validation with saved HTML")
    args = parser.parse_args()
    try:
        index, total = map(int, args.shard.split("/"))
        if (not 0 <= index < total or not 1 <= args.port <= 65535
                or min(args.budget_seconds, args.request_timeout) <= 0):
            raise ValueError()
        schools = load_schools(args.schools)[index::total]
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("invalid shard, timeout or school data")

    work = {"model": args.model, "shard": args.shard, "schools": {
        school["code"]: {"status": "pending", "pages": [],
                         "methods": {method: method_result() for method in ("R", "E")}}
        for school in schools}}
    if args.set:
        work["set"] = args.set
    args.out.parent.mkdir(parents=True, exist_ok=True)

    def checkpoint():
        write(args.out, work)

    checkpoint()
    started = time.monotonic()
    model = Llama(args.model, args.port, args.request_timeout, started + args.budget_seconds)
    signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, args.budget_seconds)
    try:
        return run_shard(schools, work, model, args.snapshot_dir, checkpoint)
    except Deadline:
        print("実行時間の上限に到達しました。")
        return 0
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        work["seconds"] = round(time.monotonic() - started, 3)
        checkpoint()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print("試行の内部エラー。結果ファイルを確認してください。", file=sys.stderr)
        sys.exit(1)
