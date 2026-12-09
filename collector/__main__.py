"""Refresh school event data and generate JSON for a static site."""

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .community_review import MAX_PER_RUN, assess_activity_rechecks, assess_pending
from .discovery import anchored_school_site, clean_url, school_branch, unscoped_group_site
from .event_details import event_metadata, supported_tags
from .programs import attach_linked_programs
from .registry import load_sources, read_json, refresh_roster, write_json
from .sources import EVENT, UNRELATED, collect_page, read_html
from .transport import Sarashina, SourceError

JAPAN = ZoneInfo("Asia/Tokyo")
SHARDS = 12
EXTRACTOR_REVISION = 3
FRESH_FOR_HOURS = 36
ARCHIVE_DAYS = 365
DEFAULT_TITLE = {"high_school": "オープンスクール", "secondary_school": "オープンスクール"}
EVENT_DATE_LABEL = re.compile(r"開催(?:日|日時)|実施(?:日|日時)")
DEFAULT_EVENT_CONTEXT = "公式のオープンキャンパス・学校見学案内"
RECHECK_BLOCKERS = {
    "sarashina_http_401", "sarashina_http_403", "sarashina_http_429", "sarashina_vpn_unreachable",
}
DEFAULT_SOURCE_FILE = Path(__file__).parents[1] / "school-sources.json"


def japanese_now():
    return datetime.now(JAPAN)


def timestamp(now):
    return now.isoformat(timespec="seconds")


def short_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def shard_for(code):
    return int(short_hash(code)[:8], 16) % SHARDS


def gather(sources, today, homepage=None):
    all_candidates = []
    pages = []
    for source in sources:
        try:
            calendar = source["kind"] == "calendar"
            scope = homepage if homepage and school_branch(homepage) else source["url"]
            if calendar and (unscoped_group_site(source["url"]) or (
                school_branch(scope) and not anchored_school_site(scope, source["url"])
            )):
                raise SourceError("school_branch_mismatch")
            page, final = read_html(source)
            if calendar:
                if unscoped_group_site(final) or (school_branch(scope) and not anchored_school_site(scope, final)):
                    raise SourceError("school_branch_mismatch")
                pages.append((final, page))
            all_candidates.extend(collect_page(page, source, source["url"], today))
        except (URLError, TimeoutError, SourceError):
            if not source.get("optional"):
                raise
    if not all_candidates:
        raise SourceError("no_readable_events")
    attach_linked_programs(pages, all_candidates, today, homepage, enable_ocr=True)
    by_day = defaultdict(list)
    candidates_by_hash = {
        short_hash({key: value for key, value in item.items() if key != "details"}): item
        for item in all_candidates
    }
    for signature, item in sorted(candidates_by_hash.items()):
        by_day[item["date"]].append({**item, "id": signature[:20]})
    if len(candidates_by_hash) > 350:
        raise SourceError("candidate_limit_exceeded")
    return by_day


def model_selection(school, candidates, model):
    decisions = {}
    lookup = {item["id"]: item for item in candidates}
    for offset in range(0, len(candidates), 30):
        chunk = candidates[offset:offset + 30]
        allowed = {item["id"] for item in chunk}
        output = model.extract(school, chunk)
        if not isinstance(output, list):
            raise SourceError("invalid_model_events")
        for item in output:
            if not isinstance(item, dict) or item.get("id") not in allowed or item["id"] in decisions:
                raise SourceError("invalid_model_candidate")
            original = lookup[item["id"]]
            title = item.get("title")
            indexes = item.get("deadline_indexes")
            if not isinstance(title, str) or not isinstance(indexes, list):
                raise SourceError("invalid_model_fields")
            if any(type(i) is not int or not 0 <= i < len(original["deadline_options"]) for i in indexes):
                raise SourceError("invalid_model_deadline")
            decisions[item["id"]] = {
                "title": title if 0 < len(title) <= 90 and title in original["evidence"] else "",
                "windows": [original["deadline_options"][i] for i in dict.fromkeys(indexes)],
            }
    return decisions


