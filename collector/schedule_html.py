"""Read dates and times within HTML schedule rows, cards and sections."""

from collections import Counter, defaultdict
from datetime import timedelta
import re

from .schedule import ENTRANCE_DATE, FLEXIBLE_VISIT, HIGH, JUNIOR, external_event, marked_year, weekday_matches
from .sources import (
    CLOCK, EVENT, FULL_DATE, TABLE_DAY, WEEKDAY,
    clock_value, date_spans, deadline_options, status_from_line,
)

EVENT_TITLE = re.compile(
    EVENT.pattern + r"|open[ -]+(?:campus|school)|(?:入試|入学|大学|学校)(?:説明見学|説明|見学)会"
    r"|説明相談会|授業見学(?:会)?|(?:グループ|プライベート|[\w一-龯]+型)OC", re.I,
)
SCHEDULE_LABEL = re.compile(r"日程|スケジュール|\bschedule\b|次回開催|開催日", re.I)
SECTION_STOP = re.compile(
    r"動画(?:配信|公開)|オンデマンド|視聴期間|開催レポート|開催報告|過去の|出願(?:期間|日程|案内)"
    r"|合格発表|外部(?:で開催|主催)|学外(?:会場|イベント)|(?:講座|講習会|対策セミナー)"
    r"|(?:(?:参加・?)?対象者|募集要項|アクセス|注意事項)$"
)
DATE_ROLE = re.compile(r"受付(?:開始|時間)|申込|申し込|締切|〆切|出願|更新|投稿日|掲載|公開期間|配信|集合|前日|終了|解散")
DATE_ONLY_PREFIX = re.compile(r"^[\s・●★【\[(]*?(?:(?:第\s*\d+\s*回|日時|日程|開催日時?|実施日時?|次回は)\s*[】\]:：]?\s*)?$")
DURATION = re.compile(r"前日|集合|迎え|送迎|出発|所要|受付|到着|終了|解散|締切|申込|予約")
SLOT_LABEL = re.compile(r"(?:午前|午後|AM|PM)\s*(?:の\s*(?:部|回)|コース)\s*[:：.・]*|(?:第\s*)?\d+\s*(?:部|回)\s*[:：.・]*", re.I)
SLOT_PREFIX = re.compile(r"^[\s*・①-⑳]*(?:\d[.)、:]\s+)?\s*(?:(?:開催|開始|開演)(?:時間|時刻)?\s*[:：]?\s*)?")
RANGE = re.compile(r"\s*[~〜–−-]\s*")
TIME_CELL = re.compile(r"(?:開催|実施)?(?:時間帯?|時刻)|開始(?:時間|時刻)?")
VENUE_CELL = re.compile(r"(?:開催)?(?:会場|場所)")
CAMPUS = re.compile(r"^([^\s()。、・:/]{1,18})(?:キャンパス|校舎)$")
YEAR_LINE = re.compile(r"^(?:20\d{2}|令和\s*\d+)(?:年度?)?$")
YEAR_DATE = re.compile(r"(?<!\d)(20\d{2})\s+(?=\d{1,2}\s*[/月.])")
ERA_DATE = re.compile(r"令和\s*(\d+)\s*年\s*(?=\d{1,2}\s*月)")
DATE_TOKEN = re.compile(r"(?<![\d:])(\d{1,2})\s*[月/.]\s*\d{1,2}\s*日?|(?<=20\d\d-)(\d{1,2})-\d{1,2}(?!\d)")
SESSION_TIME = re.compile(r"^(?:※\s*)?(?:(?:開催|実施)(?:時刻|時間)(?:は|\s*[:：])|(?:時刻|時間)\s*[:：])\s*")
REGISTRATION = re.compile(r"申込締切|申込期限|参加申込|参加申し込|お申し込|お申込|〆切|締切|まで(?:に|\s*申)")
ONLINE_EVENT = re.compile(r"オンライン(?:の|で行う|開催|形式|型|専用|体験)|オンラインで.{0,12}(?:実施|参加)|zoom(?:を使用|開催)", re.I)
POSTAL_CAMPUS = re.compile(r"〒\s*\d{3}-\d{4}\s*(\S+)")
AUDIENCE_LABEL = re.compile(r"^[【\[]?対\s*象(?:者)?\s*[】\]:：]?")
ELEMENTARY = re.compile(r"小学(?:生|[1-6一二三四五六])|小[1-6](?=[~〜、・])")
SECONDARY = re.compile(r"中学|中[1-3一二三]|中高|高校|高等学")
HIGHER = re.compile(r"高校|高等学|中高")
SESSION_PHASE = re.compile(r"^[【\[]?(午前|午後)(?:の(?:部|回)|コース)")
DEADLINE_HEADER = re.compile(r"^(?:参加)?(?:お?申[し]?込[み]?|予約)(?:期間|締[め]?切(?:り)?|期限)(?:日)?\s*[:：]?$")
DATE_HEADER = re.compile(r"^[※◎●【\s]*(?:(?:開催|実施)(?:日程|日時|日)|日程|日時)[】:\s]*$")
TIME_AFTER_LABEL = re.compile(r"^(?:体験|学校説明会|授業見学|(?:各)?コース\s*[A-Z])\s*[:：]?\s*(?=\d{1,2}[時:])")
ELEMENTARY_ADDRESS = re.compile(r"小学生(?:の(?:方|みなさん|皆さん)|を対象)|小学[1-6](?:[~〜・][1-6])?年生(?:と|対象|のみ)")
SEPARATE_SESSIONS = re.compile(r"[2-9二三四五六七八九]部制|(?:午前|午後)・(?:午前|午後)の?部")
TRACK = re.compile(r"第[1-9一二三四五六七八九]部|午前の部|午後の部")
PROGRAM_OPEN = re.compile(r"(?:開会|開始|全体説明|学校説明|オープニング)(?:式|会)?")
PARTNER_SCHOOL = re.compile(r"高等学院|サポート校|学習センター|(?:教室|校舎)$")
PROGRAM_PHASE = re.compile(r"全体説明|学科別説明|希望学科|相談ブース|施設見学")
PRIVATE_ONLY = re.compile(r"^[\s・、/()]*個別(?:相談|見学)会?(?!.*(?:学校説明会|体験授業|オープンキャンパス))")


