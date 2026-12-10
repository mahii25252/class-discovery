"""Collect public HTML for newly discovered school sources."""

from collections import Counter, defaultdict
from datetime import date
from heapq import heappop, heappush
import re
from urllib.error import URLError
from urllib.parse import urljoin, urlsplit

from .discovery import EVENT_PATH, IRRELEVANT_LINK, NO_HTML_PATH, anchored_school_site, clean_url, site_hosts
from .event_records import event_records, session_groups, session_identity, short_hash
from .homepage_registry import is_public_host
from .schedule import ERA_PREFIX, YEAR, campus_excluded, exclusion_reason, marked_year, review_schedule, weekday_matches
from .schedule_html import DATE_ROLE, DATE_TOKEN, EVENT_TITLE, SCHEDULE_LABEL, bind_schedule_evidence, structured_candidates
from .sources import APPLICATION, EVENT, FULL_DATE, UNRELATED, WEEKDAY, collect_page, read_html
from .transport import SourceError, read_public

MISSING_SOURCE = "no_readable_events"
MAX_REQUESTS = 8
MAX_CANDIDATES = 350
NON_EVENT_DATE = re.compile(r"更新日|掲載日|投稿日|公開日|発行日|資料公開|中止連絡|申込フォーム")
DATE_HEADING = re.compile(
    r"^(?:(?:開催|実施)?(?:日時|日程|日付)|(?:年間)?スケジュール|イベント一覧"
    r"|(?:20\d{2}\s+)?schedule(?:\s+開催時間\s+\d{1,2}:\d{2}\s*[–~〜-]\s*\d{1,2}:\d{2}"
    r"(?:\s*\(集合時間\s+\d{1,2}:\d{2}\))?)?|第\d+回)$", re.I,
)
DATE_RANGE = re.compile(r"期間\s*:|(?:動画|アーカイブ).{0,12}(?:公開中|配信中)")
RANGE_PREFIX = re.compile(r"[〜~–−]\s*(?:(?:20\d{2}|令和\s*\d+)年)?\s*$")
DATE_RANGE_TAIL = re.compile(r"^\s*[〜~–−]\s*(?:(?:令和\s*\d+年)|(?:20\d{2}\s*[年./-]))?\d{1,2}\s*[月./]")
BRACKETED_YEAR = re.compile(r"[【\[](20\d{2})年[】\]]")
SPACED_YEAR = re.compile(r"^(20\d{2})\s+$")
PLAIN_SECTION = re.compile(r"^【\s*([^】]{2,65}?)\s*】")
TIMED_SECTION = re.compile(r"^(.{2,60}?)\s*\(\d{1,2}:\d{2}\s*[~〜–-]\s*\d{1,2}:\d{2}\)$")
SECTION_ENDING = re.compile(r"(?:会|入学|授業|キャンパス|スクール|見学|体験|行事|祭)(?:\([^)]*\))?$")
MIXED_SECTION = re.compile(r"文化祭|体育祭|クラブ体験|部活動体験|オリエンテーション")


def event_name(text):
    if match := EVENT.search(text):
        return match.group()
    return ""


def official_url(home, href):
    try:
        raw = urlsplit(urljoin(home, href.strip()))
        if raw.scheme != "https" or raw.username is not None or raw.password is not None or raw.port not in (None, 443):
            return None
        normalized = clean_url(home, href)
        if normalized and not NO_HTML_PATH.search(raw.path) and anchored_school_site(home, normalized):
            return normalized
    except (TypeError, ValueError):
        pass
    return None


class SchoolRequests:
    def __init__(self, homepage, *, allowed_pages=()):
        self.homepage = homepage
        self.allowed_pages = set(allowed_pages)
        self.count = 0
        self.public_hosts = set()

    def before_request(self, url):
        if url not in self.allowed_pages and not official_url(self.homepage, url):
            raise SourceError("school_branch_mismatch")
        host = urlsplit(url).hostname
        if host not in self.public_hosts:
            if not is_public_host(host):
                raise SourceError("non_public_or_unresolved_host")
            self.public_hosts.add(host)
        if self.count >= MAX_REQUESTS:
            raise SourceError("request_limit_exceeded")
        self.count += 1

    def fetch(self, url, hosts):
        return read_public(url, hosts | site_hosts(url), before_request=self.before_request)


