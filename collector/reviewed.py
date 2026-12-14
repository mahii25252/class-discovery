"""Read and refresh the independently reviewed school calendar."""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import hashlib
from pathlib import Path
import re
from urllib.parse import urlsplit

from .discovery import clean_url
from .event_details import fields_for
from .event_records import JAPAN, published_status, session_identity, short_hash, timestamp
from .registry import SCHOOL_CODE, read_json
from .reviewed_dates import BARE_DAY, date_references, evidence_date_check, heading_context, normalized
from .reviewed_html import ReviewedHTML
from .reviewed_recurrence import recurrence_title
from .sources import LABEL, read_html
from .verified import MAX_REQUESTS, SchoolRequests, fetch_candidates, official_url, verified_publication

DEFAULT_REVIEWED_FILE = Path(__file__).parents[1] / "school-reviewed-sessions.json"
STALE_AFTER = timedelta(days=14)
UNOBSERVABLE_FOR = timedelta(days=45)
CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
STATUS = re.compile(r"中止(?:\s*[・/、]\s*延期)?|延期(?:\s*[・/、]\s*中止)?|満席|受付\s*(?:を|は)?\s*終了")
CONDITIONAL_NOTICE = re.compile(
    r"の場合|の際|等|など|に関する|の可能性|する場合|しません|になる場合|のおそれ|となった場合|となる場合|することがあります"
)


def valid_day(value):
    if not isinstance(value, str) or not DAY.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def valid_clock(value):
    return isinstance(value, str) and bool(CLOCK.fullmatch(value))


def absolute_https(value):
    if not isinstance(value, str) or not value or value != value.strip() or re.search(r"[\s\\\x00-\x1f]", value):
        return False
    try:
        parsed = urlsplit(value)
        return (parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username
                and not parsed.password and parsed.port in (None, 443)
                and bool(clean_url(value, parsed._replace(query="", fragment="").geturl())))
    except ValueError:
        return False


def valid_evidence_dates(line, day):
    return evidence_date_check(line, day)[0]


def date_already_seen(snapshot, day):
    return day[5:] in snapshot["seen"] or day in snapshot["seen"]


def valid_window(item):
    if not isinstance(item, dict) or not absolute_https(item.get("url")) or not isinstance(item.get("text"), str):
        return False
    values = [item.get(key) for key in ("opens_at", "deadline")]
    return any(values) and all(
        value is None or isinstance(value, str) and valid_day(value[:10])
        and (len(value) == 10 or value[10:11] == " " and valid_clock(value[11:]))
        for value in values
    ) and (not all(values) or values[0] <= values[1])


def valid_session(session):
    if not isinstance(session, dict):
        return False
    if (not valid_day(session.get("date")) or not absolute_https(session.get("url"))
            or not all(isinstance(session.get(key), str) and session[key].strip() for key in ("name", "evidence"))
            or session.get("status") not in ("scheduled", "open", "closed", "full")
            or not all(isinstance(session.get(key, False), bool) for key in ("online", "date_unobservable"))):
        return False
    start, end = session.get("start"), session.get("end")
    if (not all(value is None or valid_clock(value) for value in (start, end))
            or start and end and end <= start):
        return False
    if any(not isinstance(session.get(key, ""), str) for key in ("venue", "audience")):
        return False
    if session.get("registration_url") and not absolute_https(session["registration_url"]):
        return False
    for key in ("activities", "benefits", "deadlines"):
        items = session.get(key, [])
        if not isinstance(items, list):
            return False
        for item in items:
            if key == "deadlines":
                if not valid_window(item):
                    return False
            elif (not isinstance(item, dict) or not absolute_https(item.get("url"))
                  or not isinstance(item.get("text"), str) or not item["text"].strip()
                  or key == "benefits" and item.get("kind") not in ("transport", "gift", "other")):
                return False
    return True


def scoped_url(home, url):
    """Validate the school path, retaining the query/fragment of a public-facing link."""
    return absolute_https(url) and bool(official_url(home, urlsplit(url)._replace(query="", fragment="").geturl()))


def session_venue(session):
    return session.get("venue") or ("オンライン" if session.get("online") else None)


def session_key(session):
    venue = "".join(normalized(session_venue(session) or "").split())
    return session["date"], session.get("start"), venue


