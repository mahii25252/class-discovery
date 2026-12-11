"""Extend dev while preserving both initial sets and add public school identities."""

import argparse
from collections import Counter, defaultdict
from pathlib import Path
import random
import re
import sys

if not __package__:
    sys.path[0] = str(Path(__file__).resolve().parent.parent)

from collector.registry import SCHOOL_TYPES
from collector.reviewed import valid_clock, valid_day
from collector.robots import url_key
from collector.transport import PUBLIC_POLICIES
from scripts.import_reviewed_sessions import audience_key, load_audience_exclusions, load_labels
from trial.settings import BASELINE, HERE, ROOT, SET_SIZES, read, write

SEED = 20261212
GRAY = {"unsure", "invalid_certainty", "invalid_time", "invalid_status", "invalid_name",
        "robots_disallowed_session", "unverified_url", "comment_only_excerpt",
        "missing_excerpt", "evidence_date", "evidence_weekday"}
NO = {"other_audience", "recurring_slots", "cancelled"}


def session_key(item):
    return tuple(item.get(key) for key in ("code", "date", "start", "url", "name", "evidence"))


def eligible(review, report, excluded):
    details = read(report)["details"]
    reasons = defaultdict(set)
    for row in details:
        reasons[session_key(row)].add(row["reason"])
    denied = PUBLIC_POLICIES.known_denied | {
        url_key(row["url"]) for row in details if row["reason"] == "robots_disallowed_page"
    }
    errors = []
    labels = load_labels(review / "labels", errors)
    if any(row["reason"] == "invalid_label_file" for row in errors):
        raise ValueError("invalid review label file")
    exclusions = load_audience_exclusions(review / "audience-exclude.json")
    schools = {}
    for code, source in read(ROOT / "school-reviewed-sessions.json")["schools"].items():
        label = labels.get(code, {})
        if code in excluded or label.get("readable") is not True or code[:2] not in SCHOOL_TYPES:
            continue
        manifest = read(review / "pages" / code / "pages.json")["pages"]
        saved = {row["final_url"] for row in manifest if row["status"] == "saved"
                 and not any(url_key(row[key]) in denied for key in ("url", "final_url"))}
        if not any(url in saved for url in source["pages"]):
            continue

        dates = {}
        for item in source["sessions"]:
            if item["date"] >= BASELINE.isoformat() and item["status"] != "cancelled":
                truth = dates.setdefault(item["date"], {"label": "yes", "starts": [], "urls": []})
                if item.get("start") not in truth["starts"]:
                    truth["starts"].append(item.get("start"))
                if item["url"] not in truth["urls"]:
                    truth["urls"].append(item["url"])
        for item in label["sessions"]:
            day = item.get("date")
            if not valid_day(day) or day < BASELINE.isoformat() or day in dates:
                continue
            why = reasons.get(session_key({**item, "code": code}), set())
            if (why & NO or item.get("status") == "cancelled"
                    or audience_key(item) in exclusions.get(code, {})):
                continue
            if why & GRAY or item.get("certainty") == "unsure":
                dates[day] = {"label": "gray", "starts": [], "urls": []}
        for truth in dates.values():
            truth["starts"] = sorted(truth["starts"], key=lambda value: (value is None, value))
            if not all(value is None or valid_clock(value) for value in truth["starts"]):
                raise ValueError("invalid published start")
            truth["urls"].sort()
        schools[code] = {"code": code, "home": source["home"], "pages": source["pages"],
                         "dates": dict(sorted(dates.items()))}
    return schools


def additional(schools):
    rng = random.Random(SEED)
    positive, negative = [], []
    for _, school in sorted(schools.items()):
        target = positive if any(row["label"] == "yes" for row in school["dates"].values()) else negative
        target.append(school)
    selected = rng.sample(positive, 14) + rng.sample(negative, 6)
    rng.shuffle(selected)
    return selected


def municipality(address):
    tokyo = address.startswith("東京都")
    address = re.sub(r"^(?:東京都|北海道|京都府|大阪府|.{2,3}県)\s*", "", address)
    if tokyo and (match := re.match(r"[^\d市町村]{1,7}区", address)):
        return match[0]
    if match := re.match(r"[^\d]{1,9}?郡([^\d]{1,12}?[町村])", address):
        return match[1]
    if match := re.match(r"([^\d]{1,12}?市市|[^\d]{1,12}?市)([^\d市区町村]{1,5}区)?", address):
        return match[1] + (match[2] or "")
    if match := re.match(r"[^\d]{1,12}?[区町村]", address):
        return match[0]
    return ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-dir", type=Path, default=ROOT.parent / "review")
    parser.add_argument("--report", type=Path, default=ROOT.parent / "preview" / "final-report.json")
    parser.add_argument("--registry", type=Path, default=ROOT.parent / "preview" / "catalog2" / "registry.json")
    args = parser.parse_args()
    dev_path = HERE / "schools-dev.json"
    dev = read(dev_path)
    test = read(HERE / "schools-test.json")
    codes = {row["code"] for row in dev + test}
    if len(codes) != len(dev) + len(test) or len(test) != SET_SIZES["test"]:
        raise ValueError("unexpected fixed dev/test split")
    if len(dev) == 20:
        dev += additional(eligible(args.review_dir, args.report, codes))
    if len(dev) != SET_SIZES["dev"]:
        raise ValueError("unexpected dev size")
    registry = {row["code"]: row for row in read(args.registry)["schools"]}
    localities = {municipality(row["address"]) for row in registry.values()}
    prefectures = {row["prefecture"] for row in registry.values()}
    identities = {}
    for code in sorted({row["code"] for row in dev + test}):
        public = registry[code]
        identities[code] = {"name": public["name"], "municipality": municipality(public["address"])}
    write(HERE / "school-identities.json", identities)
    write(HERE / "localities.json", {"municipalities": sorted(localities - {""}),
                                      "prefectures": sorted(prefectures)})
    write(dev_path, dev)
    print("dev", len(dev), dict(sorted(Counter(row["code"][:2] for row in dev).items())))


if __name__ == "__main__":
    main()
