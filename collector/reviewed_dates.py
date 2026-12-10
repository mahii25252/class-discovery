"""Read date evidence without filling in details absent from the source."""

from datetime import date, timedelta
import re
from typing import NamedTuple
import unicodedata

YEAR = r"(?:(?P<year>[12][0-9]{3})\s*|令和\s*(?P<era>元|[0-9]{1,2})\s*|R\s*(?P<reiwa>[0-9]{1,2})\s*)"
MONTH = r"(?P<month>1[0-2]|0?[1-9])"
DAY_NUMBER = r"(?P<day>3[01]|[12][0-9]|0?[1-9])"
DATE_TOKEN = re.compile(
    rf"(?<![\d])(?<!\d:)(?:(?:{YEAR}(?:[年./-]\s*|(?<=\s))|(?P<compact>20[0-9]{{2}})(?=\d{{2}}[./-]))"
    rf"\s*)?{MONTH}\s*[月./-]\s*{DAY_NUMBER}(?!\d|:\d)(?:\s*日(?!曜))?", re.I,
)
DAY_ONLY = re.compile(rf"(?<![\d:./]){DAY_NUMBER}(?:\s*日(?!曜|間|程|目|分|付|で|に[0-9])|(?=\s*\(\s*[月火水木金土日](?:曜(?:日)?)?\s*\)))(?!\d)")
BARE_DAY = re.compile(DAY_NUMBER)
ABBREVIATED_DAY = re.compile(rf"{DAY_NUMBER}(?![0-9./:-])")
LEADING_DAY = re.compile(rf"{DAY_NUMBER}(?=\s)")
YEARMONTH = re.compile(rf"(?:(?:{YEAR})年?\s*)?{MONTH}\s*月(?:の)?(?:予定|日程|開催日|スケジュール|イベント)?", re.I)
YEAR_HEADING = re.compile(rf"{YEAR}年")
RANGE = re.compile(r"\s*(?:[〜~–−-]|から|より)\s*")
LIST = re.compile(r"\s*[・、,]\s*")
WEEKDAY = re.compile(
    r"\s*(?:\(\s*([月火水木金土日])(?:曜(?:日)?)?\s*\)|"
    r"([月火水木金土日])(?:曜(?:日)?|(?![一-龯]))|"
    r"\(?\s*(mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)\b\)?)",
    re.I,
)
AFTER_TIME_WEEKDAY = re.compile(r"\s+\d{1,2}:\d{2}\s*(?=\()")
WEEKDAY_ONLY = re.compile(r"\(([月火水木金土日])(?:曜(?:日)?)?\)|([月火水木金土日])曜(?:日)?")


def normalized(text):
    return unicodedata.normalize("NFKC", text)


def explicit_year(match):
    values = match.groupdict()
    if year := values.get("year") or values.get("compact"):
        return int(year)
    if era := values.get("era") or values.get("reiwa"):
        return 2018 + (1 if era == "元" else int(era))
    return None


def calendar_date(year, month, day):
    try:
        return date(year, month, day)
    except ValueError:
        return None


class DateToken(NamedTuple):
    start: int
    end: int
    year: int | None
    month: int | None
    day: int
    weekday: int | None


def date_token(line, match, year=None, month=None):
    end = match.end()
    clock = AFTER_TIME_WEEKDAY.match(line, end)
    week = WEEKDAY.match(line, clock.end() if clock else end)
    weekday = None
    if week:
        weekday = ("月火水木金土日".index(week[1] or week[2]) if week[1] or week[2]
                   else ("mon", "tue", "wed", "thu", "fri", "sat", "sun").index(week[3][:3].lower()))
        end = week.end()
    number = match["day"]
    return DateToken(match.start(), end, explicit_year(match) or year,
                     int(match.groupdict().get("month") or month or 0) or None, int(number), weekday)


