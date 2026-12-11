"""Prepare the two model inputs in memory using the collector's date parser."""

from collections import defaultdict
from datetime import timedelta
from difflib import SequenceMatcher
import re

from collector.reviewed import PageDates
from collector.reviewed_dates import YEAR, YEARMONTH, date_references, explicit_year, heading_context, normalized
from collector.reviewed_html import ReviewedHTML
from collector.schedule_html import asserted_year, schedule_text
from collector.sources import clean, clocks
from trial.settings import BASELINE, LAST_DAY

YEARLESS_END = BASELINE + timedelta(days=120)
CONTEXT_YEAR = re.compile(rf"(?<!\d){YEAR}(?P<fiscal>年度)?(?!\d)")


class TrialHTML(ReviewedHTML):
    def __init__(self, select_name=None):
        super().__init__(select_name)
        self.title_parts = []
        self.in_title = False
        self.source_parts = []

    def feed(self, data):
        self.source_parts.append(data)
        super().feed(data)

    @property
    def title(self):
        return clean(" ".join(self.title_parts))

    def handle_starttag(self, tag, attributes):
        if tag == "title" and not self.skip:
            self.in_title = True
        super().handle_starttag(tag, attributes)

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        super().handle_endtag(tag)

    def handle_data(self, value):
        if self.in_title:
            self.title_parts.append(value)
        super().handle_data(value)


def days_for(ref, year, through=LAST_DAY):
    month = ref.first.month
    if month is None:
        return
    explicit = ref.first.year or ref.last.year
    years = (explicit or year,) if explicit or year else range(BASELINE.year - 1, LAST_DAY.year + 1)
    for guess in years:
        first, last = ref.bounds(guess)
        if first is None or last is None:
            continue
        if not explicit and any(token.weekday not in (None, day.weekday())
                                for token, day in ((ref.first, first), (ref.last, last))):
            continue
        start, end = max(first, BASELINE), min(last, through)
        for offset in range((end - start).days + 1):
            day = start + timedelta(days=offset)
            if not ref.weekdays_only or day.weekday() < 5:
                yield day.isoformat()


def context_year(text, month):
    if value := asserted_year(text, month):
        return value
    years = {explicit_year(match) + (bool(match["fiscal"]) and month <= 3)
             for match in CONTEXT_YEAR.finditer(text)}
    return years.pop() if len(years) == 1 else None


def excerpt(line, ref, before, after):
    central = line[max(0, ref.start - 110):max(ref.start + 1, min(ref.end, ref.start + 55)) + 115]
    return "\n".join(part for part in (before[-55:], central, after[:55]) if part)


def references(line, headings):
    year, month = heading_context(headings)
    return date_references(line, context=(year, month), allow_day_only=bool(month))


def month_label(line):
    match = YEARMONTH.match(line)
    if match and (match.end() == len(line) or re.match(r"\s*(?:[(:]|予定|日程|開催|イベント|スケジュール)", line[match.end():])):
        return explicit_year(match), int(match["month"])
    return None


def collect(page):
    """Keep up to two distinct contexts per B date and preserve A's dated lines."""
    dates = PageDates(page)
    items = {}
    ranges = {}
    lines_by_day = defaultdict(set)
    title = page.title

    def add(line, refs, headings, index=None):
        before = dates.lines[index - 1] if index else ""
        after = dates.lines[index + 1] if index is not None and index + 1 < len(dates.lines) else ""
        heading = " / ".join(headings)[-85:]
        context = (*reversed(headings), title)
        for ref in refs:
            month = ref.first.month
            if month is None:
                continue
            year = next((value for part in context if (value := asserted_year(part, month))), None)
            if index is not None:
                for day in days_for(ref, year):
                    lines_by_day[day].add(index)
            year = next((value for part in context if (value := context_year(part, month))), None)
            through = LAST_DAY if year or ref.first.year or ref.last.year else YEARLESS_END
            days = list(days_for(ref, year, through))
            if not days:
                continue
            text = excerpt(line, ref, before, after)[:345]
            focus = line[max(0, ref.start - 110):ref.end + 115][:345]
            signature = re.sub(r"[^\w:]", "", focus).casefold(), clocks(focus)
            for day in days:
                item = {"date": day, "title": title[:70], "heading": heading, "excerpt": text}
                rank = (index is None, -len(focus))
                if ref.first != ref.last and (int(day[5:7]), int(day[8:])) not in {
                        (ref.first.month, ref.first.day), (ref.last.month, ref.last.day)}:
                    if day not in ranges or rank < ranges[day][0]:
                        ranges[day] = rank, signature, item
                else:
                    items.setdefault((day, heading, signature[0]), (rank, signature, item))

    recent_months = {}
    for index, (line, refs, headings) in enumerate(zip(dates.lines, dates.rows, page.block_headings)):
        add(line, refs, headings, index)
        if context := month_label(line):
            recent_months[headings] = index, line, context
        elif not refs and (prior := recent_months.get(headings)) and 0 < index - prior[0] <= 24:
            # Calendars sometimes render the month in a separate block above day-only rows.
            add(line, date_references(line, context=prior[2], allow_day_only=True),
                (*headings, prior[1]), index)
        formatted = schedule_text(line)
        # The structured schedule parser also recognizes holiday weekdays and spaced date marks.
        if formatted != line and not refs:
            add(formatted, references(formatted, headings), headings, index)

    alternatives = [(title, ()), *zip(page.options, page.option_headings), *page.event_options,
                    *((alt, scope) for _, alt, scope in page.images),
                    *((text, ()) for text in sorted(page.hidden_dates))]
    for raw, headings in alternatives:
        line = normalized(raw)
        add(line, references(line, headings), headings)

    by_day = defaultdict(list)
    for rank, signature, item in (*items.values(), *ranges.values()):
        by_day[item["date"]].append((rank, signature, item))
    selected = []
    for occurrences in by_day.values():
        signatures = []
        for _, (signature, times), item in sorted(occurrences, key=lambda row: row[0]):
            if any(times == prior_times and (len(signature) >= 24 or item["heading"] == heading)
                   and SequenceMatcher(None, signature, prior, autojunk=False).ratio() >= 0.92
                   for prior, prior_times, heading in signatures):
                continue
            selected.append(item)
            signatures.append((signature, times, item["heading"]))
            if len(signatures) == 2:
                break
    return selected, lines_by_day


def page_body(page, lines_by_day, limit=6000):
    """Keep document order while filling the input with dated lines first."""
    title = page.title[:200]
    remaining = limit - len(title) - 1
    dated = set().union(*lines_by_day.values())
    nearby = {index + offset for index in dated for offset in (-2, -1, 1, 2)}
    selected = {}
    for index in sorted(range(len(page.blocks)), key=lambda i: (i not in dated, i not in nearby, i)):
        line = page.blocks[index]
        if len(line) + 1 > remaining:
            if remaining > 1:
                selected[index] = line[:remaining - 1]
            break
        selected[index] = line
        remaining -= len(line) + 1
    return "\n".join((title, *(selected[index] for index in sorted(selected))))
