"""Judge queued school dates without changing the public catalog."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.date_judge.candidates import TrialHTML, collect, excerpt_for
from collector.date_judge.inference import Deadline, InferenceError, Llama, prompt_for, question
from collector.date_judge.school_names import build_index, read_index
from collector.date_judge.verification import verify
from collector.reviewed import ReviewedRequests, load_reviewed
from collector.registry import read_json, write_json
from collector.sources import read_html

JAPAN = timezone(timedelta(hours=9))
MODEL = "unsloth/gemma-4-26B-A4B-it:UD-Q3_K_M"
DEFAULT_SHORT_NAMES = Path(__file__).parents[1] / "collector" / "date_judge" / "school-short-names.json"


def _now():
    return datetime.now(JAPAN).replace(microsecond=0)


def _context_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _questions(catalog):
    result = {}
    for path in sorted((catalog / "state").glob("*.json")):
        data = read_json(path, {})
        if not isinstance(data, dict):
            continue
        for code, state in data.items():
            # Shared files such as robots.json sit beside the per-school shards.
            if not isinstance(state, dict) or not isinstance(state.get("reviewed_collection"), dict):
                continue
            for item in state["reviewed_collection"].get("questions", ()):
                if isinstance(item, dict) and isinstance(item.get("url"), str) and isinstance(item.get("date"), str):
                    result.setdefault((code, item["url"], item["date"]), item)
    return result


def _decision_index(items):
    return {(item.get("code"), item.get("url"), item.get("date")): item
            for item in items if isinstance(item, dict)}


def _read_decisions(path):
    data = read_json(path, [])
    if not isinstance(data, list):
        raise ValueError("decisions.json must be an array")
    return data


def _replace_decision(items, value):
    key = (value["code"], value["url"], value["date"])
    return [item for item in items if (item.get("code"), item.get("url"), item.get("date")) != key] + [value]


def _question_order(item):
    return (item.get("found_at", ""), item.get("code", ""), item.get("url", ""), item.get("date", ""))


def judge(catalog, reviewed_file, output, *, model=MODEL, port=8080, budget_seconds=18000,
          now=None, llama=None, aliases=(), short_names=DEFAULT_SHORT_NAMES):
    """Process as many queued questions as fit, returning numeric-only telemetry."""
    now = now or _now()
    baseline, through = now.date(), now.date() + timedelta(days=365)
    roster = {school["code"]: school for school in read_json(catalog / "registry.json", {}).get("schools", ())}
    if not aliases:
        aliases = read_index(short_names)
    if not aliases:
        aliases = tuple((name, frozenset(codes)) for name, codes in build_index(roster.values()).items())
    snapshots = load_reviewed(reviewed_file)
    queued = _questions(catalog)
    decisions = _read_decisions(output)
    by_key = _decision_index(decisions)
    client = llama or Llama(model, port, timeout=120, deadline=time.monotonic() + budget_seconds)
    deadline = time.monotonic() + budget_seconds
    stats = Counter(questions=len(queued))
    pages = {}
    occurrences = {}

    for (code, url, day), item in sorted(queued.items(), key=lambda pair: _question_order({**pair[1], "code": pair[0][0]})):
        if time.monotonic() >= deadline:
            stats["deferred"] += 1
            continue
        school, snapshot = roster.get(code), snapshots.get(code)
        if not school or not snapshot or url not in snapshot["pages"]:
            stats["unavailable"] += 1
            continue
        page_key = (code, url)
        if page_key not in pages:
            try:
                requests = ReviewedRequests(snapshot["home"], snapshot["pages"])
                pages[page_key] = read_html({"kind": "calendar", "url": url}, fetch=requests.fetch,
                                            parser_factory=TrialHTML)[0]
            except (OSError, ValueError):
                pages[page_key] = None
        page = pages[page_key]
        if page is None:
            stats["unavailable"] += 1
            continue
        if page_key not in occurrences:
            occurrences[page_key] = collect(page, baseline, through)
        evidence = occurrences[page_key].get(day)
        if not evidence:
            stats["date_missing"] += 1
            continue
        title = getattr(page, "title", "") or school.get("name", "")
        excerpt = excerpt_for(title, evidence)
        context_hash = _context_hash(excerpt.text)
        old = by_key.get((code, url, day))
        if old and old.get("context_hash") == context_hash:
            stats["already_judged"] += 1
            continue
        telemetry = {}
        try:
            name, start = client.request(prompt_for(school, excerpt.text, baseline, through) + "\n" + question(day), telemetry)
            accepted, checked_start, reasons = verify(name, start, excerpt, day, school, aliases)
            decision = "accepted" if accepted else "rejected"
            record = {"code": code, "url": url, "date": day, "decision": decision,
                      "reasons": reasons, "model": model, "judged_at": now.isoformat(),
                      "context_hash": context_hash}
            if accepted:
                record["name"] = " ".join(name.split())[:80]
                record["start"] = checked_start
            stats[decision] += 1
        except Deadline:
            stats["deferred"] += 1
            continue
        except InferenceError:
            stats["inference_error"] += 1
            stats["seconds"] += telemetry.get("seconds", 0)
            continue
        decisions = _replace_decision(decisions, record)
        by_key[(code, url, day)] = record
        stats["seconds"] += telemetry.get("seconds", 0)

    decisions.sort(key=lambda item: (item.get("code", ""), item.get("date", ""), item.get("url", "")))
    write_json(output, decisions)
    stats["average_seconds"] = round(stats["seconds"] / max(1, stats["accepted"] + stats["rejected"]), 3)
    stats.pop("seconds", None)
    return dict(stats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--reviewed-sessions", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--budget-seconds", type=int, default=18000)
    parser.add_argument("--short-names", type=Path, default=DEFAULT_SHORT_NAMES)
    args = parser.parse_args()
    if args.budget_seconds <= 0:
        parser.error("--budget-seconds must be positive")
    summary = judge(args.catalog, args.reviewed_sessions, args.output, model=args.model,
                    port=args.port, budget_seconds=args.budget_seconds, short_names=args.short_names)
    print(json.dumps(summary, sort_keys=True, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
