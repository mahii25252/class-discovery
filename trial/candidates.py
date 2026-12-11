"""Prepare the two model inputs in memory using the collector's date parser."""

from collections import defaultdict
from datetime import timedelta
from dataclasses import dataclass
import re

from collector.reviewed import PageDates
from collector.reviewed_dates import (YEAR, YEARMONTH, DateReference, date_references, date_token,
                                      explicit_year, heading_context, normalized)
from collector.reviewed_html import ReviewedHTML
from collector.schedule_html import asserted_year, schedule_text
from collector.sources import CLOCK, clean, clock_value
from trial.settings import BASELINE, LAST_DAY

YEARLESS_END = BASELINE + timedelta(days=120)
EVENT = re.compile(
    r"説明|オープン|オーキャン|(?<![A-Z])OC(?![A-Z])|体験|見学|相談|入学|ガイダンス|ツアー|フェス|フェア|"
    r"イベント|キャンパス|スクール|授業|講座|セミナー|進路|来校|公開|模擬|ワークショップ|学校紹介|"
    r"見て|見に|アカデミー|カレッジ|ミーティング|学園祭|学校祭|高専祭|見せ|ガイド", re.I)
ADMIN = re.compile(
    r"申[し]?込|申請|受付(?:期間|締切|期限|開始日|終了日)|締[め]?切|〆切|出願|願書|試験|"
    r"入試(?:日|実施|当日|$)|合格発表|掲載(?:日|日時)|"
    r"更新(?:日|日時)|公開日|投稿(?:日|日時)|報告")
CONTEXT_YEAR = re.compile(rf"(?<!\d){YEAR}(?P<fiscal>年度)?(?!\d)")
MONTH_CUE = re.compile(r"(?<!\d)(1[0-2]|0?[1-9])\s*月(?![曜間額目])")
MONTH_LIST = re.compile(r"(?<!\d)(?P<month>1[0-2]|0?[1-9])\s*月\s*\(([^)]{1,160})\)")
COMPACT_WEEKDAY = re.compile(r"(?<![\d:/.-])(?P<month>1[0-2]|0?[1-9])\s*(?P<day>0[1-9]|[12][0-9]|3[01])"
                             r"(?=\s*(?:[月火水木金土日](?:曜(?:日)?|(?![一-龯]))))")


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
        if (last - first).days >= 7:
            for day in (first, last):
                if BASELINE <= day <= through:
                    yield day.isoformat()
        else:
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


def references(line, headings):
    year, month = heading_context(headings)
    return date_references(line, context=(year, month), allow_day_only=bool(month))


def month_label(line):
    match = YEARMONTH.match(line)
    if match and (match.end() == len(line) or re.match(r"\s*(?:[(:]|予定|日程|開催|イベント|スケジュール)", line[match.end():])):
        return explicit_year(match), int(match["month"])
    if len(line) <= 100 and not next(date_references(line), None):
        months = {int(month) for month in MONTH_CUE.findall(line)}
        if len(months) == 1:
            month = months.pop()
            return context_year(line, month), month
    return None


@dataclass(frozen=True)
class Evidence:
    headings: tuple
    line: str
    before: tuple
    after: tuple
    admin: bool
    focus_offset: int = 0

    def lines(self):
        before, after = [], []
        for source, selected in ((reversed(self.before), before), (self.after, after)):
            for line in source:
                if next(date_references(line, allow_day_only=True), None):
                    break
                selected.append(line)
        return (*self.headings[-1:], *reversed(before), self.line, *after)


def admin_date(line, ref, previous, following):
    """Use date-local labels so an adjacent deadline does not taint the event date."""
    before = line[previous:ref.start]
    after = line[ref.end:following]
    role = list(ADMIN.finditer(before))
    if role:
        tail = before[role[-1].end():]
        if re.fullmatch(r"[\s:：・、。()（）【】\[\]の日時期限日付開始終了はまで（]*", tail):
            return True
    if ADMIN.match(after.lstrip(" :：()（）【】[]")) and not EVENT.search(before):
        return True
    local = before + after
    return bool(ADMIN.search(local) and not EVENT.search(local))


