"""Validate saved review labels and build the checked school calendar without network access."""

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime
import json
from pathlib import Path
import re
import sys
from typing import NamedTuple

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from collector.discovery import clean_url, domain
from collector.event_details import short_public_text
from collector.registry import SCHOOL_CODE, read_json, write_json
from collector.reviewed import (
    DEFAULT_REVIEWED_FILE, PageDates, absolute_https, normalized, scoped_url, session_key,
    valid_clock, valid_day, valid_window, validate_reviewed,
)
from collector.reviewed_dates import date_references, evidence_date_check
from collector.reviewed_html import ReviewedHTML, quote_key
from collector.reviewed_recurrence import recurrence_title, recurring_slot_indices
from collector.robots import url_key
from collector.sources import read_html
from collector.transport import DENY_FILE

PAGE_HEADER = re.compile(r"^## (https?://\S+)\s*$")
CONSULTATION = re.compile(r"個別相談|進路相談|出願相談")


class SavedPage(NamedTuple):
    checked_at: datetime
    lines: list
    dates: PageDates
    html: ReviewedHTML


class EvidencePages:
    def __init__(self, saved):
        self.saved = saved
        self.text = {url: "\0".join(map(quote_key, page.lines)) for url, page in saved.items()}
        self.html = {}
        self.comments = {}

    def find(self, text, preferred):
        if not isinstance(text, str) or not (key := quote_key(text)):
            return None
        urls = ([preferred] if preferred in self.saved else []) + [url for url in self.saved if url != preferred]
        for url in urls:
            if key in self.text[url]:
                return url, "text"
        for url in urls:
            if url not in self.html:
                self.html[url] = self.saved[url].html.searchable_html()
            if key in self.html[url]:
                return url, "html"
        return None


    def comment_source(self, text):
        if not isinstance(text, str) or not (key := quote_key(text)):
            return None
        for url, page in self.saved.items():
            if url not in self.comments:
                self.comments[url] = "\0".join(map(quote_key, page.html.comments))
            if key in self.comments[url]:
                return url
        return None


def saved_pages(path, home, manifest, report, excluded):
    lines_by_url = defaultdict(list)
    url = None
    for line in (path / "pages.txt").read_text(encoding="utf-8").splitlines():
        if match := PAGE_HEADER.fullmatch(line):
            url = match[1]
        elif url and not line.startswith("取得元 "):
            lines_by_url[url].append(line)
    captured = {}
    for page in manifest:
        url = page.get("final_url")
        if page["status"] != "saved" or not url:
            continue
        if any(url_key(value) in excluded for value in (url, page.get("url")) if value):
            report("robots_disallowed_page", url=url)
            continue
        if not scoped_url(home, url):
            report("page_outside_scope", url=url)
            continue
        timestamp = datetime.fromisoformat(page["fetched_at"])
        if timestamp.utcoffset() is None:
            raise ValueError("fetched_at needs a time zone")
        try:
            raw = (path / Path(page["file"]).name).read_bytes()
            charset = page.get("detected_encoding") or page.get("charset") or ""
            encoding, separator, _ = charset.partition(" (replacement)")
            parsed, _ = read_html({"url": url}, fetch=lambda *_: (raw, encoding, url), parser_factory=ReviewedHTML,
                                  decode_errors="replace" if separator else "strict")
        except (OSError, ValueError) as error:
            report("invalid_saved_page", url=url, error=str(error))
            continue
        captured[url] = SavedPage(timestamp, lines_by_url[url], PageDates(parsed), parsed)
    return captured


def session_reason(item, baseline, home, excluded):
    if item.get("certainty") != "sure":
        return "unsure" if item.get("certainty") == "unsure" else "invalid_certainty"
    if item.get("status") == "cancelled":
        return "cancelled"
    day = item.get("date")
    if not valid_day(day):
        return "invalid_date"
    if day < baseline:
        return "past"
    start, end = item.get("start"), item.get("end")
    if not all(value is None or valid_clock(value) for value in (start, end)):
        return "invalid_time"
    if item.get("status") not in ("scheduled", "open", "closed", "full"):
        return "invalid_status"
    if not isinstance(item.get("name"), str) or not item["name"].strip():
        return "invalid_name"
    url = item.get("url")
    if absolute_https(url) and url_key(url) in excluded:
        return "robots_disallowed_session"
    if not scoped_url(home, url):
        return "unverified_url"
    return None