def official_text_selection(candidates):
    decisions = {}
    for item in candidates:
        evidence = item["evidence"]
        direct_label = EVENT.search(evidence)
        context = item["context"]
        named_section = context != DEFAULT_EVENT_CONTEXT and EVENT.search(context)
        linked_detail = item.get("details", {}).get("detail_url")
        evident_date = (
            EVENT_DATE_LABEL.search(evidence) or item["time"] or item.get("reception_time") or item.get("date_heading")
        )
        if not item["form"] and (
            UNRELATED.search(evidence) or not (direct_label or (named_section and evident_date) or linked_detail)
        ):
            continue
        windows = item["deadline_options"]
        title = item.get("source_title") or (direct_label.group() if direct_label else "")
        decisions[item["id"]] = {"title": title, "windows": windows}
    return decisions


def session_groups(items):
    groups = []
    # Attach date-only records only where the known time and venue give a unique match.
    for item in sorted(items, key=lambda x: (x["start"] is None, x["venue"] is None)):
        matches = [
            group for group in groups
            if all(not item[k] or not group[0][k] or item[k] == group[0][k] for k in ("start", "venue"))
        ]
        if len(matches) == 1:
            matches[0].append(item)
        elif not matches:
            groups.append([item])
    return groups


def session_status(items, require_form):
    claims = {item["status"] for item in items}
    if "open" in claims and claims.intersection({"closed", "cancelled"}):
        return "needs_review"
    if "cancelled" in claims:
        return "cancelled"
    if "closed" in claims:
        return "closed"
    if any(item["form"] for item in items):
        return "open"
    if require_form:
        return "needs_review"
    return "open" if "open" in claims else "scheduled"


def application_windows(options):
    records = []
    for option in options:
        record = {key: value for key, value in option.items() if key != "evidence"}
        if record not in records:
            records.append(record)
    for start in [item for item in records if item["condition"] == "opening_only"]:
        matches = [
            item for item in records if item["label"] == start["label"] and item["url"] == start["url"]
            and item.get("deadline") and not item.get("opens_at") and start["opens_at"] <= item["deadline"]
        ]
        if len(matches) == 1 and sum(
            item["condition"] == "opening_only" and item["label"] == start["label"] and item["url"] == start["url"]
            for item in records
        ) == 1:
            matches[0]["opens_at"] = start["opens_at"]
            records.remove(start)
    return sorted(records, key=lambda item: (item.get("opens_at", ""), item["deadline"] or ""))


def unique_source_title(rows):
    titles = {row["source_title"] for row in rows if row.get("source_title")}
    if not titles:
        titles = {row["details"]["detail_title"] for row in rows if row.get("details", {}).get("detail_title")}
    return next(iter(titles)) if len(titles) == 1 else ""


def event_records(school, by_day, decisions, today, require_form):
    records = []
    for day, candidates in sorted(by_day.items()):
        if day < today.isoformat():
            continue
        for items in session_groups(candidates):
            accepted = [item for item in items if item["id"] in decisions or item["form"]]
            if not accepted:
                continue
            status = session_status(items, require_form)
            selections = [decisions[item["id"]] for item in accepted if item["id"] in decisions]
            windows = application_windows(window for choice in selections for window in choice["windows"])
            venue = next((item["venue"] for item in items if item["venue"]), None)
            start = items[0]["start"]
            title = unique_source_title(accepted) or next((choice["title"] for choice in selections if choice["title"]), "")
            links = [item["url"] for item in items if not item["form"]]
            forms = [item["url"] for item in items if item["form"]]
            verified_urls = {item["url"] for item in accepted}
            corroborating = [
                item for item in items if item not in accepted and item.get("reception_time")
                and item["url"] in verified_urls
            ]
            matching_sources = [*accepted, *corroborating]
            time_fields = {}
            for field in ("reception_time", "form_time"):
                values = {item[field] for item in matching_sources if item.get(field)}
                if len(values) == 1:
                    time_fields[field] = values.pop()
            confirmed_times = {item["time"] for item in accepted if item["time"]}
            ranges = {time for time in confirmed_times if "〜" in time}
            event_time = next(iter(ranges)) if len(ranges) == 1 else start if confirmed_times else None
            records.append({
                "id": short_hash([school["code"], day, start, venue])[:20],
                "school_code": school["code"],
                "date": day,
                "time": event_time,
                **time_fields,
                "venue": venue,
                "title": title or DEFAULT_TITLE.get(school["kind"], "オープンキャンパス"),
                **event_metadata(matching_sources, title),
                "status": status,
                "official_url": (links or forms)[0],
                "registration_url": forms[0] if forms else None,
                "source_urls": list(dict.fromkeys([*links, *forms, *detail_urls(matching_sources)])),
                "application_windows": windows,
            })
    return records


