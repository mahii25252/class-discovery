"""Evidence used after the existing schedule selection has run."""

from datetime import date
import re

from .sources import APPLICATION, CLOCK, EVENT, EVENT_DATE_CUE, FULL_DATE, WEEKDAY, calendar_date, event_timing

NOTICE = re.compile(r"^(?:\s*:)?\s*まで(?:に)?[^。]{0,45}(?:お知らせ|連絡|掲載|通知|申[し]?込|予約)|^\s*(?:より|から)\s*(?:お?申[し]?込[み]?(?:いただけます|できます|を受け付け|開始)|予約(?:開始|可能))")
BOOKING = re.compile(r"申[し]?込|予約")
PERIOD = re.compile(r"配信期間|視聴期間|動画(?:の)?(?:視聴|配信)\s*[:：]|視聴(?:期限|終了)")
LIVE = re.compile(r"(?:来場|対面)(?:型|日程|開催)")
REPORT = re.compile(r"(?:開催|実施)(?:レポート|報告)(?!への|はこちら)")
FORWARD = re.compile(r"次回|今後の(?:開催|日程)|開催します|開催予定")
COMPLETED = re.compile(rf"^\s*(?:に\s*)?[、,]?\s*(?:[^、。!?]{{0,24}}(?:{EVENT.pattern})(?:を|が)\s*)?(?:開催|実施)しました")
PAST_REFERENCE = re.compile(r"昨年|昨年度|前年|前回|以前|過去|別の回")
JUNIOR = re.compile(r"[\[(]中学(?:校|部)?[\])]|中学(?:校|部)?(?:の|\s)*(?:20\d{2}年度)?(?:入試|説明会|受験|募集|オープン)|小学(?:生|[1-6一二三四五六]年生)(?:向け|が?対象|のみ)|(?<![中高\d・])[1-6][~〜][1-6]年生対象|(?<![中高\d・~〜])[1-6]年生(?:向け|対象)")
HIGH = re.compile(r"中[・高]*高(?:校)?(?:合同|共通)|中学.{0,6}高(?:等学校|校)|\[高校\]|高(?:等学校|校|等部)(?:の|\s)*(?:入試|説明会|受験|募集|オープン)|高校(?:生)?(?:向け|対象)|中学(?:校)?[3三]年生(?:向け|対象|と(?:その)?保護者)")
FAIR = re.compile(r"(?:進路|進学|合同)相談会.{0,45}(?:主催|ブース|外部会場|学外会場|出展)")
EXTERNAL_SECTION = re.compile(r"外部(?:で開催|主催)|(?:学外|外部)の(?:説明会|相談会)|(?:合同|会場形式)(?:進学|進路)?(?:説明|相談)会.{0,35}(?:出展|に参加)|(?:進学|進路|入試).{0,8}ブース.{0,8}(?:出展|へお立ち寄り)|合同進路フェア")
OTHER = re.compile(r"受験講習会|クリスマス[・ ]?キャロリング|礼拝行事|ハンドベル定期演奏会|就職相談(?:日|会)|同窓会(?:総会|評議員会)")
ENTRANCE_DATE = re.compile(r"学力試験|試験教科|志願(?:状況|者数|受付|変更)|選抜(?:結果|状況)|合格発表|入学手続期限|(?:一般|推薦)(?:入学)?試験")
FLEXIBLE_VISIT = re.compile(r"個別(?:相談|見学|説明).{0,32}(?:随時|毎日|好きな時間|日程調整|ご相談に応じ)")
ANCILLARY = re.compile(r"付(?:き|の)|つき|併設|併催|同時開催|(?:への|の|に関する)(?:参加)?(?:案内|資料)|も(?:見学|紹介|配布|案内)")
YEAR = re.compile(r"(?<!\d)(20\d{2}|令和\s*\d+)(年度?)?(?![\d度]|(?:年度?)?\s*入[学試])")
ERA_PREFIX = re.compile(r"(令和\s*\d+)年\s*$")
AFTERNOON = re.compile(r"午後\s*([01]?\d)(?=\s*[:時])")
WEEKDAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
START_FIELDS = ("time", "form_time", "reception_time")


