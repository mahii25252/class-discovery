"""Extend dev while preserving both initial sets and add public school identities."""

# This CLI is named ``select.py`` for the existing workflow.  When executed
# directly, Python puts its directory first and the stdlib ``select`` module
# can otherwise be shadowed while importing ``http``/``selectors``.
if __name__ == "select":
    # Python 3.14 on this runner exposes the extension as ``select`` rather
    # than ``_select``.  Load it once with this directory hidden, then restore
    # the module name so the CLI can still be imported normally.
    import importlib
    import os as _os
    import sys as _sys
    _module = _sys.modules.pop("select", None)
    _directory = _os.path.dirname(_os.path.abspath(__file__))
    if _directory:
        _sys.path[:] = [item for item in _sys.path if item != _directory]
    _stdlib_select = importlib.import_module("select")
    if _module is not None:
        _sys.modules["select"] = _module
    globals().update({key: getattr(_stdlib_select, key) for key in dir(_stdlib_select)
                      if not key.startswith("__")})
    _sys.path.insert(0, _os.path.dirname(_directory))

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random
import re
import sys

if not __package__:
    sys.path[0] = str(Path(__file__).resolve().parent.parent)

from collector.registry import SCHOOL_TYPES
from collector.reviewed import valid_clock, valid_day
from scripts.import_reviewed_sessions import load_labels
from trial.school_names import build_index
from trial.settings import BASELINE, HERE, ROOT, SET_SIZES, read, write

SEED = 20261212
TEST2_SEED = 20261214
NO = {"other_audience", "recurring_slots", "cancelled"}


def session_key(item):
    return tuple(item.get(key) for key in ("code", "date", "start", "url", "name", "evidence"))


def eligible(review, report, excluded):
    details = read(report)["details"] if report and report.is_file() else []
    reasons = defaultdict(set)
    for row in details:
        reasons[session_key(row)].add(row["reason"])
    errors = []
    label_dir = review / "labels"
    if not label_dir.is_dir():
        label_dir = review.parent / "labels"
    labels = load_labels(label_dir, errors)
    if any(row["reason"] == "invalid_label_file" for row in errors):
        raise ValueError("invalid review label file")
    schools = {}
    for code, source in read(ROOT / "school-reviewed-sessions.json")["schools"].items():
        label = labels.get(code, {})
        if code in excluded or label.get("readable") is not True or code[:2] not in SCHOOL_TYPES:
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
            if (why & NO or item.get("status") == "cancelled"):
                continue
            # A date present only in the surviving labels is deliberately gray.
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


TEST2_KIND_COUNTS = {"D1": 42, "H1": 39, "F1": 12, "F2": 3, "D2": 2, "G1": 2}
TEST2_POSITIVE_COUNTS = {"D1": 25, "H1": 25, "F1": 7, "F2": 2, "D2": 1, "G1": 0}


def test2(schools):
    rng = random.Random(TEST2_SEED)
    selected = []
    for kind, size in TEST2_KIND_COUNTS.items():
        positive = sorted((school for school in schools.values()
                           if school["code"][:2] == kind
                           and any(row["label"] == "yes" for row in school["dates"].values())),
                          key=lambda school: school["code"])
        negative = sorted((school for school in schools.values()
                           if school["code"][:2] == kind
                           and not any(row["label"] == "yes" for row in school["dates"].values())),
                          key=lambda school: school["code"])
        positive_count = TEST2_POSITIVE_COUNTS[kind]
        selected.extend(rng.sample(positive, positive_count))
        selected.extend(rng.sample(negative, size - positive_count))
    rng.shuffle(selected)
    if len(selected) != SET_SIZES["test2"]:
        raise ValueError("unexpected test2 size")
    return selected


def registry_data(path):
    if path:
        return read(path)["schools"]
    import sys as _sys
    blocked = str(Path(__file__).resolve().parent)
    removed = [item for item in _sys.path if item == blocked]
    _sys.path[:] = [item for item in _sys.path if item != blocked]
    import subprocess
    _sys.path[:0] = removed
    return json.loads(subprocess.check_output(
        ["git", "show", "origin/catalog-data:registry.json"], cwd=ROOT, text=True))["schools"]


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
    parser.add_argument("--report", type=Path, default=None)
    parser.add_argument("--registry", type=Path)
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
    eligible_schools = eligible(args.review_dir, args.report, codes)
    test2_path = HERE / "schools-test2.json"
    test2_rows = test2(eligible_schools)
    if len({row["code"] for row in test2_rows} & codes):
        raise ValueError("test2 overlaps dev/test")
    registry_rows = registry_data(args.registry)
    registry = {row["code"]: row for row in registry_rows}
    localities = {municipality(row["address"]) for row in registry.values()}
    prefectures = {row["prefecture"] for row in registry.values()}
    identities = {}
    all_sets = dev + test + test2_rows
    for code in sorted({row["code"] for row in all_sets}):
        public = registry[code]
        identities[code] = {"name": public["name"], "municipality": municipality(public["address"])}
    write(HERE / "school-identities.json", identities)
    write(HERE / "localities.json", {"municipalities": sorted(localities - {""}),
                                      "prefectures": sorted(prefectures)})
    write(dev_path, dev)
    write(test2_path, test2_rows)
    write(HERE / "school-short-names.json", {"aliases": build_index(registry_rows)})
    print("dev", len(dev), dict(sorted(Counter(row["code"][:2] for row in dev).items())))
    print("test2", len(test2_rows), dict(sorted(Counter(row["code"][:2] for row in test2_rows).items())),
          "positive", sum(any(item["label"] == "yes" for item in row["dates"].values())
                           for row in test2_rows))


if __name__ == "__main__":
    main()
