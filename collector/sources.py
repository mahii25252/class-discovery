"""Extract a bounded set of source-backed candidates from public HTML."""

from datetime import date, timedelta
from html.parser import HTMLParser
import re
import unicodedata
from urllib.parse import urlsplit

from .event_details import ACTIVITY_HEADING, CONDITION, SERIES, metadata
from .transport import SourceError, read_public

BLOCKS = {"article", "section", "div", "p", "h1", "h2", "h3", "h4", "h5", "li", "tr", "dt", "dd", "br"}
SKIP = {"script", "style", "nav", "footer", "noscript", "template", "svg"}
EVENT = re.compile(r"オープン[ ・]?(?:キャンパス|スクール)|オーキャン|体験入学|体験授業|学校(?:説明|見学)会|中学生向け見学|公開授業")
UNRELATED = re.compile(r"出願|入試日程|願書|合格発表|開催報告|実施報告|個別相談|閉庁|閉校|休校|休業")
DEADLINE = re.compile(r"締[め]?切|申[し]?込[み]?(?:受付)?(?:期間|期限)|当日まで|前日まで|定員に達し次第")
FULL_DATE = re.compile(r"(?<!\d)(20\d{2})\s*[/年.\-]\s*(\d{1,2})\s*[/月.\-]\s*(\d{1,2})(?:日)?(?![\d:])")
SHORT_DATE = re.compile(r"(?<![\d:/.-])(\d{1,2})\s*(?:月|/|\.)\s*(\d{1,2})(?:日)?(?![\d:/.-])")
WEEKDAY = re.compile(
    r"\s*\(([月火水木金土日])(?:曜(?:日)?)?\)|\s+([月火水木金土日])(?=\s|$)|\s*(MON|TUE|WED|THU|FRI|SAT|SUN)\b",
    re.I,
)
CLOCK = re.compile(r"(?<!\d)([01]?\d|2[0-4])\s*:\s*([0-5]\d)(?!\d)")
YEAR_HEADER = re.compile(r"^(20\d{2})(?:\s*年(?:\s*\([^)]*\))?)?$")
LABEL = re.compile(r"第[一二三四五1-5]次(?:募集|受付)|[一二三四五1-5]次(?:募集|受付)|追加(?:募集|受付)")
ADMISSIONS_SECTION = re.compile(r"入試日|セミナー日|出願(?:期間|日程)|合格発表|募集要項")
HEADINGS = {"h1", "h2", "h3", "h4", "h5"}
EMAIL = re.compile(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<!\d)0\d{1,4}-\d{1,4}-\d{4}(?!\d)")
URL = re.compile(r"https?://\S+")


def clean(raw):
    text = " ".join(unicodedata.normalize("NFKC", raw).split())
    return re.sub(r"(?<=\d)\s*:\s*(?=\d)", ":", URL.sub("", EMAIL.sub("", PHONE.sub("", text)))).strip()


class PublicHTML(HTMLParser):
    def __init__(self, select_name=None):
        super().__init__(convert_charrefs=True)
        self.blocks = []
        self.block_headings = []
        self.headings = {}
        self.options = []
        self.links = []
        self.anchor = None
        self.parts = []
        self.skip = []
        self.in_row = False
        self.select_name = select_name
        self.selects = 0
        self.in_select = False
        self.disabled_group = False
        self.option = None

    def flush(self):
        text = clean(" ".join(self.parts))
        headings = tuple(self.headings[key] for key in sorted(self.headings))
        if text and (not self.blocks or (self.blocks[-1], self.block_headings[-1]) != (text, headings)):
            self.blocks.append(text)
            self.block_headings.append(headings)
        self.parts.clear()

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag in SKIP:
            self.skip.append(tag)
        if self.skip:
            return
        if tag in BLOCKS and not self.in_row:
            self.flush()
        if tag == "a" and attrs.get("href"):
            self.anchor = (attrs["href"], [attrs.get("aria-label") or attrs.get("title") or ""])
        if tag == "img" and self.anchor and attrs.get("alt"):
            self.anchor[1].append(attrs["alt"])
        if tag == "tr":
            self.in_row = True
        if tag == "select":
            self.selects += 1
            name = attrs.get("name") or ""
            self.in_select = "disabled" not in attrs and (
                self.select_name in name if self.select_name else self.selects == 1
            )
        if tag == "optgroup":
            self.disabled_group = "disabled" in attrs
        if tag == "option" and self.in_select and not self.disabled_group and "disabled" not in attrs:
            self.finish_option()
            if attrs.get("value", "default") != "":
                self.option = []

    def finish_option(self):
        if self.option is not None:
            value = clean(" ".join(self.option))
            if value:
                self.options.append(value)
            self.option = None

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
            return
        if tag == "a" and self.anchor:
            href, parts = self.anchor
            self.links.append((href, clean(" ".join(parts))))
            self.anchor = None
        if tag in {"option", "select"}:
            self.finish_option()
        if tag == "select":
            self.in_select = False
        if tag == "optgroup":
            self.disabled_group = False
        if tag == "tr":
            self.in_row = False
        if tag in HEADINGS:
            heading = clean(" ".join(self.parts))
            if heading:
                level = int(tag[1])
                self.headings = {key: label for key, label in self.headings.items() if key < level}
                self.headings[level] = heading
        if tag in BLOCKS and not self.in_row:
            self.flush()

    def handle_data(self, value):
        if self.skip or not value.strip():
            return
        if self.option is not None:
            self.option.append(value)
        if self.anchor:
            self.anchor[1].append(value)
        self.parts.append(value)


