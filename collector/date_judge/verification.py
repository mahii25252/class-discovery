"""Deterministic checks around a local-model answer."""

from datetime import date
import re

from ..reviewed_dates import date_references, evidence_date_check
from ..schedule import ANCILLARY, HIGH, JUNIOR, campus_excluded, exclusion_reason
from ..schedule_html import AUDIENCE_LABEL
from .candidates import EVENT, name_key, nearby_clock

YOUNG = re.compile(r"小学(?:生|[1-6一二三四五六]年生)\s*(?:向け|が?対象|限定|のみ|の方)|"
                   r"対象(?:者)?\s*[:：]?\s*小学(?:生|[1-6一二三四五六]年生)|"
                   r"(?<![\d中高])(?:新\s*)?[1-6一二三四五六](?:\s*[・、,~〜～−-]\s*(?:新\s*)?[1-6一二三四五六])?\s*年生\s*(?:向け|が?対象|限定|のみ)|中学(?:校|部)?(?:の|\s)*(?:入試|受験)")
MIXED = re.compile(r"中学生|高校生|中学[1-3一二三]年生|中高(?:合同|共通)|(?:高校|高等学校)(?:向け|対象|合同)")
APPLICATION_ROLE = re.compile(r"(?:申[し]?込(?:み)?|出願|エントリ[ーｰ]|予約|受付|入学手続)(?:受付)?(?:期間|開始日?|終了日?|締[め]?切(?:り)?|期限|日程)|"
                               r"(?:入試|試験)(?:日程|日時|日|期間)|(?:(?:一般|推薦)(?:入試|選抜)|入学試験|学力試験|合格発表)(?!\s*(?:説明|対策|相談|見学))")
APPLICATION_LABEL = re.compile(r"(?:申[し]?込(?:み)?|出願|エントリ[ーｰ])\s*[:：]?")
ROLE_SUFFIX = re.compile(r"[\s:：・、。()（）【】\[\]の日時日付は予定]*")
VENUE = re.compile(r"^(?:開催)?(?:会場|場所|校舎|キャンパス)\s*[:：]?\s*")
CAMPUS = re.compile(r"([一-龯々ぁ-んァ-ヶA-Za-z]{2,14}?)(?:キャンパス|校舎|校(?![生内外舎]))")
BRACKETS = re.compile(r"【([^】]{2,16})】|\[([^\]]{2,16})\]")
JOINT = re.compile(r"(?:全|両|各)(?:校舎|校|キャンパス).{0,8}(?:合同|共通|対象)|合同開催|オンライン|会場未定")
OTHER_ONLY = re.compile(r"(?:別|他の?|系列の?)(?:校舎|キャンパス|系列校|学校|校)(?:のみ|限定)")
SPACES = re.compile(r"^\s*[:：・、。()（）【】\[\]]*\s*")
GENERIC_CAMPUSES = {"中央", "メイン", "本部", "本校", "東西", "南北"}
GRADUATE = re.compile(r"大学院|研究科")
TITLE_SPLIT = re.compile(r"\s*[|｜–—]\s*|\s+[-－]\s+")
YEAR_IN_TEXT = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)|令和\s*(?:元|\d{1,2})|R\s*\d{1,2}", re.I)


def _years(text):
    values = set()
    for match in YEAR_IN_TEXT.finditer(text):
        value = match[0].replace(" ", "").upper()
        if value.startswith("令和"):
            values.add(2018 + (1 if value[2:] == "元" else int(value[2:])))
        elif value.startswith("R"):
            values.add(2018 + int(value[1:]))
        else:
            values.add(int(value))
    return values


def _other_school(item, school, aliases=()):
    own_code = school.get("code")
    own = {name_key(school.get("name", ""))}
    for alias, codes in aliases:
        if own_code in codes:
            own.add(name_key(alias))
    for text in (item.line, *(item.headings[-1:] or ())):
        haystack = name_key(text)
        if any(value and value in haystack for value in own):
            continue
        for alias, codes in aliases:
            alias_key = name_key(alias)
            if alias_key and alias_key in haystack and own_code not in codes and any(code != own_code for code in codes):
                return True
    return False


def _new_rule_exclusion(item, day, school, aliases=()):
    target = date.fromisoformat(day) if isinstance(day, str) else day
    chunks = (item.line, *item.headings[-1:], *item.before, *item.after)
    school_year = target.year if target.month >= 4 else target.year - 1
    years = {year for text in chunks for year in _years(text)}
    if years and not years & {school_year, school_year + 1, school_year + 2}:
        return "wrong_year"
    date_reason, _ = evidence_date_check(item.line, target)
    if date_reason == "evidence_weekday":
        return "wrong_weekday"
    if _other_school(item, school, aliases):
        return "other_school"
    return None