def collect(page):
    """Return visible date occurrences that have an event cue in their local context."""
    dates = PageDates(page)
    collected = defaultdict(dict)
    title = page.title

    def add(line, refs, headings, index=None):
        before = tuple(dates.lines[max(0, index - 2):index]) if index is not None else ()
        after = tuple(dates.lines[index + 1:index + 3]) if index is not None else ()
        if not any(EVENT.search(text) for text in (title, line, *headings, *before, *after)):
            return
        refs = list(refs)
        for offset, ref in enumerate(refs):
            month = ref.first.month
            if month is None:
                continue
            year = next((value for part in (*reversed(headings), title) if (value := context_year(part, month))), None)
            through = LAST_DAY if year or ref.first.year or ref.last.year else YEARLESS_END
            previous = refs[offset - 1].end if offset else 0
            following = refs[offset + 1].start if offset + 1 < len(refs) else len(line)
            table_row = len(refs) == 1 and index in page.table_rows
            window_start = 0 if table_row else max(0, ref.start - 180)
            window = line if table_row else line[window_start:ref.end + 180]
            evidence = Evidence(
                tuple(headings), window,
                tuple(text[-150:] for text in before), tuple(text[:150] for text in after),
                admin_date(line, ref, previous, following),
                ref.start - window_start,
            )
            found = list(days_for(ref, year, through))
            if not found and year and ref.first == ref.last and ref.first.year is None:
                concrete, _ = ref.bounds(year)
                if concrete and ref.first.weekday not in (None, concrete.weekday()):
                    found = list(days_for(ref, None, YEARLESS_END))
            for day in found:
                collected[day].setdefault((evidence.headings, evidence.line, evidence.admin), evidence)

    recent_months = {}
    for index, (line, refs, headings) in enumerate(zip(dates.lines, dates.rows, page.block_headings)):
        extra = []
        for match in MONTH_LIST.finditer(line):
            extra.extend(ref for ref in date_references(line, context=(None, int(match["month"])),
                                                       allow_day_only=True)
                         if match.start(2) <= ref.start < match.end(2))
        for match in COMPACT_WEEKDAY.finditer(line):
            token = date_token(line, match)
            extra.append(DateReference(token, token))
        add(line, sorted(set((*refs, *extra)), key=lambda ref: ref.start), headings, index)
        if context := month_label(line):
            recent_months[headings] = index, line, context
        elif not refs and not extra and (prior := recent_months.get(headings)) and 0 < index - prior[0] <= 24:
            add(line, date_references(line, context=prior[2], allow_day_only=True),
                (*headings, prior[1]), index)
        formatted = schedule_text(line)
        if formatted != line and not refs:
            add(formatted, references(formatted, headings), headings, index)

    alternatives = [(title, ()), *zip(page.options, page.option_headings), *page.event_options,
                    *((alt, scope) for _, alt, scope in page.images)]
    for raw, headings in alternatives:
        line = normalized(raw)
        add(line, references(line, headings), headings)
    return {day: list(occurrences.values()) for day, occurrences in sorted(collected.items())}


def name_key(text):
    return "".join(normalized(text).split())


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


def verify(name, start, occurrences):
    """Return only a verdict, a checked time and a text-free reason."""
    if not name or not (key := name_key(name)):
        return False, None, "model_null"
    matched = [item for item in occurrences if any(key in name_key(line) for line in item.lines())]
    if not matched:
        return False, None, "name_not_near_date"
    eligible = [item for item in matched if not item.admin]
    if not eligible:
        return False, None, "administrative_date"
    eligible = [item for item in eligible if EVENT.search(normalized(name))
                or item.headings and EVENT.search(item.headings[-1])]
    if not eligible:
        return False, None, "event_word_missing"
    if start is not None and not any(nearby_clock(line, start) for item in eligible for line in item.lines()):
        return True, None, "start_not_near_date"
    return True, start, None


def excerpts(occurrences, limit=1500):
    """Fit each date's distinct occurrences into one model message."""
    if not occurrences:
        return ""
    budget = max(1, (limit - len(occurrences) + 1) // len(occurrences))
    rows = []
    for item in occurrences:
        context = "\n".join(item.headings)[-min(120, budget // 6):] if budget >= 6 else ""
        before = "\n".join(item.before)[-min(260, budget // 5):] if budget >= 5 else ""
        after = "\n".join(item.after)[:min(260, budget // 5)]
        available = max(1, budget - len(context) - len(before) - len(after) - 3)
        start = max(0, min(item.focus_offset - available // 3, len(item.line) - available))
        rows.append("\n".join(part for part in (context, before, item.line[start:start + available], after) if part))
    return "\n".join(rows)[:limit]