def section_labels(page):
    result = {}
    label, scope = "", ()
    for i, block in enumerate(page.blocks):
        headings = page.block_headings[i]
        if headings != scope:
            label, scope = "", headings
        if DEADLINE_HEADER.fullmatch(block) or DATE_HEADER.fullmatch(block):
            label = block
        elif label and not DATE_TOKEN.search(block):
            label = ""
        result[i] = label
    return result


def audience_sections(page):
    result = defaultdict(dict)
    for i, block in enumerate(page.blocks):
        scope = page.block_headings[i]
        match = AUDIENCE_LABEL.match(block)
        if match:
            texts = [block[match.end():]]
            if not texts[0].strip():
                texts += [page.blocks[j] for j in range(i + 1, min(i + 3, len(page.blocks)))
                          if page.block_headings[j] == scope
                          and (SESSION_PHASE.match(page.blocks[j]) or not DATE_TOKEN.search(page.blocks[j]))]
        elif len(scope) > 1 and ELEMENTARY_ADDRESS.search(block):
            texts = [block]
        else:
            continue
        for text in texts:
            if ELEMENTARY.search(text) or SECONDARY.search(text):
                phase = SESSION_PHASE.match(text)
                result[scope][phase[1] if phase else ""] = text
    return result


def campus_titles(page):
    return {heading for scope in page.block_headings for heading in scope
            if CAMPUS.fullmatch(heading) and not EVENT_TITLE.search(heading)}