def add_display_details(events, candidates, fetched_urls=None):
    enriched = []
    for event in events:
        urls = set(event.get("source_urls") or [event.get("official_url")])
        if fetched_urls is not None and not urls.intersection(fetched_urls):
            enriched.append(event)
            continue
        rows = [row for row in candidates.get(event["date"], []) if row["url"] in urls]
        start = (event.get("time") or event.get("form_time") or "").split("〜", 1)[0]
        starts = {row["start"] for row in rows if row["start"]}
        matched = [row for row in rows if row["start"] == start] if start else []
        if start in starts and len(starts) == 1:
            matched.extend(row for row in rows if not row["start"])
        if not matched and (not start and len(starts) <= 1 or start and not starts):
            matched = rows
        result = {key: value for key, value in event.items()
                  if key not in {"activities", "ocr_activities", "detail_url", "benefits", "fields"}}
        title = unique_source_title(matched)
        if title and (not event["title"] or EVENT.fullmatch(event["title"])):
            result["title"] = title
        if linked := detail_urls(matched):
            result["source_urls"] = list(dict.fromkeys([*result.get("source_urls", []), *linked]))
        windows = [option for row in matched for option in row.get("deadline_options", ())
                   if option.get("opens_at") or option.get("deadline")]
        if windows:
            saved = event.get("application_windows", [])
            # Enrich a previously published deadline when the source confirms the same endpoint.
            opened_keys = {(item["deadline"], item["label"], item["url"]) for item in windows if item.get("opens_at")}
            prior = [item for item in saved
                     if (item["deadline"], item["label"], item["url"]) not in opened_keys]
            result["application_windows"] = application_windows([*prior, *windows])
        enriched.append({**result, **event_metadata(matched, result["title"])})
    return enriched


def detail_urls(rows):
    return [row["details"]["detail_url"] for row in rows if row.get("details", {}).get("detail_url")]


def error_code(error):
    if isinstance(error, HTTPError):
        return f"http_{error.code}"
    if isinstance(error, URLError):
        return "network_error"
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, SourceError):
        return str(error)
    return "invalid_response"


def collect_school(school, sources, previous, model, today, now, homepage=None, force_model=False):
    checked_at = timestamp(now)
    model_checked = False
    retained_recheck = {key: previous[key] for key in ("sarashina_recheck",) if key in previous}
    try:
        candidates = gather(sources, today, homepage)
        fingerprint_candidates = {
            day: [{**{key: value for key, value in item.items() if key != "details"},
                   **({"linked_source": url} if (url := item.get("details", {}).get("detail_url")) else {})}
                  for item in items] for day, items in candidates.items()
        }
        signature = short_hash([EXTRACTOR_REVISION, fingerprint_candidates])
        if not force_model and previous.get("fingerprint") == signature and (
            model is None or previous.get("extraction_method") != "official_text"
        ):
            events = add_display_details(previous.get("events", []), candidates)
            return {**previous, "checked_at": checked_at, "attempted_at": checked_at,
                    "error": None, "events": events}, "unchanged"
        relevant = [item for day, items in candidates.items() if day >= today.isoformat() for item in items]
        method = "sarashina" if model is not None and relevant else "official_text"
        model_error = None
        try:
            decisions = model_selection(school, relevant, model) if method == "sarashina" else {}
            model_checked = method == "sarashina"
        except SourceError as error:
            if str(error) not in {"sarashina_http_403", "sarashina_vpn_unreachable"}:
                raise
            method = "official_text"
            model_error = str(error)
        if method == "official_text":
            decisions = official_text_selection(relevant)
        require_form = any(source["kind"] == "form" for source in sources)
        records = event_records(school, candidates, decisions, today, require_form)
        ambiguous = bool(relevant and not records)
        if ambiguous:
            raise SourceError(model_error or "review_no_accepted_events")
        if method == "official_text":
            for record in records:
                if not record["registration_url"] and record["status"] == "open":
                    record["status"] = "needs_review"
        return {
            "fingerprint": signature,
            "checked_at": checked_at,
            "attempted_at": checked_at,
            "error": None,
            "extraction_method": method,
            **retained_recheck,
            **({"model_checked_now": model_checked} if force_model else {}),
            "model_error": model_error,
            "events": records,
        }, "updated"
    except (URLError, TimeoutError, ValueError, TypeError, KeyError, IndexError) as error:
        return {**previous, "attempted_at": checked_at, "error": error_code(error),
                **({"model_checked_now": model_checked} if force_model else {})}, "failed"