def read_html(source):
    host = urlsplit(source["url"]).hostname
    hosts = {host, *source.get("redirect_hosts", [])}
    raw, charset, url = read_public(source["url"], hosts)
    if urlsplit(source["url"]).path.strip("/") and not urlsplit(url).path.strip("/"):
        raise SourceError("redirected_to_homepage")
    parser = PublicHTML(source.get("select_name"))
    for encoding in (charset, "utf-8-sig", "cp932"):
        if not encoding:
            continue
        try:
            content = raw.decode(encoding)
            break
        except (LookupError, UnicodeDecodeError):
            continue
    else:
        raise SourceError("unknown_encoding")
    parser.feed(content)
    parser.close()
    parser.flush()
    return parser, url


def calendar_date(year, month, day):
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def date_spans(text, today, year_hint=None, weekday_inference=False):
    """Keep dates tied to an explicit year, or a nearby weekday in a configured form."""
    full = list(FULL_DATE.finditer(text))
    occupied = [(match.start(), match.end()) for match in full]
    result = []
    for match in full:
        value = calendar_date(*match.groups())
        if value:
            result.append((match.start(), match.end(), value))
    for match in SHORT_DATE.finditer(text):
        if any(match.start() < end and match.end() > start for start, end in occupied):
            continue
        value = calendar_date(year_hint, *match.groups()) if year_hint else None
        wd = WEEKDAY.match(text[match.end():])
        if wd:
            index = (
                "月火水木金土日".index(wd[1] or wd[2])
                if wd[1] or wd[2] else ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN").index(wd[3].upper())
            )
            if value and value.weekday() != index:
                value = None
            if not value and weekday_inference:
                choices = [
                    calendar_date(year, *match.groups())
                    for year in (today.year - 1, today.year, today.year + 1)
                ]
                choices = [
                    item for item in choices
                    if item and -60 <= (item - today).days <= 305 and item.weekday() == index
                ]
                if len(choices) == 1:
                    value = choices[0]
        if value:
            result.append((match.start(), match.end(), value))
    for start, end, anchor in sorted(result.copy()):
        week = WEEKDAY.match(text[end:])
        cursor = end + (week.end() if week else 0)
        more = re.match(r"\s*[・、]\s*(\d{1,2})日?(?=\s*\()", text[cursor:])
        if not more:
            continue
        value = calendar_date(anchor.year, anchor.month, more[1])
        following_start = cursor + more.start(1)
        if value and not any(a <= following_start < b for a, b, _ in result):
            result.append((following_start, cursor + more.end(), value))
    return sorted(result)


def clocks(text):
    return [
        f"{int(match[1]):02}:{match[2]}"
        for match in CLOCK.finditer(text)
        if match[1] != "24" or match[2] == "00"
    ]


def deadline_options(lines, event_date, today, url):
    options = []
    for line in lines:
        cue = DEADLINE.search(line)
        if not cue or UNRELATED.search(line):
            continue
        label = LABEL.search(line)
        tail = line[cue.start():]
        dates = date_spans(tail, today, event_date.year)
        # A registration period has two endpoints. Its last date is the deadline.
        due = dates[-1][2] if dates else None
        if "当日まで" in tail:
            due = event_date
        elif "前日まで" in tail:
            due = event_date - timedelta(days=1)
        if due and due > event_date and due.month == 12 and event_date.month <= 3 and not FULL_DATE.search(tail):
            due = calendar_date(due.year - 1, due.month, due.day)
        if due and due <= event_date:
            time = None if not dates or "当日まで" in tail or "前日まで" in tail else next(
                iter(clocks(tail[dates[-1][1]:])), None
            )
            option = {
                "label": label[0] if label else None,
                "deadline": due.isoformat() + (f" {time}" if time else ""),
                "condition": "fixed_deadline",
                "evidence": line[:220],
                "url": url,
            }
        elif "定員に達し次第" in tail:
            option = {"label": None, "deadline": None, "condition": "until_capacity", "evidence": line[:220], "url": url}
        else:
            continue
        if option not in options:
            options.append(option)
    return options


def status_from_line(line):
    if re.search(r"開催中止|中止とな|中止しました|開催延期|延期とな", line):
        return "cancelled"
    if re.search(r"受付(?:を)?終了|締[め]?切りました|満席|定員に達しました", line):
        return "closed"
    if re.search(r"受付中|事前申込を開始|予約受付中|申込受付中", line):
        return "open"
    return "scheduled"


def is_event_line(line):
    if (
        re.match(r"^(?:申込|申込み|申込期間|締切|掲載日|更新日|公開日|受付期間)", line)
        or (UNRELATED.search(line) and not EVENT.search(line))
    ):
        return False
    return bool(EVENT.search(line) or re.search(r"開催(?:日|日時)|実施(?:日|日時)|体験", line) or WEEKDAY.search(line) or CLOCK.search(line))


