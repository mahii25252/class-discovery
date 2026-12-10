"""Refresh school event data and generate JSON for a static site."""

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta
import fcntl
import json
import os
import re
import signal
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from .discovery import anchored_school_site, clean_url, school_branch, unscoped_group_site
from .event_details import FIELD_TERMS, event_metadata, fields_for, short_public_text, supported_tags
from .event_records import (
    JAPAN, application_windows, detail_urls, event_records, published_status, short_hash, timestamp,
    unique_source_title,
)
from .programs import attach_linked_programs
from .registry import load_sources, read_json, refresh_roster, write_json
from .reviewed import (
    DEFAULT_REVIEWED_FILE, collect_reviewed, load_reviewed, publish_reviewed, reviewed_state, start_time,
)
from .schedule import review_schedule
from .schedule_html import bind_schedule_evidence, structured_candidates
from .sources import EVENT, UNRELATED, collect_page, read_html
from .transport import PUBLIC_POLICIES, RobotsDenied, SourceError
from .verified import (
    SchoolRequests, fetch_candidates, rule_records, verified_priority, verified_publication, verified_recheck_sources,
)

SHARDS = 12
MAX_BUDGET_SECONDS = 6_450
QUIET_RECHECK_DAYS = 7
EXTRACTOR_REVISION = 3
NON_IDENTITY_FIELDS = {"details", "headings", "schedule_proof", "schedule_campus", "schedule_online",
                       "schedule_reject", "schedule_junior_audience", "schedule_school_level",
                       "schedule_partner_location"}
ARCHIVE_DAYS = 365
EVENT_DATE_LABEL = re.compile(r"開催(?:日|日時)|実施(?:日|日時)")
DEFAULT_EVENT_CONTEXT = "公式のオープンキャンパス・学校見学案内"
DEFAULT_SOURCE_FILE = Path(__file__).parents[1] / "school-sources.json"
DEFAULT_SCHOOL_FIELDS = DEFAULT_SOURCE_FILE.with_name("school-fields.json")


def japanese_now():
    return datetime.now(JAPAN)


class CollectionBudgetExceeded(Exception):
    pass


@contextmanager
def before_cutoff(cutoff):
    def stop_collection(*_):
        raise CollectionBudgetExceeded

    remaining = cutoff - time.monotonic()
    if remaining <= 0:
        raise CollectionBudgetExceeded
    handler = signal.signal(signal.SIGALRM, stop_collection)
    try:
        signal.setitimer(signal.ITIMER_REAL, remaining)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, handler)


def shard_for(code):
    return int(short_hash(code)[:8], 16) % SHARDS


class GatheredSchedule(defaultdict):
    def __init__(self):
        super().__init__(list)
        self.structured = []


def gather(sources, today, homepage=None):
    all_candidates = []
    pages = []
    denied = None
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
            rows = collect_page(page, source, source["url"], today)
            all_candidates.extend(bind_schedule_evidence(rows, page) if calendar else rows)
        except RobotsDenied as error:
            denied = error
        except SourceError as error:
            if not source.get("optional") and not (calendar and str(error) == "no_readable_events"):
                raise
        except (URLError, TimeoutError):
            if not source.get("optional"):
                raise
    by_day = GatheredSchedule()
    for url, page in pages:
        by_day.structured.extend(bind_schedule_evidence(
            structured_candidates(page, url, today), page))
    if not all_candidates and not by_day.structured:
        raise denied or SourceError("no_readable_events")
    listed_days = {row["date"] for row in all_candidates if not row["form"]}

    def read_linked_schedule(page, _source, url):
        rows = [row for row in structured_candidates(page, url, today)
                if row["start"] and row["date"] in listed_days]
        by_day.structured.extend(bind_schedule_evidence(rows, page))

    attach_linked_programs(pages, all_candidates, today, homepage, enable_ocr=True, on_page=read_linked_schedule)
    candidates_by_hash = {}
    for item in all_candidates:
        signature = short_hash({k: v for k, v in item.items() if k not in NON_IDENTITY_FIELDS})
        if previous := candidates_by_hash.get(signature):
            item["schedule_proof"] = previous["schedule_proof"] + item["schedule_proof"]
        candidates_by_hash[signature] = item
    for signature, item in sorted(candidates_by_hash.items()):
        by_day[item["date"]].append({**item, "id": signature[:20]})
    if len(candidates_by_hash) > 350:
        raise SourceError("candidate_limit_exceeded")
    return by_day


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