def published_status(event, record, now):
    age = now - datetime.fromisoformat(record["checked_at"])
    stale = age > timedelta(hours=FRESH_FOR_HOURS) or bool(record.get("error"))
    status = event["status"]
    windows = event["application_windows"]
    if status == "open" and stale:
        status = "needs_review"
    opening = now.strftime("%Y-%m-%d %H:%M")
    if status == "open" and windows and all(
        item.get("opens_at") and item["opens_at"] > opening for item in windows
    ):
        status = "scheduled"
    if status in {"open", "scheduled"} and windows and all(item["deadline"] for item in windows):
        deadlines = [item["deadline"].split() for item in windows]
        due_day, due_time = max((entry[0], entry[1] if len(entry) > 1 else "24:00") for entry in deadlines)
        current_day = now.date().isoformat()
        if due_day < current_day or (due_day == current_day and due_time and due_time <= now.strftime("%H:%M")):
            status = "closed"
    return {**event, "status": status, "stale": stale, "checked_at": record["checked_at"]}


def archived_events(previous, current, today):
    earliest = (today - timedelta(days=ARCHIVE_DAYS)).isoformat()
    today = today.isoformat()
    by_id = {}
    for event in (*previous, *current):
        if earliest <= event["date"] < today:
            latest = by_id.get(event["id"])
            if latest and latest.get("checked_at", "") >= event.get("checked_at", ""):
                continue
            by_id[event["id"]] = {**event, "registration_url": None}
    return sorted(by_id.values(), key=lambda e: e["date"], reverse=True)


def publish(root, roster, source_map, states, now, homepages, review_model=None):
    research = read_json(root / "school-research.json", {})
    current_day = now.date().isoformat()
    schools = []
    events = []
    homepage_count = 0
    found_past = []
    for school in roster["schools"]:
        code = school["code"]
        registered = source_map.get(code)
        record = states.get(code, {}) if registered else {}
        checked = record.get("checked_at")
        homepage = homepages.get(code)
        homepage_fields = {}
        if homepage:
            homepage_count += 1
            homepage_fields = {"official_homepage": homepage["url"], "homepage_source_url": homepage["directory_url"]}
            if homepage.get("license"):
                homepage_fields["homepage_license"] = homepage["license"]
        schools.append({
            **school, **homepage_fields, "sources_registered": bool(registered),
            **({"research_status": research[code]["result"]} if code in research else {}),
            "last_checked_at": checked, "last_attempted_at": record.get("attempted_at"),
            "collection_status": "review" if record.get("error") else "checked" if checked else "pending" if registered else "source_needed",
            "source_urls": [source["url"] for source in registered or []],
        })
        if checked:
            for event in record.get("events", []):
                published = published_status(event, record, now)
                (events if event["date"] >= current_day else found_past).append(published)
    attributions = []
    if any(school.get("homepage_license") == "CC BY-SA 4.0" for school in schools):
        attributions.append({
            "name": "Manabi Map（まなびマップ）", "url": "https://high-school.manabi-map.app",
            "license": "CC BY-SA 4.0", "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
        })
    write_json(root / "schools.json", {
        "generated_at": timestamp(now), "homepage_attributions": attributions, "schools": schools,
    })
    previous = read_json(root / "events.json", {})
    past_events = archived_events(
        previous.get("past_events", []), previous.get("events", []) + found_past, now.date(),
    )
    assessments = previous.get("review_assessments", {})
    activity_rechecks = previous.get("activity_rechecks", {})
    activity_recheck_cursor = previous.get("activity_recheck_cursor")
    if review_model is not None:
        activity_rechecks, activity_recheck_cursor, activity_count = assess_activity_rechecks(
            [*events, *past_events], activity_rechecks, review_model, now, homepages, activity_recheck_cursor,
        )
        assessments = assess_pending(events, assessments, review_model, now, homepages, limit=MAX_PER_RUN - activity_count)
    write_json(root / "events.json", {
        "generated_at": timestamp(now),
        "past_events": past_events,
        **({"review_assessments": assessments} if assessments else {}),
        **({"activity_rechecks": activity_rechecks} if activity_rechecks else {}),
        **({"activity_recheck_cursor": activity_recheck_cursor} if activity_recheck_cursor else {}),
        "supported_tags": {event_id: sorted(fields) for event_id, fields in supported_tags(events, now.date()).items()},
        "events": sorted(events, key=lambda e: (e["date"], e["school_code"], e["time"] or "", e["id"])),
    })
    stats = Counter(school["collection_status"] for school in schools)
    manifest = {
        "schema_version": 1, "generated_at": timestamp(now),
        "school_count": len(schools), "homepage_count": homepage_count,
        "event_count": len(events), "past_event_count": len(past_events), "coverage": dict(stats),
        "roster_source_as_of": roster["source_as_of"], "roster_source_urls": roster["source_urls"],
    }
    if research:
        manifest["research"] = dict(Counter(row["result"] for row in research.values()))
    write_json(root / "index.json", manifest)
    (root / ".nojekyll").touch()
    return manifest


