"""Attach programs from linked official pages to dates that already have evidence."""

from collections import defaultdict
import re
from urllib.error import URLError
from urllib.parse import urlsplit

from .discovery import anchored_school_site, clean_url, EVENT_LINK, EVENT_PATH, IRRELEVANT_LINK, NO_HTML_PATH
from .event_details import ACTIVITY_HEADING, metadata
from .sources import collect_page, date_spans, read_html, UNRELATED
from .transport import SourceError

MAX_PROGRAM_PAGES = 4
PROGRAM_LINK = re.compile(r"体験メニュー|体験内容|体験プログラム|模擬(?:授業|講義|実習)|当日のプログラム")
DETAIL_LINK = re.compile(r"詳[し細]|こちら|プログラム|メニュー")


def candidate_links(parent, page, scope, today, target_dates):
    for href, label in page.links:
        url = clean_url(parent, href)
        if not url or url == parent or not anchored_school_site(scope, url):
            continue
        path = urlsplit(url).path
        path_year = re.search(r"/(20[0-9]{2})/(?:[0-9]{1,2}/)?", path)
        if path_year and int(path_year[1]) < today.year:
            continue
        if NO_HTML_PATH.search(path) or IRRELEVANT_LINK.search(label + " " + path):
            continue
        labelled_dates = {day.isoformat() for _, _, day in date_spans(label, today, weekday_inference=True)}
        if labelled_dates and not labelled_dates.intersection(target_dates):
            continue
        programme = PROGRAM_LINK.search(label)
        event = EVENT_LINK.search(label)
        if programme or event or (DETAIL_LINK.search(label) and EVENT_PATH.search(path)):
            score = 5 * bool(labelled_dates) + 2 * bool(programme) + bool(event)
            yield url, score


def detail_rows(page, source, url, today):
    rows = collect_page(page, source, url, today)
    times = {(row["date"], row["start"]) for row in rows}
    dated = {day for day, _ in times}
    starts = {start for _, start in times if start}
    if len(dated) == 1 and len(starts) <= 1:
        scoped_lines = [(line, True) for line, headings in zip(page.blocks, page.block_headings)
                        if any(ACTIVITY_HEADING.fullmatch(heading) for heading in headings)
                        and not date_spans(line, today, weekday_inference=True)]
        sections = metadata(scoped_lines, url)["activities"]
        if sections:
            for row in rows:
                details = row.setdefault("details", {})
                details.setdefault("activities", []).extend(sections)
    return rows


def attach_linked_programs(pages, candidates, today, homepage):
    missing = defaultdict(list)
    starts_by_day = defaultdict(set)
    for candidate in candidates:
        if candidate["date"] >= today.isoformat() and not candidate["form"]:
            if candidate["start"]:
                starts_by_day[candidate["date"]].add(candidate["start"])
            if not candidate.get("details", {}).get("activities"):
                missing[candidate["date"]].append(candidate)
    if not missing:
        return

    choices = {}
    for parent, page in pages:
        scope = homepage if homepage and anchored_school_site(homepage, parent) else parent
        for child, score in candidate_links(parent, page, scope, today, missing):
            if child not in choices or choices[child][0] < score:
                choices[child] = score, scope
    if not choices:
        return
    for url, (_, scope) in sorted(choices.items(), key=lambda item: -item[1][0])[:MAX_PROGRAM_PAGES]:
        source = {"url": url, "kind": "calendar", "weekday_year": True}
        try:
            page, final = read_html(source)
            if not anchored_school_site(scope, final) or (
                any(UNRELATED.search(text) for headings in page.block_headings[:8] for text in headings[:1])
            ):
                continue
            rows = detail_rows(page, source, final, today)
        except (URLError, OSError, SourceError):
            continue
        linked_starts = defaultdict(set)
        for row in rows:
            if row["start"]:
                linked_starts[row["date"]].add(row["start"])
        for row in rows:
            activities = row.get("details", {}).get("activities", [])
            if not activities:
                continue
            for parent in missing.get(row["date"], []):
                start = row["start"]
                if start != parent["start"] and (
                    start and parent["start"] or len(starts_by_day[row["date"]] | linked_starts[row["date"]]) > 1
                ):
                    continue
                parent.setdefault("details", {}).setdefault("activities", []).extend(activities)
