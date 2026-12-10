"""Attach programs from linked official pages to dates that already have evidence."""

from collections import defaultdict
import re
from urllib.error import URLError
from urllib.parse import urlsplit

from .discovery import anchored_school_site, clean_url, EVENT_LINK, EVENT_PATH, IRRELEVANT_LINK, NO_HTML_PATH
from .event_details import ACTIVITY_HEADING, metadata
from .ocr import FlyerOCR, PROGRAM
from .sources import collect_page, date_spans, read_html, EVENT, UNRELATED
from .transport import SourceError

MAX_PROGRAM_PAGES = 6
MAX_LINK_DEPTH = 2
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
        if programme or event or (DETAIL_LINK.search(label) and (labelled_dates or EVENT_PATH.search(path))):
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


def event_heading(page):
    headings = dict.fromkeys(heading for parents in page.block_headings for heading in parents)
    return next((heading for heading in headings if "職業研究フェスタ" in heading), None) or next((
        heading for heading in headings if len(heading) <= 120 and (EVENT.search(heading) or PROGRAM.search(heading))
    ), None)


def session_matches(row, parent, starts):
    return row["date"] == parent["date"] and (
        row["start"] == parent["start"] or (not row["start"] or not parent["start"]) and len(starts) <= 1
    )


def attach_linked_programs(pages, candidates, today, homepage, *, enable_ocr=False, on_page=None):
    missing = defaultdict(list)
    starts_by_day = defaultdict(set)
    for candidate in candidates:
        if candidate["date"] >= today.isoformat() and not candidate["form"] and candidate.get("status") != "cancelled":
            if candidate["start"]:
                starts_by_day[candidate["date"]].add(candidate["start"])
            missing[candidate["date"]].append(candidate)
    if not any(not candidate.get("details", {}).get("activities") for rows in missing.values() for candidate in rows):
        return

    choices = {}
    visited = {(url.rstrip("/")) for url, _ in pages}
    flyer_pages = []

    def find_links(parent, page, scope, depth):
        for child, score in candidate_links(parent, page, scope, today, missing):
            if child.rstrip("/") not in visited and (child not in choices or choices[child][0] < score):
                choices[child] = score, scope, depth

    def collect_details(page, final, rows, linked):
        linked_starts = defaultdict(set)
        for row in rows:
            if row["start"]:
                linked_starts[row["date"]].add(row["start"])
        heading = event_heading(page)
        if heading and len({(row["date"], row["start"]) for row in rows}) == 1 and rows:
            flyer_pages.append((page, final, rows[0], heading))
        if not linked:
            return
        for row in rows:
            for parent in missing.get(row["date"], []):
                if not session_matches(row, parent, starts_by_day[row["date"]] | linked_starts[row["date"]]):
                    continue
                row_details = row.get("details", {})
                exact_detail = row["start"] == parent["start"] and heading and EVENT.search(heading)
                if not exact_detail and not any(row_details.get(field) for field in ("activities", "benefits")):
                    continue
                detail = parent.setdefault("details", {})
                if exact_detail:
                    detail.setdefault("detail_url", final)
                    title = EVENT.search(heading).group()
                    if title == "職業研究フェスタ":
                        detail.setdefault("detail_title", title)
                for field in ("activities", "benefits"):
                    values = row.get("details", {}).get(field, [])
                    if values:
                        detail.setdefault(field, []).extend(values)

    for parent, page in pages:
        scope = homepage if homepage and anchored_school_site(homepage, parent) else parent
        find_links(parent, page, scope, 1)
        if enable_ocr and page.images:
            try:
                rows = detail_rows(page, {"url": parent, "kind": "calendar", "weekday_year": True}, parent, today)
            except SourceError:
                continue
            collect_details(page, parent, rows, linked=False)

    for _ in range(MAX_PROGRAM_PAGES):
        if not choices:
            break
        url = max(choices, key=lambda link: (choices[link][0], -choices[link][2]))
        _, scope, depth = choices.pop(url)
        if url.rstrip("/") in visited:
            continue
        visited.add(url.rstrip("/"))
        source = {"url": url, "kind": "calendar", "weekday_year": True}
        try:
            page, final = read_html(source)
            if not anchored_school_site(scope, final) or (
                any(UNRELATED.search(text) for headings in page.block_headings[:8] for text in headings[:1])
            ):
                continue
        except (URLError, OSError, SourceError):
            continue
        visited.add(final.rstrip("/"))
        if on_page is not None:
            on_page(page, source, final)
        if depth < MAX_LINK_DEPTH:
            find_links(final, page, scope, depth + 1)
        try:
            rows = [row for row in detail_rows(page, source, final, today)
                    if row["status"] != "cancelled" and not row["form"]]
        except SourceError:
            continue
        collect_details(page, final, rows, linked=True)

    if not enable_ocr or not flyer_pages:
        return
    ocr = FlyerOCR()
    for page, url, row, heading in flyer_pages:
        parents = [parent for parent in missing.get(row["date"], []) if parent["start"] == row["start"]]
        if not parents or any(
            parent.get("details", {}).get(field)
            for parent in parents for field in ("activities", "activity_absence", "ocr_activities")
        ):
            continue
        results = ocr.programs(page, url, row["date"], heading)
        if results:
            for parent in parents:
                parent.setdefault("details", {}).update(ocr_activities=results)
                parent["details"].setdefault("detail_url", url)