def validate_reviewed(data):
    schools = data["schools"]
    if type(data["version"]) is not int or data["version"] != 1 or not isinstance(schools, dict):
        raise ValueError
    for code, school in schools.items():
        if not SCHOOL_CODE.fullmatch(code) or not isinstance(school, dict):
            raise ValueError
        home, checked = school["home"], datetime.fromisoformat(school["checked_at"])
        if not absolute_https(home) or checked.utcoffset() is None:
            raise ValueError
        pages, seen, sessions = (school[key] for key in ("pages", "seen", "sessions"))
        if not all(isinstance(value, list) for value in (pages, seen, sessions)) or not pages:
            raise ValueError
        if any(not absolute_https(url) or not scoped_url(home, url)
               for url in pages):
            raise ValueError
        if any(not valid_day(value) and not (isinstance(value, str) and valid_day("2000-" + value))
               for value in seen):
            raise ValueError
        recurring_titles = school.get("recurring_titles", [])
        if not isinstance(recurring_titles, list) or not all(isinstance(title, str) and title for title in recurring_titles):
            raise ValueError
        identities = set()
        for session in sessions:
            if not valid_session(session) or session["url"] not in pages:
                raise ValueError
            identity = session_key(session)
            if identity in identities or valid_evidence_dates(session["evidence"], date.fromisoformat(session["date"])):
                raise ValueError
            identities.add(identity)
            if session.get("registration_url") and not scoped_url(home, session["registration_url"]):
                raise ValueError
            if any(item["url"] not in pages for key in ("activities", "benefits", "deadlines")
                   for item in session.get(key, [])):
                raise ValueError
    return schools


def load_reviewed(path):
    """Ignore an invalid snapshot as a whole, including a partially written file."""
    try:
        data = read_json(path, None)
        return validate_reviewed(data) if data is not None else {}
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        print('{"reviewed_sessions":"invalid_snapshot"}', flush=True)
        return {}


def reviewed_event(code, session, event_id):
    activities = session.get("activities", [])
    benefits = session.get("benefits", [])
    windows = []
    for item in session.get("deadlines", []):
        label = LABEL.search(normalized(item["text"]))
        windows.append({
            "label": label[0] if label else None,
            "condition": "fixed_deadline" if item.get("deadline") else "opening_only",
            "deadline": item.get("deadline"), "url": item["url"],
            **({"opens_at": item["opens_at"]} if item.get("opens_at") else {}),
        })
    title = session["name"]
    fields = fields_for(" ".join([title, *(item["text"] for item in activities)]))
    start, end = session.get("start"), session.get("end")
    return {
        "id": event_id, "school_code": code, "date": session["date"],
        "time": f"{start}〜{end}" if start and end else start,
        "venue": session_venue(session),
        "title": title, "status": "closed" if session["status"] == "full" else session["status"],
        "official_url": session["url"], "registration_url": session.get("registration_url"),
        "source_urls": list(dict.fromkeys([session["url"], *(
            item["url"] for item in (*activities, *benefits, *windows)
        )])),
        "application_windows": windows,
        **({"activities": activities} if activities else {}),
        **({"benefits": benefits} if benefits else {}),
        **({"fields": fields} if fields else {}),
    }


def start_time(event):
    return (event.get("time") or event.get("form_time") or "").split("〜", 1)[0]


def inherit_ids(current, previous, bindings):
    """Make one-to-one matches and preserve assignments even while a session is hidden."""
    old_by_day, new_by_day = defaultdict(list), defaultdict(list)
    for event in previous:
        old_by_day[event["date"]].append(event)
    for event in current:
        new_by_day[event["date"]].append(event)
    result = {event["id"]: bindings[event["id"]] for event in current if event["id"] in bindings}
    used = set(result.values())

    def assign(event, old):
        result[event["id"]] = old["id"]
        used.add(old["id"])

    for day, events in new_by_day.items():
        old = old_by_day[day]
        for event in events:
            if event["id"] not in result:
                matches = [item for item in old if item["id"] == event["id"] and item["id"] not in used]
                if matches:
                    assign(event, matches[0])
        for event in events:
            if event["id"] in result:
                continue
            slot = start_time(event)
            matches = [item for item in old if item["id"] not in used and start_time(item) == slot]
            rivals = [item for item in events if item["id"] not in result and start_time(item) == slot]
            if len(matches) == len(rivals) == 1:
                assign(event, matches[0])
            elif matches:
                venue = event.get("venue")
                same_venue = [item for item in matches if item.get("venue") == venue]
                if len(same_venue) == 1 and sum(item.get("venue") == venue for item in rivals) == 1:
                    assign(event, same_venue[0])
        if len(events) == len(old) == 1 and events[0]["id"] not in result and old[0]["id"] not in used:
            assign(events[0], old[0])
    for event in current:
        key = event["id"]
        if key in result:
            continue
        event_id = key
        salt = 0
        while event_id in used:
            salt += 1
            event_id = hashlib.sha256(f"{key}:{salt}".encode()).hexdigest()[:20]
        result[key] = event_id
        used.add(event_id)
    return result