def bind_schedule_evidence(rows, page):
    """Attach scope evidence while preserving the legacy candidate fingerprint."""
    titles = campus_titles(page)
    online_sections = {headings for line, headings in zip(page.blocks, page.block_headings)
                     for heading in titles.intersection(headings)
                     if ONLINE_EVENT.search(line) and DATE_TOKEN.search(headings[-1])
                     and not re.search(r"対面|来校|来場|も(?:同時|開催|参加)", line)}
    physical = {line for line in page.blocks if CAMPUS.fullmatch(line) and not EVENT_TITLE.search(line)}
    postal = {page.blocks[i - 1] for i, line in enumerate(page.blocks)
              if i and POSTAL_CAMPUS.search(line) and page.blocks[i - 1] in physical}
    indices = defaultdict(list)
    for i, (block, scope) in enumerate(zip(page.blocks, page.block_headings)):
        indices[schedule_text(block), scope].append(i)
    audiences = audience_sections(page)
    roles = section_labels(page)
    page_title = page.blocks[0] if page.blocks else ""
    junior_sections = {heading for scope in page.block_headings for heading in scope[-1:]
                       if JUNIOR.search(heading) and not HIGH.search(heading)}
    junior_page = bool(re.search(r"\|\s*中学校\s*\|", page_title) or (
        re.search(r"中学(?:校)?[・\s]*高等学校", page_title) and len(junior_sections) >= 2
        and any(re.search(r"中学(?:校)?入試", line) for line in page.blocks)
        and not any(HIGH.search(line) for line in page.blocks)
    ))
    partner_locations = {scope: match[1] for block, scope in zip(page.blocks, page.block_headings)
                         if scope and PARTNER_SCHOOL.search(scope[-1]) and (match := POSTAL_CAMPUS.search(block))}
    result = []
    for row in rows:
        headings = tuple(row.get("headings", ()))
        proof_indices = ({row["schedule_index"]} if "schedule_index" in row else
                         {index for proof in row.get("schedule_proof", ())
                          for index in indices[schedule_text(proof[0]), headings]})
        roles_here = {roles[i] for i in proof_indices}
        if roles_here and all(DEADLINE_HEADER.fullmatch(label) for label in roles_here):
            row = {**row, "schedule_reject": "notice_or_deadline"}
        audience = next((audiences[headings[:size]] for size in range(len(headings), 0, -1)
                         if headings[:size] in audiences), {})
        clock = row.get("start")
        phase = ("午前" if clock < "12:00" else "午後") if clock else ""
        for section in (audience.get(""), audience.get(phase)):
            if section and ELEMENTARY.search(section):
                if not SECONDARY.search(section):
                    row = {**row, "schedule_reject": "elementary_only"}
                elif not HIGHER.search(section):
                    row = {**row, "schedule_junior_audience": True}
        if any(external_event(text) for text in (*headings, *(page.blocks[i] for i in proof_indices))):
            row = {**row, "schedule_reject": "external_fair"}
        if any(ENTRANCE_DATE.search(page.blocks[i]) and not EVENT_TITLE.search(page.blocks[i])
               for i in proof_indices):
            row = {**row, "schedule_reject": "entrance_date"}
        if any(FLEXIBLE_VISIT.search(text) for text in (*headings, *(page.blocks[i] for i in proof_indices))):
            row = {**row, "schedule_reject": "flexible_appointment"}
        if any(i + 1 < len(page.blocks) and page.block_headings[i + 1] != headings
               and page.block_headings[i + 1][-1:] == (page.blocks[i + 1],)
               and FLEXIBLE_VISIT.search(page.blocks[i + 1])
               and page.block_paths[i][:len(page.block_paths[i + 1]) - 1] == page.block_paths[i + 1][:-1]
               for i in proof_indices if len(page.block_paths[i]) > 1):
            row = {**row, "schedule_reject": "flexible_appointment"}
        if junior_page and not any(HIGH.search(text) for text in (row["evidence"], *headings[-2:])):
            row = {**row, "schedule_junior_audience": True, "schedule_school_level": "junior"}
        campus = next((heading for heading in reversed(headings) if heading in titles), None) if len(titles) >= 2 else None
        if not campus and page_title.count("|") >= 2:
            # Regional admissions microsites normally identify their location in the title
            # and repeat it in the access directions.
            suffix = page_title.rsplit("|", 1)[-1].strip()
            if re.fullmatch(r"[一-龯ぁ-ん]{2,8}", suffix) and any(
                suffix + "駅" in block and re.search(r"徒歩|出口|改札", block) for block in page.blocks
            ):
                campus = suffix + "キャンパス"
        if not campus and physical:
            nearby = set()
            for proof in row.get("schedule_proof", ()):
                for index in indices[schedule_text(proof[0]), headings]:
                    for other in range(index + 1, min(index + 6, len(page.blocks))):
                        text = page.blocks[other]
                        if page.block_headings[other] != headings or DATE_TOKEN.search(text):
                            break
                        if text in physical and page.blocks[other - 1] in {"会場", "開催場所", "開催キャンパス", "場所"}:
                            nearby.add(text)
            if len(nearby) == 1:
                campus = nearby.pop()
            elif len(postal) == len(physical) == 1:
                campus = next(iter(postal))
        if campus:
            row = {**row, "schedule_campus": campus, "schedule_online": headings in online_sections}
        partner = next((partner_locations[headings[:size]] for size in range(len(headings), 0, -1)
                        if headings[:size] in partner_locations), None)
        if partner:
            row = {**row, "schedule_partner_location": partner}
        result.append(row)
    return result