def fetch_candidates(source, today, requests, *, follow_links=True):
    page, final = read_html(source, fetch=requests.fetch)
    rows, pending = [], []
    visited = {source["url"].rstrip("/"), final.rstrip("/")}

    def add_page(parser, url, depth):
        try:
            legacy = collect_page(parser, source, url, today)
        except SourceError as error:
            if str(error) != MISSING_SOURCE:
                raise
            legacy = []
        legacy = with_inline_sections(legacy, parser.blocks, parser.block_headings)
        # A named, dated option in a dedicated event-date selector is a fixed slot.
        options = [{**row, "form": False, "schedule_name": EVENT_TITLE.search(row["evidence"])[0],
                    "time": row["form_time"]}
                   for row in legacy if row["form"] and FULL_DATE.match(row["evidence"])
                   and EVENT_TITLE.search(row["evidence"]) and row.get("form_time")]
        rows.extend(bind_schedule_evidence([*legacy, *options, *structured_candidates(parser, url, today)], parser))
        if not follow_links or depth >= 2:
            return
        for (href, label), (index, _) in zip(parser.links, parser.link_contexts):
            child = official_url(requests.homepage, urljoin(url, href))
            if not child or child.rstrip("/") in visited:
                continue
            path = urlsplit(child).path
            text = " ".join((label, *parser.block_headings[min(index, len(parser.blocks) - 1)])) if parser.blocks else label
            named = EVENT_TITLE.search(label)
            dated = DATE_TOKEN.search(label)
            detail = re.search(r"詳細|詳しく|こちら", label)
            path_match = EVENT_PATH.search(path)
            if IRRELEVANT_LINK.search(label + " " + path) or (
                re.search(r"フォーム|予約する|申し込む|申込む|申込み", label) and not (path_match and dated)
            ):
                continue
            nearby_event = EVENT_TITLE.search(text) or SCHEDULE_LABEL.search(text)
            priority = (5 * bool(dated) + 4 * bool(path_match) + 3 * bool(named)
                        + 2 * bool(detail and nearby_event))
            if priority >= 3 and not (dated and DATE_ROLE.search(label) and not path_match):
                heappush(pending, (-priority, depth + 1, child))

    add_page(page, final, 0)
    while pending and requests.count < MAX_REQUESTS:
        _, depth, child = heappop(pending)
        key = child.rstrip("/")
        if key in visited:
            continue
        visited.add(key)
        try:
            parser, destination = read_html({**source, "url": child}, fetch=requests.fetch)
        except (URLError, TimeoutError, SourceError):
            continue
        if destination.rstrip("/") not in visited or destination.rstrip("/") == key:
            visited.add(destination.rstrip("/"))
            add_page(parser, destination, depth)
    upcoming = [row for row in rows if row["date"] >= today.isoformat()]
    if len(upcoming) > MAX_CANDIDATES:
        raise SourceError("candidate_limit_exceeded")
    return page, final, upcoming


def with_inline_sections(rows, blocks, headings):
    """Recognize a bracketed section label inside a CMS text block."""
    if not rows:
        return rows
    contexts = defaultdict(set)
    previous_headings = ()
    section = ""
    section_line = -13
    for index, (line, scope) in enumerate(zip(blocks, headings)):
        scope = tuple(scope)
        if scope != previous_headings or index - section_line > 12:
            section = ""
        if match := PLAIN_SECTION.match(line):
            if SECTION_ENDING.search(match[1]):
                section, section_line = match[1], index
        elif (match := TIMED_SECTION.fullmatch(line)) and EVENT.fullmatch(match[1]):
            section, section_line = match[1], index
        contexts[line, scope].add(section)
        previous_headings = scope
    enriched = []
    for row in rows:
        proofs = []
        for line, scope, *rest in row["schedule_proof"]:
            options = contexts[line, tuple(scope)]
            label = next(iter(options)) if len(options) == 1 else ""
            proofs.append((line, (*scope, label) if label else scope, *rest))
        enriched.append({**row, "schedule_proof": proofs})
    return enriched


def publication_gate(row, school_kind):
    """Return the verified event name or the reasons to withhold the candidate."""
    if row["form"]:
        return "", ["form_only"]
    reasons = set()
    day = date.fromisoformat(row["date"])
    for proof in row["schedule_proof"]:
        line, headings, label, page_title, start, end, limit, first = proof
        local = line[(0 if first else start):limit]
        weekday = WEEKDAY.match(line[end:])
        after_weekday = end + (weekday.end() if weekday else 0)
        sections = [heading for heading in reversed(headings) if heading != line and not YEAR.fullmatch(heading)]
        nearest = next((heading for heading in sections if not DATE_HEADING.fullmatch(heading)), "")
        name = event_name(local)
        if not name and not MIXED_SECTION.search(nearest):
            name = event_name(nearest)
        if not name and nearest == "オンライン説明会" and "学校説明会" in page_title:
            name = nearest
        if not name and sections and DATE_HEADING.fullmatch(sections[0]) and not UNRELATED.search(page_title):
            name = event_name(page_title)
        if reason := exclusion_reason(row, school_kind, proof):
            reasons.add(reason)
        elif (DATE_RANGE.search(local) or RANGE_PREFIX.search(line[:start])
              or DATE_RANGE_TAIL.match(line[after_weekday:])):
            reasons.add("date_range")
        elif row.get("schedule_name"):
            return row["schedule_name"], []
        elif (any(pattern.search(part) for pattern in (UNRELATED, NON_EVENT_DATE) for part in (local, label, nearest))
              or APPLICATION.search(label)):
            reasons.add("unrelated_date")
        elif not name:
            reasons.add("event_name_missing")
        else:
            explicit = FULL_DATE.match(line, start) or ERA_PREFIX.search(line[:start])
            inline_years = BRACKETED_YEAR.findall(line[:start])
            if year_prefix := SPACED_YEAR.fullmatch(line[:start]):
                inline_years.append(year_prefix[1])
            years = {year for part in (label, nearest, *headings)
                     if (year := marked_year(part, day.month)) is not None}
            if (weekday and not weekday_matches(day, weekday)
                    or inline_years and int(inline_years[-1]) != day.year):
                reasons.add("wrong_year")
            elif not explicit and not inline_years and years != {day.year}:
                reasons.add("year_uncertain")
            else:
                return name, []
    return "", sorted(reasons or {"missing_evidence"})