class ReviewedRequests(SchoolRequests):
    """Reuse a proof response when discovery starts from the same URL."""

    def __init__(self, homepage, pages):
        super().__init__(homepage, allowed_pages=pages)
        self.responses = {}

    def fetch(self, url, hosts):
        if url not in self.responses:
            try:
                answer = super().fetch(url, hosts)
            except (OSError, ValueError) as error:
                self.responses[url] = error
            else:
                self.responses[url] = answer
                self.responses[answer[2]] = answer
        result = self.responses[url]
        if isinstance(result, Exception):
            raise result
        return result


def cached_reviewed_page(requests, source, parser_factory):
    """Parse an already fetched response without allowing a second request."""
    cached = requests.responses.get(source["url"])
    if cached is None or isinstance(cached, Exception):
        return None

    def fetch(_url, _hosts):
        return cached

    try:
        return read_html(source, fetch=fetch, parser_factory=parser_factory)[0]
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def status_notice(text):
    closed = False
    for match in STATUS.finditer(text):
        tail = text[match.end():match.end() + 20]
        if CONDITIONAL_NOTICE.match(tail):
            continue
        if match[0].startswith(("中止", "延期")):
            return "cancelled"
        closed = True
    return "closed" if closed else "scheduled"


class PageDates:
    def __init__(self, page):
        self.lines = [normalized(line) for line in page.blocks]
        self.rows = []
        table_context = {}
        inline_context = inline_path = inline_headings = ()
        for index, (line, headings) in enumerate(zip(self.lines, page.block_headings)):
            year, month = heading_context(headings)
            path = page.block_paths[index]
            if inline_context and (headings != inline_headings or path[:len(inline_path)] != inline_path):
                inline_context = ()
            inline_month = heading_context([line])
            if inline_month[1]:
                inline_context, inline_path, inline_headings = inline_month, path, headings
                if path and index + 1 < len(self.lines) and page.block_headings[index + 1] == headings:
                    next_path = page.block_paths[index + 1]
                    if next_path[:len(path)] != path and next_path[:len(path) - 1] == path[:-1]:
                        inline_path = path[:-1]
            if inline_context:
                year, month = inline_context[0] or year, inline_context[1]
            bare_cell = False
            if table := page.table_rows.get(index):
                number, cells = table
                context = heading_context(cells)
                if context[1] and not any(next(date_references(cell), None) for cell in cells):
                    table_context[number] = context
                year, month = table_context.get(number, (year, month))
                bare_cell = bool(cells and BARE_DAY.fullmatch(cells[0]))
            refs = list(date_references(line, context=(year, month), allow_day_only=bool(month), leading_day=bare_cell))
            self.rows.append(refs)
        alternatives = [*zip(page.options, page.option_headings), *page.event_options,
                        *((alt, scope) for _, alt, scope in page.images)]
        alternatives.extend((text, ()) for text in sorted(getattr(page, "hidden_dates", ())))
        self.alternatives = []
        for text, headings in alternatives:
            year, month = heading_context(headings)
            self.alternatives.extend(date_references(normalized(text), context=(year, month),
                                                     allow_day_only=bool(month)))

    def has_date(self, day):
        return any(all(ref.match(day)) for row in self.rows for ref in row) or any(
            all(ref.match(day)) for ref in self.alternatives
        )

    def seen_days(self):
        for refs in (*self.rows, self.alternatives):
            for ref in refs:
                yield from ref.seen_days()