def schedule_text(text):
    text = YEAR_DATE.sub(r"\1/", text)
    text = ERA_DATE.sub(lambda match: f"{2018 + int(match[1])}年", text)
    text = re.sub(r"^日\s+時\s*(?=:)", "日時", text)
    text = re.sub(r"(月\s*\d{1,2})\s+日(?=\s|\(|$)", r"\1日", text)
    text = re.sub(r"\(\s*([月火水木金土日])(?:\s*[・/][祝休])?\s*\)", r"(\1)", text)
    return re.sub(r"(?<=日)\s+([月火水木金土日])曜日\b", r" (\1)", text)


def asserted_year(text, month):
    if year := marked_year(text, month):
        return year
    if EVENT_TITLE.search(text) or SCHEDULE_LABEL.search(text):
        if match := re.search(r"(?<!\d)(20\d{2})(年度?)?(?!\d)", text):
            return int(match[1]) + (match[2] == "年度" and month <= 3)
    return None


def row_dates(line, today, scopes, previous_year):
    spans = {}
    scopes = tuple(scopes)
    # November/December and January/March can have different calendar years in one section.
    for month in {int(match[1] or match[2]) for match in DATE_TOKEN.finditer(line)}:
        year = next((year for text in scopes if (year := asserted_year(text, month))), None)
        if year is None and previous_year:
            year = asserted_year(previous_year, month)
        for start, finish, day in date_spans(line, today, year, weekday_inference=True):
            if day.month != month:
                continue
            weekday = WEEKDAY.match(line[finish:])
            explicit = FULL_DATE.match(line, start)
            if (weekday and not weekday_matches(day, weekday)
                    or year and not explicit and not weekday and day.year != year):
                continue
            spans[start] = (start, finish, day, bool(explicit or year == day.year))
    return sorted(spans.values())


def clock_slots(text, *, allow_bare=False):
    """Return starts from a clock field, an opening range, or explicit parallel slots."""
    text = text.strip()
    marker = SESSION_TIME.match(text)
    if marker:
        text = text[marker.end():]
    if label := TIME_AFTER_LABEL.match(text):
        text = text[label.end():]
    parts = SLOT_LABEL.split(text)
    if len(parts) == 1:
        parts = re.split(r"\s*[/／]\s*(?=(?:\d{1,2}[.:時]|\d{1,2}\)\s*\d))|\s+(?=\d{1,2}\)\s*\d)", text)
    result = []
    for part in parts[:20]:
        part = part.strip()
        start_prefix = SLOT_PREFIX.match(part)
        offset = start_prefix.end()
        period = re.match(r"(午前|午後|AM|PM)\s*(?=\d)", part[offset:], re.I)
        if period:
            offset += period.end()
        match = CLOCK.match(part, offset)
        if not match:
            continue
        start = clock_value(match)
        if not start or start in {"00:00", "23:59", "24:00"}:
            continue
        rest = part[match.end():]
        interval = RANGE.match(rest)
        end_match = CLOCK.match(rest, interval.end()) if interval else None
        if end_match:
            rest = rest[end_match.end():]
        if not end_match and DURATION.match(rest.strip(" ()~〜")):
            continue
        if not (interval or marker or allow_bare or len(parts) > 1
                or re.match(r"\s*(?:開始|から開始)", rest)):
            continue
        end = clock_value(end_match) if end_match else None
        if period and period[1].lower() in {"午後", "pm"}:
            def afternoon(value):
                if value and int(value[:2]) < 12:
                    return f"{int(value[:2]) + 12:02}{value[2:]}"
                return value
            start, end = afternoon(start), afternoon(end)
        value = f"{start}〜{end}" if end and start < end else start
        result.append((start, value, part))
    return result