def report_source(source, field, original, text, report):
    url, medium = source
    if medium == "html":
        report("excerpt_from_html", field=field, url=url, evidence=text)
    if url != original:
        report("source_url_corrected", field=field, url=url, previous_url=original, evidence=text)
    return url


def import_session(item, proof_url, home, evidence, report, names, excluded):
    session = {key: item[key] for key in ("date", "name", "status", "url", "evidence")}
    session["url"] = proof_url
    verified_activities = []
    for key, kind in (("start", str), ("end", str), ("venue", str), ("audience", str), ("online", bool)):
        if isinstance(item.get(key), kind) and item[key]:
            session[key] = item[key]
    if session.get("start") and session.get("end") and session["end"] <= session["start"]:
        report("end_dropped", end=session.pop("end"))
    if url := item.get("registration_url"):
        if absolute_https(url) and url_key(url) in excluded:
            report("robots_disallowed_registration", url=url)
        elif scoped_url(home, url):
            session["registration_url"] = url
        else:
            report("registration_url_outside_scope", url=url)
    for key in ("activities", "benefits", "deadlines"):
        kept = []
        items = item.get(key, [])
        if not isinstance(items, list):
            report(f"invalid_{key}")
            continue
        for detail in items:
            if not isinstance(detail, dict):
                report(f"invalid_{key}")
                continue
            text, url = detail.get("text"), detail.get("url")
            if absolute_https(url) and url_key(url) in excluded:
                report(f"{key}_robots_disallowed", url=url, evidence=text)
                continue
            if not scoped_url(home, url):
                report(f"{key}_unverified_url", url=url, evidence=text)
                continue
            source = evidence.find(text, url)
            if source is None:
                if comment := evidence.comment_source(text):
                    report(f"{key}_comment_only_excerpt", url=comment, evidence=text)
                else:
                    report(f"{key}_missing_excerpt", url=url, evidence=text)
                continue
            url = report_source(source, key, url, text, report)
            if key == "activities":
                verified_activities.append(text)
            if key != "deadlines":
                text = short_public_text(text, names)
                if not text:
                    reason = "hidden_excerpt" if (names or {}).get(detail["text"]) == "" else "long_excerpt"
                    report(f"{key}_{reason}", url=url, evidence=detail["text"])
                    continue
            entry = {"text": text, "url": url}
            if key == "benefits":
                if detail.get("kind") not in ("transport", "gift", "other"):
                    report("invalid_benefit_kind", evidence=text)
                    continue
                entry["kind"] = detail["kind"]
            if key == "deadlines":
                entry.update({field: detail[field] for field in ("opens_at", "deadline") if detail.get(field) is not None})
                if not valid_window(entry):
                    report("invalid_application_window", evidence=text)
                    continue
            if entry not in kept:
                kept.append(entry)
        if kept:
            session[key] = kept
    return session, verified_activities


def combine_sessions(sessions, *, consultation=False):
    records = sorted(sessions, key=lambda s: (s.get("start") or "99:99", s["url"], s["name"], s["evidence"]))
    first = records[0].copy()
    if len(records) == 1:
        return first
    first["name"] = "・".join(dict.fromkeys(record["name"] for record in records))
    states = {record["status"] for record in records}
    if states == {"full"}:
        first["status"] = "full"
    elif states <= {"closed", "full"} or not consultation and states & {"closed", "full"}:
        first["status"] = "closed"
    else:
        first["status"] = "open" if "open" in states else "scheduled"
    for field in ("activities", "benefits", "deadlines"):
        combined = []
        for record in records:
            for entry in record.get(field, []):
                if entry not in combined:
                    combined.append(entry)
        if combined:
            first[field] = combined
    registration = {record["registration_url"] for record in records if record.get("registration_url")}
    if len(registration) == 1:
        first["registration_url"] = registration.pop()
    elif len(registration) > 1:
        first.pop("registration_url", None)
    if consultation:
        ends = [record.get("end") for record in records]
        if all(ends):
            first["end"] = max(ends)
        else:
            first.pop("end", None)
    elif not first.get("end"):
        ends = {record["end"] for record in records if record.get("end")}
        if len(ends) == 1:
            first["end"] = ends.pop()
    return first