def external_event(text):
    return bool((EXTERNAL_SECTION.search(text) or FAIR.search(text))
                and not ANCILLARY.search(text)
                and not re.search(r"(?:本校|本学)主催|主催\s*[:：]?\s*(?:本校|本学)", text))


def marked_year(text, month):
    match = YEAR.search(text)
    if not match or not (match[2] or EVENT.search(text) or YEAR.fullmatch(text)):
        return None
    value = int(match[1].removeprefix("令和").strip())
    return (value + 2018 if value < 100 else value) + (match[2] == "年度" and month <= 3)


def exclusion_reason(row, school_kind, proof):
    if reason := row.get("schedule_reject"):
        return reason
    if row.get("schedule_school_level") == "junior" and school_kind == "high_school":
        return "junior_school"
    if row.get("schedule_junior_audience") and school_kind in {"university", "junior_college", "vocational_school"}:
        return "audience_below_entry_level"
    line, headings, label, page_title, start, end, limit, first = proof
    day = date.fromisoformat(row["date"])
    prefix = line[:start].rsplit("。", 1)[-1] if first else ""
    tail = line[end:limit].split("。", 1)[0]
    local = prefix + line[start:end] + tail
    weekday = WEEKDAY.match(tail)
    after_date = tail[weekday.end():] if weekday else tail
    clock = CLOCK.match(after_date.lstrip())
    after_clock = after_date.lstrip()[clock.end():] if clock else after_date
    range_end = not first and re.search(r"[〜~–−-]\s*$", line[:start])
    period_prefix = line[:start].rsplit("。", 1)[-1] if range_end else prefix
    period = PERIOD.search(period_prefix)
    section_period = next((bool(PERIOD.fullmatch(h)) for h in (label, *reversed(headings))
                           if PERIOD.fullmatch(h) or LIVE.search(h)), False)
    if (period and not (EVENT.search(period_prefix, period.end()) or LIVE.search(local))
            or section_period and not (EVENT.search(local) or LIVE.search(local))):
        return "delivery_period"
    application = APPLICATION.match(after_clock.lstrip())
    if (row["start"] in {"23:59", "24:00"} or NOTICE.search(after_clock)
            or application and BOOKING.search(application[0])
            and not (EVENT_DATE_CUE.search(prefix) or EVENT.search(prefix))):
        return "notice_or_deadline"
    if any(BOOKING.search(text) and APPLICATION.fullmatch(text) for text in (label, *headings[-1:])):
        return "notice_or_deadline"
    if school_kind in {"high_school", "secondary_school"}:
        for text in (local, label, *reversed(headings)):
            if HIGH.search(text):
                break
            if JUNIOR.search(text) and not ANCILLARY.search(text):
                return "junior_school"
        if not any(HIGH.search(text) for text in (local, *headings)) and JUNIOR.search(page_title):
            return "junior_school"
        if school_kind == "high_school" and any(re.fullmatch(r"(?:中高一貫)?6年コース", text)
                                                 for text in headings) and not HIGH.search(local):
            return "junior_school"
    if any(external_event(text) for text in (local, label, *headings)):
        return "external_fair"
    if any(ENTRANCE_DATE.search(text) and not EVENT.search(text) for text in (local, label, *headings[-1:])):
        return "entrance_date"
    if any(FLEXIBLE_VISIT.search(text) for text in (local, label, *headings)):
        return "flexible_appointment"
    for text in (local, label, *reversed(headings)):
        if FORWARD.search(text):
            break
        completed = COMPLETED.match(after_clock) if text == local else None
        report = REPORT.match(prefix) if text == local else REPORT.search(text)
        if report or (completed and not PAST_REFERENCE.search(completed[0])):
            return "past_report"
        if EVENT.search(text):
            break
        if not ANCILLARY.search(text):
            if OTHER.search(text):
                return "other_activity"
    if wrong_year(line, start, day, tail, weekday, (local, label, *reversed(headings)), page_title):
        return "wrong_year"
    return None


def weekday_matches(day, weekday):
    expected = weekday[1] or weekday[2] or weekday[3].upper()
    return expected in {"月火水木金土日"[day.weekday()], WEEKDAYS[day.weekday()]}