def table_fields(page):
    layouts = defaultdict(list)
    for index, (table, cells) in page.table_rows.items():
        layouts[table].append((index, page.table_schedule_text.get(index, cells)))
    result = {}
    for rows in layouts.values():
        named_first_column = any(len(cells) >= 2 and EVENT_TITLE.search(cells[0])
                                 and not DATE_TOKEN.search(cells[0]) and DATE_TOKEN.search(cells[1])
                                 for _, cells in rows)
        columns, carried, fields = None, {}, {}
        for index, cells in rows:
            spans = page.table_cells.get(index, [(1, 1)] * len(cells))
            expanded, history = [], []
            column = 0
            new_carried = {}
            for cell, (height, width) in zip(cells, spans):
                while column in carried:
                    value, remaining = carried[column]
                    expanded.append(value)
                    history.append(True)
                    if remaining > 1:
                        new_carried[column] = value, remaining - 1
                    column += 1
                for _ in range(width):
                    expanded.append(cell)
                    history.append(False)
                    if height > 1:
                        new_carried[column] = cell, height - 1
                    column += 1
            while column in carried:
                value, remaining = carried[column]
                expanded.append(value)
                history.append(True)
                if remaining > 1:
                    new_carried[column] = value, remaining - 1
                column += 1
            carried = new_carried
            if cells and DEADLINE_HEADER.fullmatch(cells[0]):
                continue
            if (named_first_column and len(cells) >= 2 and DATE_TOKEN.search(cells[1])
                    and not DATE_TOKEN.search(cells[0]) and not EVENT_TITLE.search(cells[0])
                    and not DATE_ONLY_PREFIX.fullmatch(cells[0])):
                continue
            if (any(TABLE_DAY.fullmatch(cell) for cell in expanded)
                    and not any(DATE_TOKEN.search(cell) for cell in expanded)):
                columns = expanded
                continue
            if len(cells) >= 2 and (TABLE_DAY.fullmatch(cells[0]) or TIME_CELL.fullmatch(cells[0])
                                    or VENUE_CELL.fullmatch(cells[0])):
                fields[cells[0]] = cells[1]
            title = next((cell for cell in cells if EVENT_TITLE.search(cell) and not DATE_TOKEN.search(cell)), "")
            has_day = any(DATE_TOKEN.search(cell) for cell in cells)
            date_text = ""
            if has_day:
                date_text = next(cell for cell in cells if DATE_TOKEN.search(cell))
            if not columns and len(cells) > 1 and all(not cell or DATE_TOKEN.match(cell) for cell in cells):
                date_text = " ".join(cells)
            if columns and len(expanded) == len(columns):
                date_text = next((cell for label, cell, inherited in zip(columns, expanded, history)
                                  if TABLE_DAY.fullmatch(label) and not inherited), date_text)
            times = []
            if date_text:
                for col, cell in enumerate(expanded):
                    if cell != date_text and not (columns and col < len(columns) and DATE_ROLE.search(columns[col])):
                        time_column = bool(columns and col < len(columns) and TIME_CELL.fullmatch(columns[col]))
                        slots = clock_slots(cell, allow_bare=time_column)
                        if slots and (time_column or CLOCK.match(cell) or SLOT_LABEL.match(cell)):
                            times.extend(slots)
                result[index] = (date_text, title, None, times, bool(TABLE_DAY.fullmatch(cells[0])))
        day_fields = [value for label, value in fields.items() if TABLE_DAY.fullmatch(label)]
        if len(day_fields) != 1:
            continue
        for index, (_, title, venue, times, vertical) in list(result.items()):
            if not vertical or not any(index == i for i, _ in rows):
                continue
            venue = next((value for label, value in fields.items() if VENUE_CELL.fullmatch(label) and len(value) <= 80), None)
            times = [*times, *(slot for label, value in fields.items() if TIME_CELL.fullmatch(label)
                                for slot in clock_slots(value, allow_bare=True))]
            result[index] = (day_fields[0], title, venue, times, True)
    return result