def merge_sessions(items):
    consultations = defaultdict(list)
    exact = defaultdict(list)
    for raw, session in items:
        if CONSULTATION.search(session["name"]) and (raw.get("type") == "consultation" or (
            raw.get("type") in ("school_info", "other")
            and re.search(r"個別相談\s*[/・／]|^(?:個別|進路|出願)相談(?:会|[（(\s]|$)", session["name"])
        )):
            consultations[session["date"], session_key(session)[2]].append(session)
        else:
            exact[session_key(session)].append(session)
    for records in consultations.values():
        merged = combine_sessions(records, consultation=True)
        exact[session_key(merged)].append(merged)
    return [combine_sessions(exact[key]) for key in sorted(exact, key=lambda k: (k[0], k[1] or "", k[2]))]


def audience_key(item):
    start = item.get("start")
    return item.get("date"), None if start == "" else start, item.get("name")


def load_audience_exclusions(path):
    rows = read_json(path, [])
    if not isinstance(rows, list):
        raise ValueError("対象者の除外一覧はJSON配列で指定してください")
    exclusions = defaultdict(dict)
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("対象者の除外一覧に不正な行があります")
        code, why = row.get("code"), row.get("why")
        day, start, name = audience_key(row)
        if not ("start" in row and isinstance(code, str) and SCHOOL_CODE.fullmatch(code) and valid_day(day)
                and (start is None or valid_clock(start)) and isinstance(name, str) and name.strip()
                and isinstance(why, str) and why.strip()):
            raise ValueError("対象者の除外一覧の学校コード・日付・時刻・名前・理由を確認してください")
        exclusions[code][day, start, name] = why
    return exclusions


