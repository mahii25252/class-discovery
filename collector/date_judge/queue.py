"""Build the metadata-only question queue during normal collection."""

from collections import Counter
from datetime import date, timedelta

from ..event_records import timestamp
from ..reviewed import absolute_https, date_already_seen, valid_day
from .candidates import collect, excerpt_for

MAX_QUESTIONS_PER_PAGE = 12
MAX_QUESTIONS_PER_SCHOOL = 60


def prune_questions(snapshot, existing, now, limit=MAX_QUESTIONS_PER_SCHOOL):
    """Keep only current, watched-page questions, oldest dates first."""
    baseline = now.date()
    through = baseline + timedelta(days=365)
    pages = set(snapshot.get("pages", ()))
    valid = []
    for item in existing:
        if not isinstance(item, dict) or not absolute_https(item.get("url")):
            continue
        value = item.get("date")
        try:
            day = date.fromisoformat(value) if valid_day(value) else None
        except (TypeError, ValueError):
            day = None
        if item["url"] not in pages:
            continue
        if day is None or not baseline <= day <= through:
            continue
        if not isinstance(item.get("found_at"), str):
            continue
        valid.append({"url": item["url"], "date": value, "found_at": item["found_at"]})
    valid.sort(key=lambda item: (item["date"], item["found_at"], item["url"]))
    return valid[:limit]


def add_page_questions(school, snapshot, page, url, now, existing):
    baseline = now.date()
    through = baseline + timedelta(days=365)
    found = list(collect(page, baseline, through).items())
    stats = Counter()
    questions = prune_questions(snapshot, existing, now)
    known = {(item.get("url"), item.get("date")) for item in questions
             if isinstance(item, dict) and item.get("url") and item.get("date")}
    stats["seen"] = sum(date_already_seen(snapshot, day) for day, _ in found)
    found = [(day, occurrences) for day, occurrences in found if not date_already_seen(snapshot, day)]
    # Many new dates at once usually come from a calendar widget, not from event listings.
    if len(found) > MAX_QUESTIONS_PER_PAGE:
        stats["too_many_dates"] = len(found)
        return questions, dict(stats)
    title = getattr(page, "title", "") or school.get("name", "")
    for day, occurrences in found:
        if (url, day) in known:
            stats["already_queued"] += 1
            continue
        # Build and discard the excerpt here to exercise the same bounded path used by the judge.
        excerpt_for(title, occurrences)
        questions.append({"url": url, "date": day, "found_at": timestamp(now)})
        known.add((url, day))
        stats["queued"] += 1
    return prune_questions(snapshot, questions, now), dict(stats)