def rejection_key(item):
    return short_hash([item.get(key) for key in ("url", "date", "start", "venue", "form", "evidence", "headings")])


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


def add_rule_records(existing, extra):
    combined = list(existing)
    for event in extra:
        related = [item for item in existing if item["date"] == event["date"]
                   and set(item["source_urls"]).intersection(event["source_urls"])
                   and (not item["venue"] or not event["venue"] or item["venue"] == event["venue"])]
        start = (event["time"] or "").split("〜")[0]
        matched = next((item for item in related if
                        (item["time"] or item.get("form_time") or "").split("〜")[0] == start), None)
        blank = next((item for item in related if not item["time"] and not item.get("form_time")), None)
        if matched:
            continue
        if blank and start and blank in combined:
            combined.remove(blank)
            combined.append({**blank, "time": event["time"], "venue": event["venue"] or blank["venue"]})
        elif start or not related:
            combined.append(event)
    return combined


def review_school_schedule(school, events, candidates, today, *, allow_new=True, blocked=(), strict=False):
    structured = getattr(candidates, "structured", ())
    address = school.get("address", "")
    reviewed = review_schedule(events, candidates, school["kind"], address)
    if allow_new and structured:
        allowed = [row for row in structured if rejection_key(row) not in blocked and not any(
            rejection_key(other) in blocked and row["url"] == other["url"]
            and (not row["start"] or not other["start"] or row["start"] == other["start"])
            for other in candidates.get(row["date"], ())
        )]
        approved, decisions, _ = rule_records(school, allowed)
        extra = event_records(school, approved, decisions, today, False)
        split = {(day, row["url"]) for day, rows in approved.items() for row in rows if row.get("schedule_split")}
        if split:
            recorded = {(event["date"], event["official_url"], event["time"]) for event in extra}
            reviewed["events"] = [event for event in reviewed["events"] if (
                (event["date"], event.get("official_url")) not in split
                or (event["date"], event.get("official_url"), event["time"]) in recorded
            )]
        for event in extra:
            if event["status"] == "open":
                event["status"] = "needs_review"
        reviewed["events"] = add_rule_records(reviewed["events"], extra)
    if strict:
        rows = [row for day in candidates.values() for row in day]
        approved, _, _ = rule_records(school, [row for row in (*rows, *structured)
                                                 if rejection_key(row) not in blocked])
        reviewed["events"] = [
            event for event in reviewed["events"] if event["date"] < today.isoformat() or any(
                row["url"] in event["source_urls"]
                and (row["start"] or "") == start_time(event)
                and (not row["venue"] or not event["venue"] or row["venue"] == event["venue"])
                for row in approved[event["date"]]
            )
        ]
    return reviewed