def import_school(label, path, baseline, log, *, excluded=frozenset(), names=None, audience_exclusions=None):
    code = label["code"]

    def report(reason, **details):
        log.append({"code": code, "reason": reason, **details})

    if label.get("readable") is not True:
        report("unreadable_school")
        return None
    try:
        info = read_json(path / "school.json", {})
        homes = [info.get("official_homepage"), *(row["url"] for row in info.get("sources", [])
                                                  if row.get("kind") == "calendar")]
        homes = list(dict.fromkeys(url for raw in homes if raw and (url := clean_url(raw, raw))
                                   and scoped_url(url, url)))
        manifest = read_json(path / "pages.json", {})["pages"]
        urls = [page["final_url"] for page in manifest if page["status"] == "saved" and page.get("final_url")]
        home = homes[0] if homes else None
        if home and not any(scoped_url(home, url) for url in urls):
            # A registered calendar can supply the scope when the homepage entry is
            # a directory or a different domain that has no saved page.
            home = next((seed for seed in homes[1:] if domain(seed) != domain(home)
                         and any(scoped_url(seed, url) for url in urls)), home)
        if not home:
            report("school_scope_missing")
            return None
        # A denied requested URL also invalidates a saved copy named by its redirect destination.
        excluded = excluded | {
            url_key(page["final_url"]) for page in manifest if page.get("final_url")
            and page.get("url") and url_key(page["url"]) in excluded
        }
        saved = saved_pages(path, home, manifest, report, excluded)
    except (OSError, ValueError, KeyError, TypeError, LookupError) as error:
        report("invalid_saved_pages", error=str(error))
        return None
    if not saved:
        report("no_saved_pages")
        return None
    seen = set()
    evidence = EvidencePages(saved)
    for page in saved.values():
        seen.update(page.dates.seen_days())
        for line in page.lines:
            visible = re.sub(r"https?://[^\s>]+", "", line)
            for ref in date_references(normalized(visible)):
                seen.update(ref.seen_days())
    for item in [*label["sessions"], *label.get("traps", [])]:
        if valid_day(item.get("date")):
            seen.add(item["date"])
    audience_exclusions = audience_exclusions or {}
    # Keep excluded dates blocked even when a replacement batch omits the session.
    seen.update(day for day, _, _ in audience_exclusions)

    sessions = []
    for item in label["sessions"]:
        context = {key: item.get(key) for key in ("name", "date", "start", "url", "evidence")}
        key = audience_key(item)
        if all(value is None or isinstance(value, str) for value in key) and key in audience_exclusions:
            report("other_audience", why=audience_exclusions[key], **context)
            continue
        reason = session_reason(item, baseline, home, excluded)
        if reason:
            report(reason, **context)
            continue
        source = evidence.find(item.get("evidence"), item["url"])
        if source is None:
            if comment := evidence.comment_source(item.get("evidence")):
                report("comment_only_excerpt", **{**context, "url": comment})
            else:
                report("missing_excerpt", **context)
            continue
        day = date.fromisoformat(item["date"])
        reason, month_missing = evidence_date_check(item["evidence"], day)
        if reason:
            report(reason, **context)
            continue

        def report_detail(reason, **details):
            report(reason, **{**context, **details})

        if month_missing:
            report_detail("month_not_in_excerpt")
        proof_url = report_source(source, "session", item["url"], item["evidence"], report_detail)
        session, verified_activities = import_session(item, proof_url, home, evidence, report_detail, names, excluded)
        if not saved[session["url"]].dates.has_date(day):
            session["date_unobservable"] = True
            report_detail("date_unobservable")
        sessions.append(({**item, "verified_activities": verified_activities}, session))
    recurring = recurring_slot_indices(sessions)
    kept = []
    for index, (raw, session) in enumerate(sessions):
        if index in recurring:
            report("recurring_slots", type=raw.get("type"),
                   **{key: session.get(key) for key in ("date", "name", "start", "venue", "url", "evidence")})
        else:
            kept.append((raw, session))
    merged = merge_sessions(kept)
    if len(kept) > len(merged):
        report("merged", count=len(kept) - len(merged))
    recurring_titles = sorted({recurrence_title(sessions[index][1]["name"]) for index in recurring})
    return {"home": home, "checked_at": max(page.checked_at for page in saved.values()).isoformat(timespec="seconds"),
            "pages": list(saved), "seen": sorted(seen), "sessions": merged,
            **({"recurring_titles": recurring_titles} if recurring_titles else {})}