def track_slots(page, index):
    """Read parallel sessions from timetable columns after a dated timetable heading."""
    scope = page.block_headings[index]
    tracks, rooms, result = {}, {}, []
    for other in range(index + 1, min(index + 34, len(page.blocks))):
        if page.block_headings[other][:len(scope)] != scope:
            break
        line = page.blocks[other]
        if other not in page.table_rows and (match := re.match(r"(?:会\s*場\s*:\s*)?(\S+科)\s+(.{1,70})$", line)):
            rooms[match[1]] = match[2]
        if other not in page.table_rows:
            continue
        table, cells = page.table_rows[other]
        if len(cells) > 2 and all(TRACK.fullmatch(cell) for cell in cells[1:]):
            tracks[table] = cells[0], len(cells)
        elif (track := tracks.get(table)) and PROGRAM_OPEN.fullmatch(cells[0]) and len(cells) == track[1]:
            result.extend((rooms.get(track[0]) or track[0] or None, slot)
                          for cell in cells[1:] for slot in clock_slots(cell, allow_bare=True))
            tracks.pop(table)
    return result


def title_for(scopes, local, page_title, schedule):
    if match := EVENT_TITLE.search(local):
        return match[0]
    for heading in scopes:
        if SECTION_STOP.search(heading) and not EVENT_TITLE.search(heading):
            return ""
        if match := EVENT_TITLE.search(heading):
            return match[0]
        if heading == "説明会" and EVENT_TITLE.search(page_title):
            return heading
    if schedule and (match := EVENT_TITLE.search(page_title)):
        return match[0]
    return ""


def card_title(page, index, date_indexes):
    """Use the following heading when it and the date belong to the same HTML card."""
    anchor = page.block_paths[index]
    if len(anchor) < 2:
        return ""
    for other in range(index + 1, min(index + 5, len(page.blocks))):
        text = page.blocks[other]
        path = page.block_paths[other]
        if path[:len(anchor) - 1] != anchor[:-1]:
            break
        headings = page.block_headings[other]
        if headings and text == headings[-1] and len(text) <= 90 and not re.search(
            r"。|については|お願いします|(?:事前)?予約|申[し]?込", text
        ) and (
            EVENT_TITLE.search(text) or re.search(r"(?:イベント|説明会|相談会)[!！]?$", text)
        ):
            return text
        if other in date_indexes:
            break
    return ""


def nearby_slots(page, index, date_indexes, headings):
    """Use the next clock field before the next date, within the same card or section."""
    slots = []
    skip_clock = False
    base = page.block_paths[index]
    for other in range(index + 1, min(index + 10, len(page.blocks))):
        text = page.block_schedule_text[other]
        scope = page.block_headings[other]
        if other in date_indexes or scope[:len(headings)] != headings:
            break
        if re.fullmatch(r"受付(?:開始|時刻|時間)?\s*[:：]?", text):
            skip_clock = True
            continue
        if skip_clock:
            skip_clock = False
            if clock_slots(text, allow_bare=True):
                continue
        if DATE_ROLE.search(text[:12]) and not SESSION_TIME.match(text):
            break
        same_card = bool(base and page.block_paths[other][:-1] == base[:-1] and len(base) >= 2)
        if other > index + 2 and not (slots or same_card or SESSION_TIME.match(text) or TIME_AFTER_LABEL.match(text)):
            break
        found = clock_slots(text)
        if found:
            if (slots and re.match(r"^第\d+部", text) and PROGRAM_PHASE.search(text)
                    and PROGRAM_PHASE.search(slots[-1][2]) and slots[-1][1].endswith("〜" + found[0][0])):
                # Consecutive parts of a single program share its opening.
                previous, _, proof = slots.pop()
                value = found[0][1]
                slots.append((previous, previous + value[5:] if "〜" in value else previous, proof))
            else:
                slots.extend(found)
        elif slots and not TIME_AFTER_LABEL.match(text):
            break
    return slots


def series_times(page, lines, dates):
    """Share a labelled time field across the consecutive date rows immediately above it."""
    result = {}
    for index, text in enumerate(lines):
        if not SESSION_TIME.match(text):
            continue
        scope = page.block_headings[index]
        times = clock_slots(text)
        for other in range(index + 1, min(index + 4, len(lines))):
            if page.block_headings[other] != scope or other in dates:
                break
            if not SLOT_LABEL.match(lines[other]):
                break
            times.extend(clock_slots(lines[other]))
        if not times:
            continue
        # Several date rows can share one following time field, with a blank/label in between.
        run = []
        for other in range(index - 1, max(-1, index - 27), -1):
            if page.block_headings[other] != scope:
                break
            if other in dates and (not run or other == run[-1] - 1):
                run.append(other)
            elif run or index - other > 2:
                break
        for other in run:
            result[other] = times
    return result


