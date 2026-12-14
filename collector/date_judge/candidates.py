"""Find dated event-looking evidence and build a bounded model excerpt."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta
from unicodedata import category
import re

from ..reviewed import PageDates
from ..reviewed_dates import YEAR, YEARMONTH, DateReference, date_references, date_token, explicit_year, heading_context, normalized
from ..reviewed_html import ReviewedHTML
from ..schedule_html import asserted_year, schedule_text
from ..sources import CLOCK, clean, clock_value

EVENT = re.compile(
    r"説明|オープン|オーキャン|(?<![A-Z])OC(?![A-Z])|体験|見学|相談|入学|ガイダンス|ツアー|フェス|フェア|"
    r"イベント|キャンパス|スクール|授業|講座|セミナー|進路|来校|公開|模擬|ワークショップ|学校紹介|"
    r"見て|見に|アカデミー|カレッジ|ミーティング|学園祭|学校祭|高専祭|見せ|ガイド|open\s*(?:campus|school)", re.I)
CONTEXT_YEAR = re.compile(rf"(?<!\d){YEAR}(?P<fiscal>年度)?(?!\d)")
MONTH_CUE = re.compile(r"(?<!\d)(1[0-2]|0?[1-9])\s*月(?![曜間額目])")
MONTH_LIST = re.compile(r"(?<!\d)(?P<month>1[0-2]|0?[1-9])\s*月\s*\(([^)]{1,160})\)")
COMPACT_WEEKDAY = re.compile(r"(?<![\d:/.-])(?P<month>1[0-2]|0?[1-9])\s*(?P<day>0[1-9]|[12][0-9]|3[01])"
                             r"(?=\s*(?:[月火水木金土日](?:曜(?:日)?|(?![一-龯]))))")


class TrialHTML(ReviewedHTML):
    """The production parser plus a page title for the prompt only."""

    def __init__(self, select_name=None):
        super().__init__(select_name)
        self.title_parts = []
        self.in_title = False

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


def _days_for(ref, baseline, through):
    month = ref.first.month
    if month is None:
        return
    explicit = ref.first.year or ref.last.year
    limit = through if explicit else min(through, baseline + timedelta(days=120))
    years = (explicit,) if explicit else range(baseline.year, limit.year + 1)
    for guess in years:
        first, last = ref.bounds(guess)
        if first is None or last is None:
            continue
        if not explicit and any(token.weekday not in (None, day.weekday())
                                for token, day in ((ref.first, first), (ref.last, last))):
            continue
        if (last - first).days >= 7:
            for day in (first, last):
                if baseline <= day <= limit:
                    yield day.isoformat()
        else:
            start, end = max(first, baseline), min(last, limit)
            for offset in range((end - start).days + 1):
                day = start + timedelta(days=offset)
                if not ref.weekdays_only or day.weekday() < 5:
                    yield day.isoformat()


def _context_year(text, month):
    if value := asserted_year(text, month):
        return value
    years = {explicit_year(match) + (bool(match["fiscal"]) and month <= 3)
             for match in CONTEXT_YEAR.finditer(text)}
    return years.pop() if len(years) == 1 else None


def _references(line, headings):
    year, month = heading_context(headings)
    return date_references(line, context=(year, month), allow_day_only=bool(month))


def _month_label(line):
    match = YEARMONTH.match(line)
    if match and (match.end() == len(line) or re.match(r"\s*(?:[(:]|予定|日程|開催|イベント|スケジュール)", line[match.end():])):
        return explicit_year(match), int(match["month"])
    if len(line) <= 100 and not next(date_references(line), None):
        months = {int(month) for month in MONTH_CUE.findall(line)}
        if len(months) == 1:
            month = months.pop()
            return _context_year(line, month), month
    return None


@dataclass(frozen=True)
class Evidence:
    headings: tuple[str, ...]
    line: str
    before: tuple[str, ...]
    after: tuple[str, ...]
    start: int
    end: int
    left: int
    right: int

    @property
    def local(self):
        return self.line[self.left:self.right]

    def lines(self):
        return (*self.headings, *self.before, self.line, *self.after)


@dataclass(frozen=True)
class Excerpt:
    text: str
    occurrences: tuple[Evidence, ...]


def _nearby_lines(dates, page, index, step):
    if index is None:
        return ()
    rows = []
    for offset in (1, 2):
        i = index + offset * step
        if not 0 <= i < len(dates.lines) or page.block_headings[i] != page.block_headings[index]:
            break
        rows.append(dates.lines[i])
    return tuple(reversed(rows) if step < 0 else rows)


def collect(page, baseline, through):
    """Return date -> evidence occurrences without retaining source text in state."""
    dates = PageDates(page)
    collected = defaultdict(dict)
    title = getattr(page, "title", "")

    def add(line, refs, headings, index=None):
        before = tuple(dates.lines[max(0, index - 2):index]) if index is not None else ()
        after = tuple(dates.lines[index + 1:index + 3]) if index is not None else ()
        if not any(EVENT.search(text) for text in (title, line, *headings, *before, *after)):
            return
        refs = list(refs)
        for offset, ref in enumerate(refs):
            if ref.first.month is None:
                continue
            year = next((value for part in (*reversed(headings), title)
                         if (value := _context_year(part, ref.first.month))), None)
            explicit = ref.first.year or ref.last.year
            window_start = 0 if index in page.table_rows and len(refs) == 1 else max(0, ref.start - 180)
            window = line if window_start == 0 and index in page.table_rows and len(refs) == 1 else line[window_start:ref.end + 180]
            previous = min(ref.start, refs[offset - 1].end) if offset else 0
            following = max(ref.end, refs[offset + 1].start) if offset + 1 < len(refs) else len(line)
            evidence = Evidence(tuple(headings), window, _nearby_lines(dates, page, index, -1),
                                _nearby_lines(dates, page, index, 1), ref.start - window_start,
                                ref.end - window_start, max(0, previous - window_start),
                                min(len(window), following - window_start))
            for day in _days_for(ref, baseline, through):
                collected[day].setdefault((evidence.headings, evidence.line, evidence.start, evidence.left), evidence)
            if not explicit and year and ref.first == ref.last:
                concrete, _ = ref.bounds(year)
                if concrete and ref.first.weekday not in (None, concrete.weekday()) and baseline <= concrete <= through:
                    collected[concrete.isoformat()].setdefault(
                        (evidence.headings, evidence.line, evidence.start, evidence.left), evidence)

    recent_months = {}
    for index, (line, refs, headings) in enumerate(zip(dates.lines, dates.rows, page.block_headings)):
        extra = []
        for match in MONTH_LIST.finditer(line):
            extra.extend(ref for ref in date_references(line, context=(None, int(match["month"])), allow_day_only=True)
                         if match.start(2) <= ref.start < match.end(2))
        for match in COMPACT_WEEKDAY.finditer(line):
            token = date_token(line, match)
            extra.append(DateReference(token, token))
        add(line, sorted(set((*refs, *extra)), key=lambda ref: ref.start), headings, index)
        if context := _month_label(line):
            recent_months[headings] = index, line, context
        elif not refs and not extra and (prior := recent_months.get(headings)) and 0 < index - prior[0] <= 24:
            add(line, date_references(line, context=prior[2], allow_day_only=True), (*headings, prior[1]), index)
        formatted = schedule_text(line)
        if formatted != line and not refs:
            add(formatted, _references(formatted, headings), headings, index)

    alternatives = [(title, ()), *zip(page.options, page.option_headings), *page.event_options,
                    *((alt, scope) for _, alt, scope in page.images)]
    for raw, headings in alternatives:
        line = normalized(raw)
        add(line, _references(line, headings), headings)
    return {day: list(occurrences.values()) for day, occurrences in sorted(collected.items())}


def name_key(text):
    return "".join(c for c in normalized(text) if not c.isspace() and category(c)[0] not in "PS")


def nearby_clock(line, expected):
    for match in CLOCK.finditer(line):
        value = clock_value(match)
        if value is None:
            continue
        if 1 <= int(value[:2]) < 12 and re.search(r"午後\s*$", line[:match.start()]):
            value = str(int(value[:2]) + 12) + value[2:]
        elif value.startswith("12:") and re.search(r"午前\s*$", line[:match.start()]):
            value = "00" + value[2:]
        if value == expected:
            return True
    return False


def excerpt_for(title, occurrences, limit=1800):
    title = f"タイトル: {title[:150]}"
    available = limit - len(title) - 1
    keep = min(len(occurrences), max(1, available // 220))
    budget = available // keep - 1
    fitted = []
    for item in occurrences[:keep]:
        heading_budget = min(360, budget // 3)
        heading_width = (heading_budget - len(item.headings)) // max(1, len(item.headings))
        headings = tuple(text[:heading_width] for text in item.headings) if heading_width > 0 else ()
        neighbor_budget = min(260, budget // 5)
        before = "\n".join(item.before)[-neighbor_budget:].splitlines()
        after = "\n".join(item.after)[:neighbor_budget].splitlines()
        width = budget - len("\n".join((*headings, *before, *after))) - 2
        start = max(0, min(item.start - width // 3, len(item.line) - width))
        end = start + width
        fitted.append(replace(item, headings=headings, before=tuple(before), after=tuple(after),
                              line=item.line[start:end], start=item.start - start,
                              end=min(width, item.end - start), left=max(0, item.left - start),
                              right=min(width, item.right - start)))
    rows = tuple(fitted)
    return Excerpt("\n".join((title, *("\n".join(row.lines()) for row in rows))), rows)