def collect_school(school, sources, previous, today, now, homepage=None, *, strict=False):
    checked_at = timestamp(now)
    candidates = {}
    # Keep the exclusions and sessions accepted by earlier reviews in saved state.
    memory = {key: previous[key] for key in ("model_rejections", "pending_model_rejections") if key in previous}
    rejected = set(memory.get("model_rejections", ()))
    pending = set(memory.get("pending_model_rejections", ()))
    blocked_review = rejected | pending
    saved = previous.get("events", [])
    published = {event["id"] for event in saved if event.get("date", "") >= today.isoformat()}
    keep_reviewed = previous.get("extraction_method") == "sarashina" and bool(published)
    strict = strict and not keep_reviewed
    try:
        candidates = gather(sources, today, homepage)
        fingerprint_candidates = {
            day: [{**{key: value for key, value in item.items() if key not in NON_IDENTITY_FIELDS},
                   **({"linked_source": url} if (url := item.get("details", {}).get("detail_url")) else {})}
                  for item in items] for day, items in candidates.items()
        }
        signature = short_hash([EXTRACTOR_REVISION, fingerprint_candidates])
        if previous.get("fingerprint") == signature:
            events = saved if keep_reviewed else add_display_details(saved, candidates)
            return {**previous, "checked_at": checked_at, "attempted_at": checked_at,
                    "error": None, **review_school_schedule(school, events, candidates, today,
                                                           blocked=blocked_review, strict=strict)}, "unchanged"

        relevant = [item for day, items in candidates.items() if day >= today.isoformat() for item in items]
        decisions = official_text_selection(relevant)
        require_form = any(source["kind"] == "form" for source in sources)
        records = event_records(school, candidates, decisions, today, require_form)
        if not records and relevant and not getattr(candidates, "structured", ()):
            raise SourceError("review_no_accepted_events")
        if blocked_review:
            keys = {item["id"]: rejection_key(item) for item in relevant}
            blocked = {item_id for item_id, key in keys.items() if key in rejected}
            provisional = {item_id for item_id, key in keys.items() if key in pending}
            records = event_records(school, candidates, decisions, today, require_form,
                                    blocked, provisional, published)
            if provisional and published and not records:
                raise SourceError("review_no_accepted_events")
        for record in records:
            if not record["registration_url"] and record["status"] == "open":
                record["status"] = "needs_review"
        if keep_reviewed:
            events = add_rule_records(saved, records)
            return {**previous, "attempted_at": checked_at, "error": None,
                    **review_school_schedule(school, events, candidates, today, blocked=blocked_review)}, "updated"
        return {
            "fingerprint": signature,
            "checked_at": checked_at,
            "attempted_at": checked_at,
            "error": None,
            "extraction_method": "official_text",
            **memory,
            **review_school_schedule(school, records, candidates, today, blocked=blocked_review, strict=strict),
        }, "updated"
    except (URLError, TimeoutError, ValueError, TypeError, KeyError, IndexError) as error:
        return {**previous, "attempted_at": checked_at, "error": error_code(error),
                **(review_school_schedule(school, saved, candidates, today, allow_new=False,
                                          blocked=blocked_review if strict else (), strict=strict) if candidates else {})}, "failed"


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


def public_events(records):
    for record in records:
        official = record.get("official_url")
        sources = [official, *record.get("source_urls", ())]
        if not official or any(PUBLIC_POLICIES.excludes(url) for url in sources if url):
            continue
        event = dict(record)
        for key in ("activities", "benefits", "ocr_activities"):
            entries = []
            for item in event.pop(key, ()):
                text = short_public_text(item["text"])
                if text and item.get("url") and not any(
                    PUBLIC_POLICIES.excludes(item[field]) for field in ("url", "image_url") if item.get(field)
                ):
                    entries.append({**item, "text": text})
            if entries:
                event[key] = entries
        if event.get("registration_url") and PUBLIC_POLICIES.excludes(event["registration_url"]):
            event["registration_url"] = None
        if event.get("detail_url") and PUBLIC_POLICIES.excludes(event["detail_url"]):
            event.pop("detail_url")
        event["application_windows"] = [item for item in event["application_windows"]
                                        if not item.get("url") or not PUBLIC_POLICIES.excludes(item["url"])]
        event.pop("fields", None)
        fields = fields_for(" ".join([event["title"], *(item["text"] for item in event.get("activities", ()))]))
        if fields:
            event["fields"] = fields
        yield event