def verified_recheck_sources(research, homepages):
    candidates = {}
    for code, result in research.items():
        home = homepages.get(code, {}).get("url")
        url = result.get("url")
        if result.get("result") != "verified" or not home or not url:
            continue
        official_home = clean_url(home, home)
        official_candidate = clean_url(home, url)
        if official_home and official_candidate and anchored_school_site(official_home, official_candidate):
            candidates[code] = [{"kind": "calendar", "url": official_candidate, "weekday_year": True}]
    return candidates


def execute(args, now):
    root = args.data_dir
    today = now.date()
    roster_path = root / "registry.json"
    roster = read_json(roster_path, None)
    if args.roster_file or args.refresh_roster or not roster:
        roster = refresh_roster(today, args.roster_file)
        write_json(roster_path, roster)
    schools = roster["schools"]
    registered = load_sources(args.sources, schools)
    source_map = dict(registered)
    research = read_json(root / "school-research.json", {})
    homepages = {
        **{code: row["homepage"] for code, row in research.items() if row.get("homepage")},
        **read_json(args.manabi_homepages, {}),
        **read_json(args.homepages, {}),
    }
    known_codes = {school["code"] for school in schools}
    for code, result in research.items():
        if code in known_codes and code not in source_map and result.get("source"):
            source = result["source"]
            parsed = urlsplit(source["url"])
            if source["kind"] == "calendar" and parsed.scheme == "https" and parsed.hostname and not (
                parsed.username or parsed.password or parsed.fragment or parsed.port not in (None, 443)
            ):
                source_map[code] = [source]
    recheck = args.sarashina_recheck
    scan_sources = {**verified_recheck_sources(research, homepages), **source_map} if recheck else source_map
    selected = [school for school in schools if school["code"] in scan_sources and (
        school["code"] in args.school if args.school else shard_for(school["code"]) == args.shard
    )]
    if args.school and set(args.school) != {school["code"] for school in selected}:
        raise ValueError("指定校の公式URLが登録されていません")
    state_dir = root / "state"
    paths = [state_dir / f"{index:02}.json" for index in range(SHARDS)]
    state_by_shard = [read_json(path, {}) for path in paths]
    states = {code: result for shard in state_by_shard for code, result in shard.items()}
    if args.retry_failed:
        selected = [school for school in selected if states.get(school["code"], {}).get("error")]
    targets = selected
    if recheck:
        selected = [school for school in targets
                    if states.get(school["code"], {}).get("sarashina_recheck", {}).get("id") != recheck]
    counts = Counter()
    model = None
    research_changed = False
    blocker = None
    if not args.roster_only and selected:
        key = os.environ.get("SARASHINA_API_KEY")
        if not key and not args.source_only:
            raise ValueError("SARASHINA_API_KEY を設定してください")
        model = Sarashina(key) if key and not args.source_only else None
        selected.sort(key=lambda school: (
            school["code"] not in source_map, states.get(school["code"], {}).get("attempted_at", ""),
        ))
        cutoff = time.monotonic() + args.budget_seconds
        touched = set()
        for school in selected:
            if time.monotonic() >= cutoff:
                counts["deferred"] = len(selected) - sum(counts.values())
                break
            code = school["code"]
            shard = shard_for(code)
            started = time.monotonic()
            extractor = model if recheck or code in registered else None
            result, kind = collect_school(
                school, scan_sources[code], states.get(code, {}), extractor, today, japanese_now(),
                homepages.get(code, {}).get("url"), force_model=bool(recheck),
            )
            if recheck:
                problem = result.get("error") or result.get("model_error")
                if problem in RECHECK_BLOCKERS:
                    blocker = problem
                    break
                result["sarashina_recheck"] = {
                    "id": recheck, "used_model": result.pop("model_checked_now", False),
                    "result": problem or ("no_candidates" if not result.get("events") else kind),
                }
                if code not in source_map and kind == "updated" and result["sarashina_recheck"]["used_model"]:
                    source_map[code] = scan_sources[code]
                    research[code] = {**research[code], "source": scan_sources[code][0], "collection": kind}
                    research_changed = True
            states[code] = state_by_shard[shard][code] = result
            touched.add(shard)
            counts[kind] += 1
            print(json.dumps({
                "school_code": code, "result": kind, "events": len(result.get("events", [])),
                "ocr_events": sum(bool(event.get("ocr_activities")) for event in result.get("events", [])),
                "reason": result.get("error"), "method": result.get("extraction_method"),
                "model_error": result.get("model_error"), "seconds": round(time.monotonic() - started, 2),
            }), flush=True)
        for shard in touched:
            write_json(paths[shard], state_by_shard[shard])
    if research_changed:
        write_json(root / "school-research.json", research)
    manifest = publish(root, roster, source_map, states, japanese_now(), homepages, review_model=None if recheck else model)
    if recheck:
        attempts = [states.get(school["code"], {}).get("sarashina_recheck", {}) for school in targets]
        batch = [a for a in attempts if a.get("id") == recheck]
        print(json.dumps({
            "sarashina_recheck": recheck, "shard": args.shard, "eligible": len(targets),
            "attempted": len(batch), "used_model": sum(a["used_model"] for a in batch),
            "pending": len(targets) - len(batch), "blocker": blocker,
            "results": Counter(a["result"] for a in batch),
        }, ensure_ascii=False), flush=True)
        if blocker:
            return False
    print(json.dumps({"shard": args.shard, "results": counts, **manifest}, ensure_ascii=False), flush=True)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--sources", type=Path, default=DEFAULT_SOURCE_FILE)
    parser.add_argument("--homepages", type=Path, default=DEFAULT_SOURCE_FILE.with_name("school-homepages.json"))
    parser.add_argument("--manabi-homepages", type=Path, default=DEFAULT_SOURCE_FILE.with_name("school-homepages-manabi.json"))
    parser.add_argument("--shard", type=int, choices=range(SHARDS), default=0)
    parser.add_argument("--school", action="append", default=[])
    parser.add_argument("--roster-file", action="append", type=Path, default=[])
    parser.add_argument("--refresh-roster", action="store_true")
    parser.add_argument("--roster-only", action="store_true")
    parser.add_argument("--source-only", action="store_true", help="read clear official notices without a model")
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--sarashina-recheck", help="recheck identifier shared by every continuation run")
    parser.add_argument("--budget-seconds", type=int, default=6_500)
    args = parser.parse_args()
    if args.sarashina_recheck and (
        not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", args.sarashina_recheck)
        or args.roster_only or args.source_only or args.retry_failed
    ):
        parser.error("Sarashina 再調査は、専用の再調査IDと通常の収集設定で実行してください")
    if args.budget_seconds <= 0:
        parser.error("--budget-seconds は正の整数を指定してください")
    args.data_dir.mkdir(parents=True, exist_ok=True)
    lock_path = args.data_dir / ".collector.lock"
    try:
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not execute(args, japanese_now()):
                sys.exit(75)
    except (OSError, ValueError, TypeError, KeyError) as error:
        message = str(error) if isinstance(error, ValueError) and not isinstance(error, SourceError) else error_code(error)
        sys.exit(f"収集処理を終了しました ({message})")


if __name__ == "__main__":
    main()
