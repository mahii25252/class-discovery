"""Revisit the official sources for published events without replacing their dates."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from threading import Lock, Semaphore
from urllib.error import URLError
from urllib.parse import urlsplit

from collector.__main__ import add_display_details, gather, japanese_now
from collector.homepage_registry import is_public_host
from collector.registry import read_json, write_json
from collector.transport import SourceError


def run(catalog, output):
    manifest = read_json(catalog / "events.json", {})
    events_by_school = defaultdict(list)
    for event in manifest["events"]:
        events_by_school[event["school_code"]].append(event)
    directory = read_json(catalog / "schools.json", {})
    homepages = {school["code"]: school.get("official_homepage") for school in directory.get("schools", [])}
    registered = read_json(Path("school-sources.json"), {})
    researched = read_json(catalog / "school-research.json", {})
    today = japanese_now().date()
    gates = defaultdict(lambda: Semaphore(2))
    guard = Lock()

    def inspect(code, events):
        by_url = {source["url"]: source for source in registered.get(code, [])}
        if recent_source := researched.get(code, {}).get("source"):
            by_url.setdefault(recent_source["url"], recent_source)
        for event in events:
            url = event.get("official_url")
            if url and url != event.get("registration_url"):
                by_url.setdefault(url, {"url": url, "kind": "calendar", "weekday_year": True})
        candidates = defaultdict(list)
        fetched = set()
        for url, source in by_url.items():
            parts = urlsplit(url)
            host = parts.hostname
            if source["kind"] != "calendar" or not host or parts.scheme != "https" or not is_public_host(host):
                continue
            with guard:
                gate = gates[host.removeprefix("www.")]
            try:
                with gate:
                    for day, rows in gather([source], today, homepages.get(code)).items():
                        candidates[day].extend(rows)
                fetched.add(url)
            except (URLError, OSError, SourceError):
                continue
        enriched = add_display_details(events, candidates, fetched)
        return {
            event["id"]: {key: event[key] for key in ("activities", "benefits", "fields", "title", "application_windows") if key in event}
            for event in enriched
        }

    additions = {}
    with ThreadPoolExecutor(max_workers=28) as pool:
        jobs = [pool.submit(inspect, code, events) for code, events in events_by_school.items()]
        for index, result in enumerate(as_completed(jobs), 1):
            additions.update(result.result())
            if index % 40 == 0:
                write_json(output, additions)
                print(f"{index}/{len(jobs)} school sites", flush=True)
    write_json(output, additions)
    print(dict(Counter(k for item in additions.values() for k in item)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.catalog, args.output)
