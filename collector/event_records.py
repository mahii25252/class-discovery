"""Create event records and retain consistent identities and publication status."""

from datetime import datetime, timedelta
import hashlib
import json
from zoneinfo import ZoneInfo

from .event_details import event_metadata

JAPAN = ZoneInfo("Asia/Tokyo")
FRESH_FOR_HOURS = 36
DEFAULT_TITLE = {"high_school": "オープンスクール", "secondary_school": "オープンスクール"}


def timestamp(now):
    return now.isoformat(timespec="seconds")


def short_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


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


def session_identity(code, items):
    venue = next((item["venue"] for item in items if item["venue"]), None)
    start = items[0]["start"]
    event_id = short_hash([code, items[0]["date"], start, venue])[:20]
    return event_id, start, venue


def event_records(school, by_day, decisions, today, require_form, rejected=(), pending=(), published=()):
    records = []
    for day, candidates in sorted(by_day.items()):
        if day < today.isoformat():
            continue
        for items in session_groups(candidates):
            event_id, start, venue = session_identity(school["code"], items)
            accepted = [item for item in items if (item["id"] in decisions or item["form"])
                        and item["id"] not in rejected
                        and (item["id"] not in pending or event_id in published)]
            if not accepted:
                continue
            status = session_status(items, require_form)
            selections = [decisions[item["id"]] for item in accepted if item["id"] in decisions]
            windows = application_windows(window for choice in selections for window in choice["windows"])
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
                "id": event_id,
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


def detail_urls(rows):
    return [row["details"]["detail_url"] for row in rows if row.get("details", {}).get("detail_url")]


def published_status(event, record, now, *, fresh_for=timedelta(hours=FRESH_FOR_HOURS)):
    age = now - datetime.fromisoformat(record["checked_at"])
    stale = age > fresh_for or bool(record.get("error"))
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