def publish(root, roster, source_map, states, now, homepages, *,
            verified_sources=None, observations=None, reviewed=None, school_fields=None):
    research = read_json(root / "school-research.json", {})
    verified_sources = verified_sources or {}
    observations = observations or {}
    current_day = now.date().isoformat()
    reviewed = reviewed or {}
    school_fields = school_fields or {}
    previous = read_json(root / "events.json", {})
    previous_by_school = defaultdict(list)
    for event in previous.get("events", []) + previous.get("past_events", []):
        if event["school_code"] in reviewed:
            previous_by_school[event["school_code"]].append(event)
    lost_ids = 0
    schools = []
    events = []
    homepage_count = 0
    found_past = []
    for school in roster["schools"]:
        code = school["code"]
        registered = source_map.get(code) or verified_sources.get(code)
        state = states.get(code, {})
        discovered = code in verified_sources and code not in source_map
        if discovered:
            record = state.get("verified_collection", {})
            if code in observations:
                rows, attempted_at, error, observed_on, seconds, requests = observations[code]
                record = verified_publication(school, record, rows, attempted_at, error, observed_on)
                state["verified_collection"] = record
                print(json.dumps({"school_code": code, "method": "verified_rules", "reason": record["error"],
                                  "seconds": seconds, "requests": requests, "gate": record["gate"]}), flush=True)
        else:
            record = state if registered else {}
        snapshot = reviewed.get(code)
        if snapshot:
            saved = reviewed_state(state, snapshot)
            reviewed_events, ids = publish_reviewed(code, snapshot, saved, previous_by_school[code], now)
            latest = max((datetime.fromisoformat(row["checked_at"]) for row in reviewed_events),
                         default=datetime.fromisoformat(snapshot["checked_at"]))
            record = {"checked_at": timestamp(latest), "attempted_at": saved.get("attempted_at")}
            state["reviewed_collection"] = {**saved, "ids": ids}
            registered = list({source["url"]: source for source in [
                *(registered or []), *({"url": url} for url in snapshot["pages"]),
            ]}.values())
            active_ids = {event["id"] for event in reviewed_events if event["date"] >= current_day}
            lost_ids += sum(event["id"] not in active_ids and event["date"] >= current_day
                            for event in previous_by_school[code])
            events.extend(event for event in reviewed_events if event["date"] >= current_day)
            found_past.extend(event for event in reviewed_events if event["date"] < current_day)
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
            **({"fields": school_fields[code]} if code in school_fields else {}),
            **({"research_status": research[code]["result"]} if code in research else {}),
            "last_checked_at": checked, "last_attempted_at": record.get("attempted_at"),
            "collection_status": "review" if record.get("error") else "checked" if checked else "pending" if registered else "source_needed",
            "source_urls": [source["url"] for source in registered or []],
        })
        if checked and not snapshot:
            for event in record.get("events", []):
                missing_at = record.get("missing", {}).get(event["id"]) if discovered else None
                freshness = {**record, "checked_at": missing_at, "error": "missing_once"} if missing_at else record
                published = published_status(event, freshness, now)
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
    past_events = archived_events(
        previous.get("past_events", []), previous.get("events", []) + found_past, now.date(),
    )
    events = list(public_events(events))
    past_events = list(public_events(past_events))
    # Preserve historical feed entries while collecting new dates from official pages.
    history = {key: previous[key] for key in ("review_assessments", "activity_rechecks", "activity_recheck_cursor")
               if previous.get(key)}
    write_json(root / "events.json", {
        "generated_at": timestamp(now),
        "past_events": past_events,
        **history,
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
    if reviewed:
        print(json.dumps({"reviewed_schools": len(reviewed), "unretained_event_ids": lost_ids}), flush=True)
    if research:
        manifest["research"] = dict(Counter(row["result"] for row in research.values()))
    write_json(root / "index.json", manifest)
    (root / ".nojekyll").touch()
    return manifest


def execute(args, now):
    root = args.data_dir
    today = now.date()
    school_fields = read_json(getattr(args, "school_fields", DEFAULT_SCHOOL_FIELDS), {})
    if not isinstance(school_fields, dict) or any(
        not isinstance(fields, list) or any(not isinstance(field, str) or field not in FIELD_TERMS for field in fields)
        for fields in school_fields.values()
    ):
        raise ValueError("学校の分野は学校コードをキーに、分野のIDを配列で指定してください")
    school_fields = {code: list(dict.fromkeys(fields)) for code, fields in school_fields.items() if fields}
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
    verified_sources = {code: sources for code, sources in verified_recheck_sources(research, homepages).items()
                        if code in known_codes and code not in source_map}
    reviewed = {code: snapshot for code, snapshot in load_reviewed(
        getattr(args, "reviewed_sessions", DEFAULT_REVIEWED_FILE)
    ).items() if code in known_codes}
    scan_sources = {**verified_sources, **source_map}
    scan_sources.update({code: scan_sources.get(code, []) for code in reviewed})
    selected = [school for school in schools if school["code"] in scan_sources and (
        school["code"] in args.school if args.school else shard_for(school["code"]) == args.shard
    )]
    if args.school and set(args.school) != {school["code"] for school in selected}:
        raise ValueError("指定校の公式URLが登録されていません")
    state_dir = root / "state"
    paths = [state_dir / f"{index:02}.json" for index in range(SHARDS)]
    state_by_shard = [read_json(path, {}) for path in paths]
    states = {code: result for shard in state_by_shard for code, result in shard.items()}
    sweep = read_json(root / "school-source-sweep.json", {}).get("schools", {})

    def priority(school):
        code = school["code"]
        if code in reviewed:
            record = reviewed_state(states.get(code, {}), reviewed[code])
            upcoming = any(session["date"] >= today.isoformat() for session in reviewed[code]["sessions"])
            upcoming = upcoming or verified_priority(record.get("additions", {}), {}, today)
            return (not upcoming, not upcoming, record.get("attempted_at", ""))
        if code in source_map:
            return (code not in source_map, 0, states.get(code, {}).get("attempted_at", ""))
        record = states.get(code, {}).get("verified_collection", {})
        return (1, not verified_priority(record, sweep.get(code, {}), today), record.get("attempted_at", ""))

    if args.retry_failed:
        selected = [school for school in selected if (
            states.get(school["code"], {}).get("verified_collection", {})
            if school["code"] in verified_sources else states.get(school["code"], {})
        ).get("error")]
    elif not args.school:
        quiet_cutoff = (today - timedelta(days=QUIET_RECHECK_DAYS)).isoformat()
        selected = [school for school in selected if priority(school)[1] == 0 or priority(school)[2][:10] <= quiet_cutoff]
    counts = Counter()
    observations = {}
    verified_shards = set()
    if not args.roster_only and selected:
        selected.sort(key=priority)
        cutoff = time.monotonic() + min(args.budget_seconds, MAX_BUDGET_SECONDS)
        touched = set()
        for index, school in enumerate(selected):
            code = school["code"]
            shard = shard_for(code)
            started = time.monotonic()
            homepage = homepages.get(code, {}).get("url")
            discovered = code in verified_sources
            try:
                with before_cutoff(cutoff):
                    if code in reviewed:
                        snapshot = reviewed[code]
                        reviewed_result = collect_reviewed(school, snapshot, reviewed_state(states.get(code, {}), snapshot),
                                                           japanese_now())
                    elif discovered:
                        requests = SchoolRequests(clean_url(homepage, homepage))
                        error = None
                        try:
                            _, _, rows = fetch_candidates(scan_sources[code][0], today, requests)
                        except (OSError, ValueError, TypeError, KeyError) as exc:
                            rows, error = [], error_code(exc)
                    else:
                        result, kind = collect_school(
                            school, scan_sources[code], states.get(code, {}), today, japanese_now(),
                            homepage, strict=bool(reviewed),
                        )
            except CollectionBudgetExceeded:
                counts["deferred"] = len(selected) - index
                break
            if code in reviewed:
                states[code] = state_by_shard[shard].setdefault(code, {})
                states[code]["reviewed_collection"] = reviewed_result
                counts["reviewed_attempted"] += 1
                continue
            if discovered:
                observations[code] = (rows, timestamp(japanese_now()), error, today,
                                      round(time.monotonic() - started, 2), requests.count)
                states[code] = state_by_shard[shard].setdefault(code, {})
                verified_shards.add(shard)
                counts["verified_attempted"] += 1
                continue
            states[code] = state_by_shard[shard][code] = result
            touched.add(shard)
            counts[kind] += 1
            print(json.dumps({
                "school_code": code, "result": kind, "events": len(result.get("events", [])),
                "ocr_events": sum(bool(event.get("ocr_activities")) for event in result.get("events", [])),
                "reason": result.get("error"), "method": result.get("extraction_method"),
                "seconds": round(time.monotonic() - started, 2),
            }), flush=True)
        for shard in touched:
            write_json(paths[shard], state_by_shard[shard])
    reviewed_shards = set()
    for code in reviewed:
        shard = shard_for(code)
        states[code] = state_by_shard[shard].setdefault(code, {})
        reviewed_shards.add(shard)
    manifest = publish(root, roster, source_map, states, japanese_now(), homepages,
                       verified_sources=verified_sources, observations=observations, reviewed=reviewed,
                       school_fields=school_fields)
    for shard in verified_shards | reviewed_shards:
        write_json(paths[shard], state_by_shard[shard])
    print(json.dumps({"shard": args.shard, "results": counts, **manifest}, ensure_ascii=False), flush=True)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--reviewed-sessions", type=Path, default=DEFAULT_REVIEWED_FILE)
    parser.add_argument("--sources", type=Path, default=DEFAULT_SOURCE_FILE)
    parser.add_argument("--school-fields", type=Path, default=DEFAULT_SCHOOL_FIELDS)
    parser.add_argument("--homepages", type=Path, default=DEFAULT_SOURCE_FILE.with_name("school-homepages.json"))
    parser.add_argument("--manabi-homepages", type=Path, default=DEFAULT_SOURCE_FILE.with_name("school-homepages-manabi.json"))
    parser.add_argument("--shard", type=int, choices=range(SHARDS), default=0)
    parser.add_argument("--school", action="append", default=[])
    parser.add_argument("--roster-file", action="append", type=Path, default=[])
    parser.add_argument("--refresh-roster", action="store_true")
    parser.add_argument("--roster-only", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--budget-seconds", type=int, default=MAX_BUDGET_SECONDS)
    args = parser.parse_args()
    if args.budget_seconds <= 0:
        parser.error("--budget-seconds は正の整数を指定してください")
    args.data_dir.mkdir(parents=True, exist_ok=True)
    lock_path = args.data_dir / ".collector.lock"
    try:
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            robots_cache = args.data_dir / "state" / "robots.json"
            run = os.environ.get("GITHUB_RUN_ID")
            run = f"{run}:{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}" if run else None
            PUBLIC_POLICIES.restore(read_json(robots_cache, {}), run)
            try:
                execute(args, japanese_now())
            finally:
                if PUBLIC_POLICIES.policies or PUBLIC_POLICIES.denied_redirects or PUBLIC_POLICIES.failures:
                    write_json(robots_cache, PUBLIC_POLICIES.snapshot())
    except (OSError, ValueError, TypeError, KeyError) as error:
        message = str(error) if isinstance(error, ValueError) and not isinstance(error, SourceError) else error_code(error)
        sys.exit(f"収集処理を終了しました ({message})")


if __name__ == "__main__":
    main()
