"""Distinguish scheduled programs from recurring reservation slots."""

from collections import defaultdict
from datetime import date, timedelta
from functools import lru_cache
import re

from .event_details import ACTIVITY_HEADING, GENERIC, NO_PROGRAM_CONTENT
from .reviewed_dates import date_references, normalized

WEEKDAY = re.compile(r"[月火水木金土日]曜(?:日)?|\([月火水木金土日](?:・[月火水木金土日])*\)|"
                     r"(?<![a-z])(?:mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|fri(?:day)?|"
                     r"sat(?:urday)?|sun(?:day)?)(?![a-z])")
ORDINAL = re.compile(r"(?:第)?[0-9一二三四五六七八九十百]+(?:回目?|弾|部)|(?:no\.?|#)\s*[0-9]+")
WINDOW_DAYS = 28
MIN_DAYS = 10


def recurrence_title(text):
    text = normalized(text).casefold()
    for ref in reversed(list(date_references(text))):
        text = text[:ref.start] + " " + text[ref.end:]
    text = ORDINAL.sub("", WEEKDAY.sub("", text))
    return "".join(char for char in text if char.isalnum() and not char.isdecimal())


def nth_monday(year, month, nth):
    first = date(year, month, 1)
    return first + timedelta(days=(-first.weekday()) % 7 + 7 * (nth - 1))


@lru_cache
def japanese_holidays(year):
    # The current holiday calendar applies from 2022 onward. Equinox dates
    # follow the standard approximation for the upcoming school calendar.
    if not 2022 <= year <= 2099:
        return frozenset()
    holidays = {date(year, month, day) for month, day in (
        (1, 1), (2, 11), (2, 23), (4, 29), (5, 3), (5, 4), (5, 5),
        (8, 11), (11, 3), (11, 23),
    )}
    holidays.update(nth_monday(year, month, nth) for month, nth in ((1, 2), (7, 3), (9, 3), (10, 2)))
    since_1980 = year - 1980
    for month, base in ((3, 20.8431), (9, 23.2488)):
        holidays.add(date(year, month, int(base + 0.242194 * since_1980 - since_1980 // 4)))
    national = sorted(holidays)
    one_day = timedelta(days=1)
    for earlier, later in zip(national, national[1:]):
        if (later - earlier).days == 2 and (earlier + one_day).weekday() != 6:
            holidays.add(earlier + one_day)
    for holiday in national:
        if holiday.weekday() == 6:
            substitute = holiday + one_day
            while substitute in holidays:
                substitute += one_day
            holidays.add(substitute)
    return frozenset(holidays)


def weekend_or_holiday(day):
    return day.weekday() >= 5 or day in japanese_holidays(day.year)


def frequent_days(days):
    days = sorted(set(days))
    return any((last - first).days < WINDOW_DAYS
               for first, last in zip(days, days[MIN_DAYS - 1:]))


def program_names(texts):
    return {
        recurrence_title(text) for text in texts
        if not any(pattern.search(text) for pattern in (GENERIC, ACTIVITY_HEADING, NO_PROGRAM_CONTENT))
    } - {""}


def recurring_slot_indices(items):
    groups = defaultdict(list)
    for index, (raw, session) in enumerate(items):
        if key := recurrence_title(session["name"]):
            texts = raw.get("verified_activities", [item["text"] for item in session.get("activities", [])])
            groups[key].append((index, raw.get("type"), date.fromisoformat(session["date"]), texts))
    excluded = set()
    for group in groups.values():
        if not frequent_days(day for _, _, day, _ in group):
            continue
        open_days = {day for _, kind, day, _ in group if kind == "open_campus"}
        weekend_open_campus = bool(open_days) and 2 * sum(map(weekend_or_holiday, open_days)) >= len(open_days)
        activity_days = defaultdict(set)
        programs = {}
        for index, _, day, texts in group:
            programs[index] = program_names(texts)
            for program in programs[index]:
                activity_days[program].add(day)
        for index, kind, _, _ in group:
            if kind == "trial_class" or (kind == "open_campus" and weekend_open_campus):
                continue
            if any(len(activity_days[program]) == 1 for program in programs[index]):
                continue
            excluded.add(index)
    return excluded