def watch_page(page, session, dates=None):
    day = date.fromisoformat(session["date"])
    present = False
    closed = False
    dates = dates or PageDates(page)
    lines, mentions = dates.lines, dates.rows
    for i, (line, refs) in enumerate(zip(lines, mentions)):
        for offset, token in enumerate(refs):
            if not all(token.match(day)):
                continue
            present = True
            # Don't borrow notices from another date, clock slot, card or table row.
            left = refs[offset - 1].end if offset else 0
            right = refs[offset + 1].start if offset + 1 < len(refs) else len(line)
            if len(refs) > 1:
                left = token.start
            local = line[max(left, token.start - 80):min(right, token.end + 100)]
            if start := session.get("start"):
                clocks = re.sub(r"([:：]\d{2})\s*[〜~–−-]\s*\d{1,2}:\d{2}", r"\1", local)
                slots = list(re.finditer(r"(?<!\d)\d{1,2}:\d{2}", clocks))
                if slots and all(slot[0].zfill(5) != start for slot in slots):
                    continue
                if len(slots) > 1:
                    index = next(i for i, slot in enumerate(slots) if slot[0].zfill(5) == start)
                    end = slots[index + 1].start() if index + 1 < len(slots) else len(clocks)
                    notice = status_notice(clocks[slots[index].end():end])
                    if notice == "cancelled":
                        return notice
                    closed |= notice == "closed"
                    continue
            # A notice on the next line is scoped to the same event container.
            if (i + 1 < len(lines) and len(refs) == 1 and not mentions[i + 1]
                    and page.block_paths[i] and page.block_paths[i] == page.block_paths[i + 1]
                    and i not in page.table_rows and page.block_headings[i] == page.block_headings[i + 1]):
                local += " " + lines[i + 1][:80]
            notice = status_notice(local)
            if notice == "cancelled":
                return notice
            closed |= notice == "closed"
    if closed:
        return "closed"
    if present or any(all(ref.match(day)) for ref in dates.alternatives):
        return "present"
    if session.get("date_unobservable"):
        title = "".join(normalized(session["name"]).split())
        if len(title) >= 5 and any(
            status_notice(line) == "cancelled"
            and any(title in "".join(text.split()) for text in (line, *headings[-1:]))
            for line, refs, headings in zip(lines, mentions, page.block_headings) if not refs
        ):
            return "cancelled"
        return "unconfirmed"
    return "missing"


def watch_reviewed(sessions, previous, now, requests):
    watched = dict(previous)
    by_url = defaultdict(list)
    for key, session in sessions.items():
        if session["date"] >= now.date().isoformat():
            by_url[session["url"]].append(key)
    urls = sorted(by_url, key=lambda url: (min(watched.get(key, {}).get("attempted_at", "") for key in by_url[url]), url))
    checked_at = now.isoformat(timespec="seconds")
    for url in urls:
        if requests.count >= MAX_REQUESTS:
            break
        try:
            page, _ = read_html({"url": url}, fetch=requests.fetch, parser_factory=ReviewedHTML)
            if not (page.blocks or page.options or page.event_options or page.images or getattr(page, "hidden_dates", ())):
                raise ValueError("no_readable_content")
        except (OSError, ValueError):
            for key in by_url[url]:
                watched[key] = {**watched.get(key, {}), "attempted_at": checked_at, "misses": 0, "unconfirmed": False}
            continue
        dates = PageDates(page)
        for key in by_url[url]:
            prior = watched.get(key, {})
            observation = watch_page(page, sessions[key], dates)
            if prior.get("attempted_at") == checked_at:
                continue
            item = {**prior, "attempted_at": checked_at, "unconfirmed": observation == "unconfirmed"}
            if observation == "missing":
                item["misses"] = min(2, prior.get("misses", 0) + 1)
                if item["misses"] == 2:
                    item["removed"] = True
            elif observation == "unconfirmed":
                item.update(misses=0, removed=False)
            else:
                item.update(misses=0, removed=False, checked_at=checked_at)
                if observation in {"cancelled", "closed"} and prior.get("status") != "cancelled":
                    item["status"] = observation
            watched[key] = item
    return watched


def reviewed_session_records(code, snapshot):
    sessions = {}
    for session in snapshot["sessions"]:
        event_id, _, _ = session_identity(code, [{
            **session, "start": session.get("start"), "venue": session_venue(session),
        }])
        sessions[event_id] = session
    return sessions