def load_labels(folder, log):
    labels = {}
    files = sorted(folder.glob("*.json"), key=lambda path: (
        path.name.startswith("u"),
        [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", path.name)],
    ))
    for path in files:
        try:
            batch = read_json(path, {})["schools"]
            if not isinstance(batch, list) or not all(
                isinstance(label, dict) and isinstance(label.get("code"), str)
                and SCHOOL_CODE.fullmatch(label["code"]) and isinstance(label.get("sessions"), list)
                and isinstance(label.get("traps", []), list)
                and all(isinstance(item, dict) for item in [*label["sessions"], *label.get("traps", [])])
                for label in batch
            ):
                raise ValueError("invalid schools")
        except (OSError, ValueError, KeyError, TypeError) as error:
            log.append({"file": path.name, "reason": "invalid_label_file", "error": str(error)})
            continue
        for label in batch:
            code = label["code"]
            if code in labels:
                log.append({"code": code, "file": path.name, "reason": "superseded_school"})
            labels[code] = label
    return labels


def reason_summary(log):
    counts = Counter()
    schools = defaultdict(set)
    examples = defaultdict(list)
    for item in log:
        reason = item["reason"]
        counts[reason] += item.get("count", 1)
        if code := item.get("code"):
            schools[reason].add(code)
        if len(examples[reason]) < 5:
            examples[reason].append({key: value for key, value in item.items() if key != "reason"})
    return {reason: {"count": count, "school_count": len(schools[reason]), "examples": examples[reason]}
            for reason, count in counts.items()}


def allowed_previous(data, excluded):
    """Carry skipped schools forward while honoring new exclusions."""
    schools = {}
    for code, school in validate_reviewed(data).items():
        pages = [url for url in school["pages"] if url_key(url) not in excluded]
        if not pages:
            continue
        allowed = set(pages)
        sessions = []
        for saved in school["sessions"]:
            if saved["url"] not in allowed:
                continue
            session = dict(saved)
            for field in ("activities", "benefits", "deadlines"):
                if field in session:
                    session[field] = [item for item in session[field] if item["url"] in allowed]
            if session.get("registration_url") and url_key(session["registration_url"]) in excluded:
                session.pop("registration_url")
            sessions.append(session)
        schools[code] = {**school, "pages": pages, "sessions": sessions}
    return schools


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--scratchpad", type=Path, help="Parent of the original review directory")
    inputs.add_argument("--review-dir", type=Path, help="Work directory used by scripts.review.fetch_pages")
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--output", type=Path, default=DEFAULT_REVIEWED_FILE)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--robots-deny", type=Path, help='JSON array of denied URLs or an object with a "bad" array')
    parser.add_argument("--activity-names", type=Path, help="JSON object mapping full excerpts to short names")
    parser.add_argument("--previous", type=Path, help="Previous validated school-reviewed-sessions.json")
    args = parser.parse_args()
    if not valid_day(args.baseline):
        parser.error("--baseline は YYYY-MM-DD で指定してください")
    schools, log = {}, []
    root = args.review_dir or args.scratchpad / "review"
    if args.review_dir:
        capture_settings = read_json(root / "capture.json", {})
        if capture_settings.get("baseline") != args.baseline or not (root / "robots-denied.json").is_file():
            parser.error("ページ保存を完了し、保存時と同じ基準日を指定してください")
    names_file = args.activity_names or root / "activity-names.json"
    try:
        names = read_json(names_file, None if args.activity_names else {})
        if not isinstance(names, dict) or not all(
            isinstance(name, str) and (name == "" or short_public_text(name)) for name in names.values()
        ):
            raise ValueError("体験名・特典名は空文字または1〜40字で指定してください")
        audience_exclusions = load_audience_exclusions(root / "audience-exclude.json")
        excluded = set()
        deny_files = [DENY_FILE]
        if args.review_dir:
            deny_files.append(root / "robots-denied.json")
        deny_files.append(args.robots_deny or (args.scratchpad / "terms" / "robots.json" if args.scratchpad else None))
        for path in filter(None, deny_files):
            urls = read_json(path, None if args.robots_deny == path else [])
            if isinstance(urls, dict):
                urls = urls.get("bad")
            if not isinstance(urls, list) or not all(absolute_https(url) for url in urls):
                raise ValueError("取得不許可のURL一覧を確認してください")
            excluded.update(url_key(url) for url in urls)
        if args.previous:
            schools = allowed_previous(read_json(args.previous, None), excluded)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    labels = load_labels(root / "labels", log)
    counts = {"review_schools": len(labels), "review_sessions": sum(len(label["sessions"]) for label in labels.values())}
    for code, label in labels.items():
        if args.review_dir:
            capture = read_json(root / "pages" / code / "pages.json", {})
            if capture.get("review") != "ready":
                log.append({"code": code, "reason": "capture_not_ready"})
                continue
        snapshot = import_school(label, root / "pages" / code, args.baseline, log, excluded=excluded, names=names,
                                 audience_exclusions=audience_exclusions.get(code))
        if snapshot is not None:
            schools[code] = snapshot
    if not schools:
        parser.error("確認済みデータを作成できる学校がありません")
    data = {"version": 1, "schools": schools}
    validate_reviewed(data)
    write_json(args.output, data)
    size = args.output.stat().st_size
    reasons = dict(sorted(reason_summary(log).items()))
    reason_counts = {reason: detail["count"] for reason, detail in reasons.items()}
    summary = {**counts, "reviewed_schools": len(schools),
               "published_sessions": sum(len(school["sessions"]) for school in schools.values()),
               "bytes": size, "estimate_2100_schools_bytes": round(size * 2100 / len(schools)),
               "reasons": reason_counts}
    report = {"summary": summary, "reasons": reasons, "details": log}
    if args.report:
        write_json(args.report, report)
    else:
        for entry in log:
            print(json.dumps(entry, ensure_ascii=False))
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