def _city_forms(city):
    parts = [city, *re.findall(r".+?[市区町村](?=.+[区]$)|[^市]+区$|.+[市町村]$", city or "")]
    return {value for part in parts for value in (part, part[:-1] if part.endswith(tuple("市区町村")) else part) if len(value) >= 2}


def _labeled_neighbors(item, label):
    before, after = [], []
    for source, collected in ((reversed(item.before), before), (item.after, after)):
        for line in source:
            if next(date_references(line), None):
                break
            collected.append(line)
    for lines in (list(reversed(before)), after):
        for index, line in enumerate(lines):
            if match := label.match(line):
                value = line[match.end():].strip()
                yield value or (lines[index + 1] if index + 1 < len(lines) else "")


def _wrong_campus(item, school):
    address = school.get("address", "")
    known = _city_forms(school.get("municipality") or address)
    expected = _city_forms(school.get("municipality") or address)
    venues = tuple(_labeled_neighbors(item, VENUE))
    for text, labels in ((" ".join((item.local, *venues)), venues), *((h, ()) for h in reversed(item.headings))):
        if JOINT.search(text):
            return False
        if OTHER_ONLY.search(text):
            return True
        raw = set(CAMPUS.findall(text)) | {a or b for a, b in BRACKETS.findall(text)} | set(labels)
        tagged = (raw & (known | expected)) - GENERIC_CAMPUSES
        if tagged:
            return all(place not in school.get("name", "") and place not in expected
                       and campus_excluded({"schedule_campus": place + "キャンパス"}, address)
                       for place in tagged)
    return False


def _exclude(item, day, school, aliases):
    if reason := _new_rule_exclusion(item, day, school, aliases):
        return reason
    left = item.line[item.left:item.start]
    after = item.line[item.end:item.right]
    before_role = (any(ROLE_SUFFIX.fullmatch(left[match.end():]) for match in APPLICATION_ROLE.finditer(left))
                   or APPLICATION_LABEL.fullmatch(left.strip(" 【】[]")))
    after_role = APPLICATION_ROLE.match(SPACES.sub("", after)) and not EVENT.search(left)
    role_heading = False
    if not EVENT.search(item.local):
        for candidate in reversed(item.headings):
            label = candidate.strip(" 【】[]:：")
            if APPLICATION_ROLE.fullmatch(label) or APPLICATION_LABEL.fullmatch(label):
                role_heading = True
                break
            if EVENT.search(label):
                break
    if before_role or after_role or role_heading:
        return "administrative_date"
    proof = (item.local, (item.headings[-1] if item.headings else "",), "", "", item.start - item.left,
             item.end - item.left, len(item.local), True)
    existing = exclusion_reason({"date": day, "start": None}, school.get("kind", "high_school"), proof)
    if existing in {"notice_or_deadline", "entrance_date"} and not EVENT.search(item.local):
        return "administrative_date"
    nearby = tuple(_labeled_neighbors(item, AUDIENCE_LABEL))
    for related in ((item.local, *nearby), *((h,) for h in reversed(item.headings))):
        if any(HIGH.search(text) or MIXED.search(text) for text in related):
            break
        if any((YOUNG.search(text) or JUNIOR.search(text)) and not ANCILLARY.search(text) for text in related):
            return "junior_only"
    return "other_campus" if _wrong_campus(item, school) else None


def verify(name, start, excerpt, day, school, aliases=()):
    if name is None:
        return False, None, ["model_null"]
    key = name_key(name)
    title, *lines = excerpt.text.splitlines()
    lines.insert(0, title.removeprefix("タイトル: "))
    if not key or not any(key in name_key(line) for line in lines):
        return False, None, ["name_not_in_excerpt"]
    # The part of the page title before the site name says whose event the page lists.
    page = TITLE_SPLIT.split(lines[0], 1)[0]
    if GRADUATE.search(page):
        return False, None, ["graduate_school"]
    if JUNIOR.search(page) and not HIGH.search(page):
        return False, None, ["junior_only"]
    direct = [item for item in excerpt.occurrences if any(key in name_key(text) for text in (item.local, *item.headings[-1:]))]
    relevant = direct or excerpt.occurrences
    reasons = [_exclude(item, day, school, aliases) for item in relevant]
    if reasons and all(reasons):
        return False, None, sorted(set(reasons))
    if not (EVENT.search(name_key(name)) or any(EVENT.search(item.line) or any(EVENT.search(heading) for heading in item.headings[-1:])
                                             for item, reason in zip(relevant, reasons) if reason is None)):
        return False, None, ["event_word_missing"]
    if start is not None and not any(nearby_clock(line, start) for line in lines):
        return True, None, ["start_not_in_excerpt"]
    return True, start, []