def rule_records(school, rows):
    approved, decisions, withheld = defaultdict(list), {}, {}
    address = school.get("address", "")
    campus_days, audience_days = defaultdict(list), defaultdict(list)
    lower_entry = school["kind"] in {"university", "junior_college", "vocational_school"}
    for row in rows:
        if row.get("schedule_campus"):
            campus_days[row["date"]].append(row)
        if row.get("schedule_reject") == "elementary_only" or lower_entry and row.get("schedule_junior_audience"):
            audience_days[row["date"], row["url"]].append(row["start"])
    for row in rows:
        item = {**row, "id": short_hash(row)[:20]}
        title, reasons = publication_gate(item, school["kind"])
        scoped = campus_days[row["date"]]
        audiences = audience_days[row["date"], row["url"]]
        if audiences and (not row["start"] or row["start"] in audiences):
            reasons = reasons or ["audience_conflict"]
        if campus_excluded(row, address) or (
            not row.get("schedule_campus") and scoped and all(campus_excluded(other, address) for other in scoped)
        ):
            reasons = ["other_campus"]
        if reasons:
            withheld[item["id"]] = reasons
        else:
            approved[item["date"]].append(item)
            decisions[item["id"]] = {"title": title, "windows": item["deadline_options"]}
    return approved, decisions, withheld


def verified_publication(school, previous, rows, checked_at, error, observed_on):
    today = observed_on.isoformat()
    prior = {event["id"]: event for event in previous.get("events", ())}
    saved = {event_id: event for event_id, event in prior.items() if event["date"] >= today}
    if not rows and saved:
        error = error or "no_upcoming_readable_events"
    if error:
        return {**previous, "events": list(prior.values()), "attempted_at": checked_at,
                "error": error, "missing": {}, "gate": {"candidates": 0, "withheld": 0, "reasons": {}}}

    by_day = defaultdict(list)
    for row in rows:
        item = {**row, "id": short_hash(row)[:20]}
        by_day[item["date"]].append(item)
    approved, decisions, reasons_by_id = rule_records(school, rows)

    # Build public records solely from rows that passed the gate.
    groups = [group for day_rows in by_day.values() for group in session_groups(day_rows)]
    withheld = [group for group in groups if all(item["id"] in reasons_by_id for item in group)]
    reasons = Counter(reason for group in withheld
                      for reason in {why for item in group for why in reasons_by_id[item["id"]]})
    records = event_records(school, approved, decisions, observed_on, False)
    records = review_schedule(records, approved, school["kind"], school.get("address", ""))["events"]
    for event in records:
        if event["status"] == "open":
            event["status"] = "needs_review"
    present = {event["id"] for event in records}
    rejected = {session_identity(school["code"], group)[0] for group in withheld}
    missing = {}
    for event_id in sorted(saved.keys() - present - rejected - previous.get("missing", {}).keys()):
        missing[event_id] = previous.get("checked_at", checked_at)
        records.append(saved[event_id])
    return {"checked_at": checked_at, "attempted_at": checked_at, "events": records, "missing": missing,
            "error": None, "gate": {"candidates": len(groups), "withheld": len(withheld), "reasons": dict(reasons)}}


def verified_recheck_sources(research, homepages):
    candidates = {}
    for code, result in research.items():
        home = homepages.get(code, {}).get("url")
        url = result.get("url")
        if result.get("result") != "verified" or not home or not url:
            continue
        official_home = clean_url(home, home)
        if official_home and (official_candidate := official_url(official_home, url)):
            candidates[code] = [{"kind": "calendar", "url": official_candidate, "weekday_year": True}]
    return candidates


def verified_priority(record, sweep, today):
    return (any(event["date"] >= today.isoformat() for event in record.get("events", ()))
            or not record.get("checked_at") and bool(sweep.get("upcoming_candidates")))