def wrong_year(line, start, day, tail, weekday, evidence, page_title):
    if FULL_DATE.match(line, start):
        return bool(weekday and not weekday_matches(day, weekday))
    if era := ERA_PREFIX.search(line[:start]):
        return marked_year(era[0], day.month) != day.year or bool(weekday and not weekday_matches(day, weekday))
    # A spaced 日 can be the date suffix before a parenthesized weekday.
    suffix = re.match(r"\s+日\s*(?=\()", tail)
    written_weekday = (WEEKDAY.match(tail[suffix.end():]) if suffix else None) or weekday
    if not written_weekday:
        return False
    for text in evidence:
        if (year := marked_year(text, day.month)) is not None:
            if year >= day.year or not (EVENT.search(text) or YEAR.fullmatch(text)):
                return False
            old_day = calendar_date(year, day.month, day.day)
            return old_day is not None and weekday_matches(old_day, written_weekday)
    if not weekday:
        return False
    page_year = marked_year(page_title, day.month) if EVENT.search(page_title) else None
    old_day = calendar_date(page_year, day.month, day.day) if page_year and page_year < day.year - 1 else None
    return old_day is not None and old_day.weekday() == day.weekday() and weekday_matches(old_day, written_weekday)


def matching_candidates(event, candidates):
    start = (event.get("time") or event.get("form_time") or "").split("〜", 1)[0] or None
    urls = set(event.get("source_urls") or [event.get("official_url")])
    rows = [row for row in candidates.get(event.get("date"), ())
            if (not any(urls) or row["url"] in urls)
            and (not row["venue"] or not event.get("venue") or row["venue"] == event["venue"])]
    matched = [row for row in rows if row["start"] == start]
    if start and matched and {row["start"] for row in rows if row["start"]} == {start}:
        matched.extend(row for row in rows if not row["start"])
    return matched


def wrong_clock(row, field, value):
    evidence = row.get("time_evidence", "")
    adjusted = AFTERNOON.sub(lambda m: str(int(m[1]) + 12) if int(m[1]) < 12 else m[0], evidence)
    return adjusted != evidence and event_timing(adjusted, from_form=row["form"]).get(field) != value


def campus_excluded(row, address):
    campus = row.get("schedule_campus")
    if not address or row.get("schedule_online"):
        return False
    if other_address := row.get("schedule_partner_location"):
        city = re.match(r"(?:東京都|北海道|京都府|大阪府|.{2,3}県)([^\d]{1,14}?[市区町村])", other_address)
        if city and city[1] not in address:
            return True
    if not campus:
        return False
    location = re.sub(r"(?:キャンパス|校舎)$", "", campus)
    if location in {"本部", "本校", "中央", "メイン"}:
        return False
    # A prefecture name by itself does not identify a venue within that prefecture.
    local_address = re.sub(r"^(?:東京都|北海道|京都府|大阪府|.{2,3}県)", "", address)
    return location not in local_address


def scoped_rows(rows):
    """A campus-specific row is stronger evidence than its site-wide summary."""
    scoped = [row for row in rows if row.get("schedule_campus")]
    return scoped or rows


def review_schedule(events, candidates, school_kind, address=""):
    kept, excluded = [], []
    for event in events:
        rows = scoped_rows(matching_candidates(event, candidates))
        reasons = [{"other_campus"} if campus_excluded(row, address) else
                   {exclusion_reason(row, school_kind, proof) for proof in row.get("schedule_proof", ())}
                   for row in rows]
        if reasons and all(reason and None not in reason for reason in reasons):
            excluded.append({"id": event["id"], "date": event["date"], "time": event.get("time"),
                             "reasons": sorted(set().union(*reasons))})
            continue
        corrected = {}
        for field in START_FIELDS:
            if value := event.get(field):
                timed = [row for row in rows if row.get(field) == value]
                if timed and all(wrong_clock(row, field, value) for row in timed):
                    corrected[field] = None
        kept.append({**event, **corrected} if corrected else event)
    return {"events": kept, **({"schedule_exclusions": excluded} if excluded else {})}