def collect_reviewed(school, snapshot, previous, now):
    from .date_judge.candidates import TrialHTML
    from .date_judge.queue import add_page_questions, prune_questions

    requests = ReviewedRequests(snapshot["home"], snapshot["pages"])
    sessions = reviewed_session_records(school["code"], snapshot)
    current = watch_reviewed(sessions, previous.get("watch", {}), now, requests)
    rows = []
    questions = prune_questions(snapshot, previous.get("questions", []), now)
    question_stats = Counter()
    fetched_pages = 0
    checked = datetime.fromisoformat(snapshot["checked_at"])
    for url in snapshot["pages"]:
        if requests.count >= MAX_REQUESTS and url not in requests.responses:
            continue
        try:
            page, _, discovered = fetch_candidates({"kind": "calendar", "url": url, "weekday_year": True}, now.date(),
                                                   requests, follow_links=False)
        except (OSError, ValueError):
            continue
        fetched_pages += 1
        question_page = cached_reviewed_page(requests, {"kind": "calendar", "url": url}, TrialHTML)
        if question_page is not None:
            questions, page_stats = add_page_questions(school, snapshot, question_page, url, now, questions)
            question_stats.update(page_stats)
        if now > checked:
            rows.extend(row for row in discovered if row["url"] in snapshot["pages"]
                        and row["date"] > checked.astimezone(JAPAN).date().isoformat()
                        and not date_already_seen(snapshot, row["date"]))
    prior_additions = previous.get("additions", {})
    if now <= checked or not fetched_pages:
        additions = prior_additions
    elif fetched_pages < len(snapshot["pages"]):
        # A partial fetch cannot establish disappearance. Add only newly proved rows.
        new = verified_publication(school, {}, rows, timestamp(now), None, now.date())
        additions = {**prior_additions, **new, "events": old_and_new_events(prior_additions, new)}
    else:
        additions = verified_publication(school, prior_additions, rows, timestamp(now), None, now.date())
    checked_by_id = dict(previous.get("addition_checks", {}))
    for event in additions.get("events", []):
        if event["id"] not in additions.get("missing", {}) and any(
            row["date"] == event["date"] and row["url"] in event["source_urls"] for row in rows
        ):
            checked_by_id[event["id"]] = timestamp(now)
    questions = prune_questions(snapshot, questions, now)
    return {**previous, "watch": current, "questions": questions, "question_stats": dict(question_stats),
            "additions": additions, "attempted_at": timestamp(now),
            "addition_checks": {event["id"]: checked_by_id[event["id"]] for event in additions.get("events", [])
                                if event["id"] in checked_by_id}}


def old_and_new_events(previous, updated):
    by_id = {event["id"]: event for record in (previous, updated) for event in record.get("events", [])}
    return list(by_id.values())


def publish_reviewed(code, snapshot, saved, previous, now, *, model_decisions=(), publish_model_decisions=False):
    sessions = reviewed_session_records(code, snapshot)
    known = [reviewed_event(code, session, key) for key, session in sessions.items()]
    additions = saved.get("additions", {})
    if publish_model_decisions:
        from .date_judge.publication import model_additions
        model_events = model_additions({"code": code}, model_decisions, timestamp(now), enabled=True)
        additions = {**additions, "events": old_and_new_events(additions, {"events": model_events})}
    reviewed_at = datetime.fromisoformat(snapshot["checked_at"])
    recurring_titles = set(snapshot.get("recurring_titles", []))
    active_additions = [event for event in additions.get("events", [])
                        if event["date"] > reviewed_at.astimezone(JAPAN).date().isoformat()
                        and not date_already_seen(snapshot, event["date"])
                        and recurrence_title(event["title"]) not in recurring_titles]
    ids = inherit_ids([*known, *active_additions], previous, saved.get("ids", {}))
    events = []
    for event in known:
        key = event["id"]
        watch = saved.get("watch", {}).get(key, {})
        if watch.get("removed") or watch.get("status") == "cancelled":
            continue
        event = {**event, "id": ids[key], "status": watch.get("status", event["status"])}
        if sessions[key].get("date_unobservable") and (watch.get("unconfirmed") or not watch.get("attempted_at")):
            if now - reviewed_at <= UNOBSERVABLE_FOR:
                events.append(published_status(event, {"checked_at": snapshot["checked_at"]}, now,
                                               fresh_for=UNOBSERVABLE_FOR))
            continue
        checked_at = watch.get("checked_at", snapshot["checked_at"])
        events.append(published_status(event, {"checked_at": checked_at}, now, fresh_for=STALE_AFTER))
    for event in active_additions:
        missing = additions.get("missing", {}).get(event["id"])
        checked_at = saved.get("addition_checks", {}).get(event["id"], additions["checked_at"])
        freshness = {"checked_at": missing or checked_at, "error": "missing_once" if missing else None}
        events.append(published_status({**event, "id": ids[event["id"]]}, freshness, now))
    return events, ids


def reviewed_state(state, snapshot):
    saved = state.get("reviewed_collection", {})
    revision = short_hash(snapshot)
    if saved.get("revision") != revision:
        saved = {"revision": revision, "ids": saved.get("ids", {}),
                 "questions": saved.get("questions", []),
                 "question_stats": saved.get("question_stats", {})}
    return saved