class DateReference(NamedTuple):
    first: DateToken
    last: DateToken
    weekdays_only: bool = False

    @property
    def start(self):
        return self.first.start

    @property
    def end(self):
        return self.last.end

    def bounds(self, year):
        first, last = self.first, self.last
        if first.month is None or last.month is None:
            return None, None
        crosses_year = (first.month, first.day) > (last.month, last.day)
        first_year = first.year or (last.year - crosses_year if last.year else year)
        last_year = last.year or first_year + crosses_year
        return calendar_date(first_year, first.month, first.day), calendar_date(last_year, last.month, last.day)

    def match(self, day):
        """Return whether the calendar date and the attached weekdays agree."""
        first, last = self.first, self.last
        if first == last:
            matches = (first.day == day.day and first.month in (None, day.month)
                       and first.year in (None, day.year))
            return matches, first.weekday in (None, day.weekday())
        if first.month is None or last.month is None:
            matches = first.day <= day.day <= last.day
            weeks = all(token.weekday in (None, bound.weekday()) for token in (first, last)
                        if (bound := calendar_date(day.year, day.month, token.day)))
            return matches, weeks and (not self.weekdays_only or day.weekday() < 5)
        for year in (day.year, day.year - 1):
            start, end = self.bounds(year)
            if start and end and start <= day <= end:
                weeks = first.weekday in (None, start.weekday()) and last.weekday in (None, end.weekday())
                return True, weeks and (not self.weekdays_only or day.weekday() < 5)
        return False, True

    def seen_days(self):
        """Represent yearless dates conservatively as month/day markers."""
        if self.first.month is None or self.last.month is None:
            return
        explicit = self.first.year or self.last.year
        start, end = self.bounds(2000)
        if start and end:
            for offset in range(min((end - start).days + 1, 366)):
                value = (start + timedelta(days=offset)).isoformat()
                yield value if explicit else value[5:]


def date_references(line, *, context=(None, None), allow_day_only=False, leading_day=False):
    """Find complete dates, inherited month/day lists, and inclusive date ranges."""
    year, month = context
    tokens = [date_token(line, match, year) for match in DATE_TOKEN.finditer(line)]
    if allow_day_only:
        bare = BARE_DAY.fullmatch(line)
        if not bare and leading_day:
            bare = LEADING_DAY.match(line)
        matches = [bare] if bare else DAY_ONLY.finditer(line)
        tokens.extend(date_token(line, match, year, month) for match in matches
                      if not any(match.start() < token.end and token.start < match.end() for token in tokens))
    cursor = 0
    for token in sorted(tokens):
        if token.start < cursor:
            continue
        last = token
        for link in (RANGE, LIST):
            if not (separator := link.match(line, token.end)):
                continue
            after = separator.end()
            if endpoint := DATE_TOKEN.match(line, after):
                if link is RANGE:
                    last = date_token(line, endpoint, year)
            elif endpoint := DAY_ONLY.match(line, after) or ABBREVIATED_DAY.match(line, after):
                last = date_token(line, endpoint, token.year if link is LIST else None, token.month)
            if last != token:
                break
        if last != token and link is RANGE:
            yield DateReference(token, last, bool(re.match(r"\s*の?平日", line[last.end:])))
            cursor = last.end
        elif last != token:
            # Preserve month context for additional abbreviated list entries.
            yield DateReference(token, token)
            while True:
                yield DateReference(last, last)
                more = LIST.match(line, last.end)
                if not more or not (endpoint := DAY_ONLY.match(line, more.end()) or ABBREVIATED_DAY.match(line, more.end())):
                    break
                last = date_token(line, endpoint, token.year, token.month)
            cursor = last.end
        else:
            yield DateReference(token, token)
            cursor = token.end


def heading_context(headings):
    year = month = None
    for heading in headings:
        if match := YEARMONTH.fullmatch(heading.strip()):
            year, month = explicit_year(match) or year, int(match["month"])
        elif match := YEAR_HEADING.fullmatch(heading.strip()):
            year, month = explicit_year(match), None
    return year, month


def evidence_date_check(line, day):
    line = normalized(line).strip()
    references = list(date_references(line, allow_day_only=True))
    # Complete dates take precedence over isolated numbers elsewhere in the sentence.
    full = [ref for ref in references if ref.first.month is not None or ref.last.month is not None]
    if full:
        references = full
    if not references:
        months = list(re.finditer(r"(?<![\dヵかカ])(?:1[0-2]|0?[1-9])(?=\s*月(?!曜|間|額|目))", line))
        if len({int(match[0]) for match in months}) == 1 and int(months[0][0]) != day.month:
            return "evidence_date", False
        weeks = {"月火水木金土日".index(match[1] or match[2]) for match in WEEKDAY_ONLY.finditer(line)}
        return ("evidence_weekday" if len(weeks) == 1 and day.weekday() not in weeks else None), not months
    matches = [agree for ref in references for matches, agree in [ref.match(day)] if matches]
    if not matches:
        return "evidence_date", not full
    return (None if all(matches) else "evidence_weekday"), not full