def daily_series(page, index, line, spans, roles, today):
    """Expand an explicitly listed short series of information sessions with a shared start."""
    heading = page.block_headings[index]
    if not DATE_HEADER.fullmatch(roles[index]) or not heading or not EVENT_TITLE.search(heading[-1]):
        return ()
    pairs, cursor = [], 0
    for pos in range(0, len(spans) - 1, 2):
        start, end, first, _ = spans[pos]
        next_start, next_end, last, _ = spans[pos + 1]
        weekday = WEEKDAY.match(line[end:])
        end += weekday.end() if weekday else 0
        if not re.fullmatch(r"[、,\s]*", line[cursor:start]) or not RANGE.fullmatch(line[end:next_start]):
            return ()
        if not 1 <= (last - first).days <= 7:
            return ()
        weekday = WEEKDAY.match(line[next_end:])
        cursor = next_end + (weekday.end() if weekday else 0)
        pairs.append((first, last))
    if not pairs or len(spans) != len(pairs) * 2 or line[cursor:].strip():
        return ()
    starts = [(clock, text) for text in page.block_schedule_text[index + 1:index + 5]
              for clock, _, _ in clock_slots(text) if re.search(r"時.*開始|開始\s*[:：]", text)]
    if len(starts) != 1:
        return ()
    return [(first + timedelta(days=offset), *starts[0])
            for first, last in pairs for offset in range((last - first).days + 1)
            if 0 <= (first + timedelta(days=offset) - today).days <= 370]


