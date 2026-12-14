"""Score school/date decisions and distinguish extraction from classification."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

if not __package__:
    sys.path[0] = str(Path(__file__).resolve().parent.parent)

from trial.settings import BASELINE, HERE, LAST_DAY, MODELS, matrix, read, selected_sets, write
from trial.verification import NEW_RULES

METHODS = ("R", "E_raw", "E", "E_or_R", "E_and_R")


def ratio(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else None


def predictions(method, *, raw=False):
    result = defaultdict(lambda: {"urls": set(), "starts": set()})
    for row in method["decisions"]:
        if row["raw_event" if raw else "event"]:
            result[row["date"]]["urls"].add(row["url"])
            if not raw and row["start"] is not None:
                result[row["date"]]["starts"].add(row["start"])
    return result


def methods_for(result):
    methods = result["methods"]
    ready = {key: (predictions(value), value["seconds"]) for key, value in methods.items()
             if key in ("R", "E") and value["status"] == "complete"}
    if "E" in ready and all("raw_event" in row for row in methods["E"]["decisions"]):
        ready["E_raw"] = predictions(methods["E"], raw=True), methods["E"]["seconds"]
    if not {"E", "R"} <= ready.keys():
        return ready
    (first, first_seconds), (second, second_seconds) = ready["E"], ready["R"]
    empty = {"urls": set(), "starts": set()}
    for union in (True, False):
        joined = {}
        for day in (first.keys() | second.keys() if union else first.keys() & second.keys()):
            a, b = first.get(day, empty), second.get(day, empty)
            joined[day] = {"urls": a["urls"] | b["urls"],
                           "starts": a["starts"] | b["starts"] if union else a["starts"] & b["starts"]}
        ready["E_or_R" if union else "E_and_R"] = joined, first_seconds + second_seconds
    return ready


def verification(schools, truth=None):
    truth = truth or {}
    school_map = schools if hasattr(schools, "values") else {}
    school_values = schools.values() if hasattr(schools, "values") else schools
    methods = [school["methods"].get("E", {}) for school in school_values]
    requests = [row for method in methods for row in method.get("requests", ())]
    decisions = [row for method in methods for row in method.get("decisions", ())]
    reasons = Counter(reason for row in decisions for reason in row.get("reasons", ()))
    null = reasons.pop("model_null", 0)
    time_removed = reasons.pop("start_not_in_excerpt", 0)
    reasons.pop("inference_error", None)
    rejected = sum(row.get("raw_event") is True and not row["event"] for row in decisions)
    yes_removed = 0
    for code, labels in truth.items():
        result = school_map.get(code)
        if result is None:
            continue
        raw = defaultdict(list)
        final = set()
        for row in result.get("methods", {}).get("E", {}).get("decisions", ()):
            if row.get("raw_event"):
                raw[row["date"]].append(row)
            if row.get("event"):
                final.add(row["date"])
        yes_removed += sum(day not in final and any(
            set(row.get("reasons", ())) & NEW_RULES for row in rows
        ) for day, rows in raw.items() if labels.get(day, {}).get("label") == "yes")
    return {"model_null": null, "start_removed": time_removed, "rejected": rejected,
            "reasons": dict(sorted(reasons.items())),
            "new_rule_rejections": dict(sorted((reason, count) for reason, count in reasons.items()
                                                if reason in NEW_RULES)),
            "new_rule_yes_removed": yes_removed,
            "errors": dict(sorted(Counter(row["error"] for row in requests if "error" in row).items()))}


def locations(code, day, urls):
    return [{"code": code, "url": url, "date": day} for url in sorted(urls)]


class Score:
    def __init__(self):
        self.counts = Counter()
        self.seconds = 0
        self.errors = {key: [] for key in ("false_positive", "false_negative", "date_not_found",
                                          "truth_page_unavailable")}

    def school(self, code, truth, pages, universe, predicted, seconds, *, compare_start=True):
        self.counts["scored_schools"] += 1
        self.seconds += seconds
        pages_read = {page["url"] for page in pages if page["status"] == "complete"}
        candidates = {day for page in pages if page["status"] == "complete" for day in page["candidates"]}
        school_wrong = False
        for day in sorted(universe):
            target = truth.get(day, {})
            label = target.get("label", "no")
            if label == "gray":
                self.counts["gray"] += 1
                continue
            expected, actual = label == "yes", day in predicted
            if expected and day not in candidates:
                self.counts["yes_without_candidate"] += 1
            if expected and actual:
                self.counts["true_positive"] += 1
                starts = {value for value in target["starts"] if value is not None}
                if starts and compare_start:
                    self.counts["known_start_dates"] += 1
                    self.counts["exact_start_dates"] += starts == predicted[day]["starts"]
            elif actual:
                self.counts["false_positive"] += 1
                self.errors["false_positive"].extend(locations(code, day, predicted[day]["urls"]))
                school_wrong = True
            elif expected:
                urls = target["urls"]
                if day in candidates:
                    reason = "false_negative"
                elif pages_read.intersection(urls):
                    reason = "date_not_found"
                else:
                    reason = "truth_page_unavailable"
                self.counts[reason] += 1
                self.errors[reason].extend(locations(code, day, urls))
                school_wrong = True
            else:
                self.counts["true_negative"] += 1
        self.counts["exact_schools"] += not school_wrong

    def results(self, total, include_errors):
        c = self.counts
        tp, fp, fn = (c[key] for key in ("true_positive", "false_positive", "false_negative"))
        return {**{key: c[key] for key in (
            "scored_schools", "exact_schools", "true_positive", "true_negative", "false_positive",
            "false_negative", "date_not_found", "truth_page_unavailable", "yes_without_candidate",
            "gray", "known_start_dates", "exact_start_dates")},
            "unscored_schools": total - c["scored_schools"],
            "correct_dates": tp + c["true_negative"],
            "precision": ratio(tp, tp + fp),
            "recall": ratio(tp, tp + fn),
            "end_to_end_recall": ratio(tp, tp + fn + c["date_not_found"] + c["truth_page_unavailable"]),
            "start_accuracy": ratio(c["exact_start_dates"], c["known_start_dates"]),
            "seconds_per_school": ratio(self.seconds, c["scored_schools"]),
            **({"errors": self.errors} if include_errors else {})}


def score(truth, results, models, include_errors):
    by_model = defaultdict(dict)
    for result in results:
        model = result["model"]
        for code, school in result["schools"].items():
            if code not in truth or code in by_model[model]:
                raise ValueError("unexpected or duplicate school result")
            by_model[model][code] = school
    output = {}
    for model in sorted(by_model.keys() | set(models)):
        schools = by_model[model]
        totals = {key: Score() for key in METHODS}
        counts = Counter(school["status"] for school in schools.values())
        counts["missing_result"] = len(truth) - len(schools)
        for code, school in sorted(schools.items()):
            labels = truth[code]
            ready = methods_for(school)
            universe = set(labels)
            for page in school["pages"]:
                universe.update(page["candidates"])
            for predicted, _ in ready.values():
                universe.update(predicted)
            for method, (predicted, seconds) in ready.items():
                totals[method].school(code, labels, school["pages"], universe, predicted, seconds,
                                      compare_start=method != "E_raw")
        output[model] = {
            "schools": dict(counts),
            "unprocessed_schools": sum(counts[key] for key in ("missing_result", "pending", "budget", "running")),
            "unavailable_pages": sum(page["status"] != "complete" for school in schools.values()
                                     for page in school["pages"]),
            "seconds_per_attempted_school": ratio(sum(s.get("seconds", 0) for s in schools.values()),
                                                 sum("seconds" in s for s in schools.values())),
            "methods": {method: total.results(len(truth), include_errors) for method, total in totals.items()},
        }
        output[model]["methods"]["E"]["verification"] = verification(schools, truth)
    return output


def truth_from(path):
    return {row["code"]: {day: label for day, label in row["dates"].items()
                          if BASELINE.isoformat() <= day <= LAST_DAY.isoformat()}
            for row in read(path)}


def score_sets(truth, results, models, include_errors):
    by_set = {group: [] for group in truth}
    for result in results:
        sets = [group for group, schools in truth.items() if result["schools"].keys() & schools.keys()]
        group = result.get("set")
        if group is None and len(sets) == 1:
            group = sets[0]
        if group is None and not result["schools"]:
            continue
        if group not in truth or result["schools"].keys() - truth[group].keys():
            raise ValueError("unexpected result set or school")
        by_set[group].append(result)
    return {group: score(expected, by_set[group], models, include_errors) for group, expected in truth.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--schools", type=Path)
    sources.add_argument("--config", type=Path)
    parser.add_argument("--model", action="append", default=[], choices=MODELS)
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("results", nargs="*", type=Path)
    args = parser.parse_args()
    results = [read(path) for path in args.results]
    if args.config:
        config = read(args.config)
        matrix(config)
        sets = selected_sets(config["set"])
        output = score_sets({group: truth_from(HERE / f"schools-{group}.json") for group in sets},
                            results, args.model + config["models"], not args.summary)
        if len(sets) == 1:
            output = output[sets[0]]
    else:
        output = score(truth_from(args.schools), results, args.model, not args.summary)
    if args.out is not None:
        write(args.out, output)
    else:
        print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