def event_detail_lines(parser, index, today, year_hint, source):
    lines = parser.blocks
    headings = parser.block_headings
    base = headings[index]

    def heading_for(row):
        return any(ACTIVITY_HEADING.fullmatch(text) for text in headings[row])

    def boundary(row):
        text = lines[row]
        if headings[row][:len(base)] != base and headings[row] != base[:len(headings[row])]:
            return True
        if UNRELATED.search(text):
            return True
        if DEADLINE.search(text):
            return False
        return bool(date_spans(text, today, year_hint, source.get("weekday_year", False)))

    before = []
    dated_heading = any(date_spans(text, today, year_hint, source.get("weekday_year", False)) for text in base)
    for row in range(index - 1, max(-1, index - 6), -1) if dated_heading else ():
        if boundary(row):
            break
        if not DEADLINE.search(lines[row]):
            before.append((lines[row], heading_for(row)))
    after = []
    for row in range(index + 1, min(len(lines), index + 17)):
        if boundary(row):
            break
        if not DEADLINE.search(lines[row]):
            after.append((lines[row], heading_for(row)))
    return [*reversed(before), (lines[index], heading_for(index)), *after]


def collect_page(parser, source, url, today):
    form = source["kind"] == "form"
    lines = parser.options if form else parser.blocks
    raw_candidates = []
    series_benefits = []
    if not form:
        for index, line in enumerate(lines):
            near = lines[max(0, index - 1):index + 3]
            if SERIES.search(line) and not any(date_spans(other, today) for other in near):
                eligibility = [other for other in lines[index + 1:index + 3] if CONDITION.search(other)]
                series_benefits.extend(metadata([(part, False) for part in [line, *eligibility]], url)["benefits"])
    shared_rules = [
        line for line in lines if re.match(r"^※?\s*(?:各日|全日程|各回).{0,28}(?:前日|当日)まで", line)
    ] if source.get("common_deadlines") else []
    year_hint = None
    for index, line in enumerate(lines):
        heading = YEAR_HEADER.fullmatch(line)
        if heading:
            year_hint = int(heading[1])
        heading_context = () if form else parser.block_headings[index]
        scope = next(
            (value for value in reversed(heading_context) if ADMISSIONS_SECTION.search(value) or EVENT.search(value)),
            "",
        )
        if (ADMISSIONS_SECTION.search(scope) and not EVENT.search(scope)) or len(line) > 700:
            continue
        if not form and not is_event_line(line):
            continue
        if form and (UNRELATED.search(line) or not EVENT.search(line)):
            continue
        spans = date_spans(line, today, year_hint, source.get("weekday_year", False))
        detail = {}
        # Shared date rows and form options can combine distinct sessions.
        if not form and len(spans) == 1 and not UNRELATED.search(line):
            evidence = event_detail_lines(parser, index, today, year_hint, source)
            detail = metadata(evidence, url)
        if not form and series_benefits and (scope or EVENT.search(line)):
            detail["benefits"] = [*detail.get("benefits", []), *series_benefits]
        # A registration-period row can have several dates. Treat it as evidence only.
        if DEADLINE.search(line) and not re.search(r"開催(?:日|日時)|実施(?:日|日時)", line):
            continue
        for offset, (start, end, event_date) in enumerate(spans):
            if DEADLINE.search(line[:start]) or (event_date - today).days > 370:
                continue
            local = line[end:spans[offset + 1][0]] if offset + 1 < len(spans) else line[end:]
            event_clocks = clocks(DEADLINE.split(local, maxsplit=1)[0])
            if not event_clocks and re.match(r"^開催日\s*[:：]", line):
                next_time = next((part for part in lines[index + 1:index + 4] if re.match(r"^時間\s*[:：]", part)), "")
                event_clocks = clocks(next_time.split("受付", 1)[0])
            event_time = "〜".join(event_clocks[:2]) if event_clocks else None
            status = "open" if form else status_from_line(line) if len(spans) == 1 else "scheduled"
            neighbors = [line, *shared_rules]
            if not form and len(spans) == 1:
                for following in lines[index + 1:index + 8]:
                    if is_event_line(following) and date_spans(following, today, year_hint) and not DEADLINE.search(following):
                        break
                    if len(following) <= 250 and DEADLINE.search(following):
                        neighbors.append(following)
            venue = re.search(r"会場\s*[:：]\s*([^、。|]{2,42})", line)
            raw_candidates.append({
                "date": event_date.isoformat(),
                "time": event_time,
                "start": event_clocks[0] if event_clocks else None,
                "venue": venue[1].strip() if venue else None,
                "status": status,
                "form": form,
                "evidence": line[:260],
                "context": scope[:100] or "公式のオープンキャンパス・学校見学案内",
                "deadline_options": deadline_options(neighbors, event_date, today, url),
                **({"details": detail} if any(detail.values()) else {}),
                "url": url,
            })
    if not raw_candidates:
        raise SourceError("no_readable_events")
    return raw_candidates