def structured_candidates(page, url, today):
    rows = []
    tables = table_fields(page)
    page_title = page.blocks[0] if page.blocks else ""
    lines = [schedule_text(tables[i][0] if i in tables else line)
             for i, line in enumerate(page.block_schedule_text)]
    date_indexes = {i for i, line in enumerate(lines) if DATE_TOKEN.search(line)}
    sections = Counter(page.block_headings[i] for i in date_indexes)
    shared = series_times(page, lines, date_indexes)
    roles = section_labels(page)
    previous_year = ""
    previous_scope = ()
    for index, line in enumerate(lines):
        headings = page.block_headings[index]
        if previous_scope != headings:
            previous_year = ""
        previous_scope = headings
        if YEAR_LINE.fullmatch(line):
            previous_year = line
        if index not in date_indexes or len(line) > 1000 or DEADLINE_HEADER.fullmatch(roles[index]):
            continue
        table = tables.get(index)
        following_title = card_title(page, index, date_indexes) if not table else ""
        local_title = table[1] if table else following_title
        if any(SECTION_STOP.search(heading) and not EVENT_TITLE.search(heading) for heading in headings) or (
            table and SECTION_STOP.search(page.blocks[index].split(" ", 1)[0])
        ):
            continue
        spans = row_dates(line, today, reversed(headings), previous_year)
        if not spans:
            continue
        for n, (start, end, day, explicit) in enumerate(spans):
            if not 0 <= (day - today).days <= 370:
                continue
            prefix = line[:start] if n == 0 else ""
            limit = spans[n + 1][0] if n + 1 < len(spans) else len(line)
            tail = line[end:limit]
            weekday = WEEKDAY.match(tail)
            tail = tail[weekday.end():] if weekday else tail
            if DATE_ROLE.search(prefix) and not TABLE_DAY.fullmatch(prefix.strip(" :")):
                continue
            if REGISTRATION.search(tail) and not (table or EVENT_TITLE.search(prefix) or EVENT_TITLE.match(tail.strip())):
                continue
            if PRIVATE_ONLY.match(tail) and not any(
                h.startswith("個別相談会") or "個別相談会開催日程" in h for h in headings
            ):
                continue
            if re.match(r"^\s*(?:から|まで|[~〜–−-](?!\s*\d{1,2}:))", tail) or (
                n and re.search(r"[~〜–−-]\s*$", line[:start])
            ):
                continue
            if n and DATE_ROLE.search(line[spans[n - 1][1]:start]):
                continue
            previous = page.blocks[index - 1] if index else ""
            schedule = any(SCHEDULE_LABEL.search(text) for text in headings)
            date_prefix = re.sub(r"^[^\w\s]+|[^\w\s]+$", "", prefix.strip())
            clean_date = bool((DATE_ONLY_PREFIX.fullmatch(prefix) or not date_prefix) and (
                not tail.strip() or weekday or re.match(r"^\s*(?:AM|PM)\b", tail, re.I)))
            nearby_title = previous if index and page.block_paths[index - 1][:-1] == page.block_paths[index][:-1] and (
                len(previous) <= 70 and not DATE_TOKEN.search(previous) and EVENT_TITLE.search(previous)
            ) else ""
            name = title_for(reversed(headings), local_title or prefix or nearby_title, page_title,
                             schedule or clean_date and explicit or any(clock_slots(heading) for heading in headings))
            if following_title and not EVENT_TITLE.search(prefix + tail) and (
                name or SCHEDULE_LABEL.search(page_title) or EVENT_TITLE.search(page_title)
            ):
                name = following_title
            if not name and prefix.strip() == "次回は" and explicit and index + 1 < len(page.blocks):
                if "開催予定" in page.blocks[index + 1] and (hint := EVENT_TITLE.search(page_title)):
                    name = hint[0]
            if not name and (match := EVENT_TITLE.search(tail[:85])):
                name = match[0] if not DATE_ROLE.search(tail[:match.start()]) else ""
            if not name:
                continue
            direct = bool(local_title or EVENT_TITLE.search(prefix) or EVENT_TITLE.match(tail.strip()))
            if not (clean_date or table or direct):
                continue
            options = clock_slots(tail, allow_bare=bool(table or direct or schedule))
            if not options and (named_tail := EVENT_TITLE.match(tail.lstrip())):
                clocks_after_title = re.sub(r"^\s*(?:\d{1,2}\s+)?", "", tail.lstrip()[named_tail.end():])
                options = clock_slots(clocks_after_title, allow_bare=True)
            if table and len(spans) == 1:
                options.extend(table[3])
            if not options and len(spans) == 1 and (clean_date or table):
                options = shared.get(index) or nearby_slots(page, index, date_indexes, headings)
            if not options and headings:
                options = clock_slots(headings[-1])
            if not explicit and not (weekday and (table or schedule or sections[headings] > 1 or options and not tail.strip())):
                continue
            venue = table[2] if table else None
            tracks = track_slots(page, index) if SEPARATE_SESSIONS.search(line) else []
            title_slots = clock_slots(following_title) if following_title else []
            if len(title_slots) > 1:
                tracks = [(venue, slot) for slot in title_slots]
            slot_options = {(first, venue): (value, proof) for first, value, proof in reversed(options)}
            if tracks:
                slot_options = {(first, place): (value, proof) for place, (first, value, proof) in tracks}
            evidence = page.blocks[index][:260]
            for (first, place), (value, proof) in (slot_options or {(None, venue): (None, "")}).items():
                rows.append({
                    "date": day.isoformat(), "time": value, "start": first,
                    "venue": place, "status": status_from_line(evidence),
                    "form": False, "evidence": evidence, "context": name, "source_title": name,
                    "url": url, "headings": headings, "schedule_name": name, "schedule_index": index,
                    **({"schedule_split": True} if tracks else {}),
                    "schedule_proof": [(line, headings, local_title, page_title, start, end, limit, n == 0)],
                    **({"time_evidence": proof} if proof else {}),
                    "deadline_options": deadline_options([page.blocks[index]], day, today, url),
                })
        for day, start, proof in daily_series(page, index, line, spans, roles, today):
            name = EVENT_TITLE.search(headings[-1])[0]
            rows.append({
                "date": day.isoformat(), "time": start, "start": start, "time_evidence": proof,
                "venue": None, "status": status_from_line(" ".join(page.blocks[max(0, index - 4):index + 5])),
                "form": False, "evidence": page.blocks[index][:260], "context": name, "source_title": name,
                "url": url, "headings": headings, "schedule_name": name, "schedule_index": index,
                "schedule_proof": [(line, headings, roles[index], page_title, 0, 0, 0, True)],
                "deadline_options": [],
            })
    return rows
