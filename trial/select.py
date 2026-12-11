"""Create fixed dev and test sets from local review metadata."""

import argparse
from collections import Counter, defaultdict
from pathlib import Path
import random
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


def eligible(review, report):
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
        if label.get("readable") is not True or code[:2] not in SCHOOL_TYPES:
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


def allocate(target, pools, minimum, reserve, weights):
    """Minimize squared deviation from the observed school-type proportions."""
    kinds = sorted(pools)
    counts = {kind: minimum.get(kind, 0) for kind in kinds}
    capacity = {kind: len(pools[kind]) - reserve.get(kind, 0) for kind in kinds}
    if any(counts[kind] > capacity[kind] for kind in kinds) or sum(counts.values()) > target:
        raise ValueError("infeasible minimum school counts")
    total_weight = sum(weights.values())
    while sum(counts.values()) < target:
        choices = [kind for kind in kinds if counts[kind] < capacity[kind]]
        if not choices:
            raise ValueError("too few schools")
        kind = max(choices, key=lambda key: target * weights[key] / total_weight - counts[key])
        counts[kind] += 1
    return counts


def split(schools):
    rng = random.Random(SEED)
    positive = {kind: [] for kind in SCHOOL_TYPES}
    negative = {kind: [] for kind in SCHOOL_TYPES}
    for code, school in sorted(schools.items()):
        pools = positive if any(row["label"] == "yes" for row in school["dates"].values()) else negative
        pools[code[:2]].append(school)
    weights = [{kind: len(rows) for kind, rows in pools.items()} for pools in (positive, negative)]
    for pools in (positive, negative):
        for items in pools.values():
            rng.shuffle(items)
    result = {}
    for group, size in SET_SIZES.items():
        available = ({kind: 1 for kind in positive} if group == "dev" else {})
        yes = allocate(size * 3 // 5, positive, {kind: 1 for kind in positive}, available, weights[0])
        no = allocate(size * 2 // 5, negative, {kind: max(0, 2 - count) for kind, count in yes.items()},
                      available, weights[1])
        selected = []
        for pools, counts in ((positive, yes), (negative, no)):
            for kind, count in counts.items():
                selected.extend(pools[kind][:count])
                del pools[kind][:count]
        rng.shuffle(selected)
        result[group] = selected
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-dir", type=Path, default=ROOT.parent / "review")
    parser.add_argument("--report", type=Path, default=ROOT.parent / "preview" / "final-report.json")
    args = parser.parse_args()
    for group, schools in split(eligible(args.review_dir, args.report)).items():
        write(HERE / f"schools-{group}.json", schools)
        print(group, len(schools), dict(sorted(Counter(row["code"][:2] for row in schools).items())))


if __name__ == "__main__":
    main()
