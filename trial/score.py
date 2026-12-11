"""Score school/date decisions and distinguish extraction from classification."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

if not __package__:
    sys.path[0] = str(Path(__file__).resolve().parent.parent)

from trial.settings import BASELINE, HERE, LAST_DAY, MODELS, matrix, read, write

METHODS = ("R", "D", "E", "D_or_R", "D_and_R", "E_or_R", "E_and_R", "D_and_E")
COMBINATIONS = (("D", "R", True), ("D", "R", False), ("E", "R", True), ("E", "R", False), ("D", "E", False))


def ratio(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else None


def predictions(method):
    result = defaultdict(lambda: {"urls": set(), "starts": set()})
    for row in method["decisions"]:
        if row["event"]:
            result[row["date"]]["urls"].add(row["url"])
            if row["start"] is not None:
                result[row["date"]]["starts"].add(row["start"])
    return result


def methods_for(result):
    methods = result["methods"]
    ready = {key: (predictions(value), value["seconds"]) for key, value in methods.items()
             if key in ("R", "D", "E") and value["status"] == "complete"}
    for left, right, union in COMBINATIONS:
        if left not in ready or right not in ready:
            continue
        (first, first_seconds), (second, second_seconds) = ready[left], ready[right]
        joined = {}
        empty = {"urls": set(), "starts": set()}
        for day in (first.keys() | second.keys() if union else first.keys() & second.keys()):
            a, b = first.get(day, empty), second.get(day, empty)
            joined[day] = {"urls": a["urls"] | b["urls"],
                           "starts": a["starts"] | b["starts"] if union else a["starts"] & b["starts"]}
        ready[f"{left}_{'or' if union else 'and'}_{right}"] = joined, first_seconds + second_seconds
    return ready


def d_cache(schools):
    requests = []
    pages = []
    for school in schools:
        method = school["methods"].get("D", {})
        requests.extend(request for request in method.get("requests", ()) if request.get("followup"))
        pages.extend(method.get("pages", ()))
    measured = [request for request in requests
                if request.get("cached_tokens") is not None and request.get("input_tokens") is not None]
    cached = sum(request["cached_tokens"] for request in measured)
    prompt = sum(request["input_tokens"] for request in measured)
    return {"followup_requests": len(requests), "measured_followups": len(measured),
            "followups_with_cache": sum(request["cached_tokens"] > 0 for request in measured),
            "cached_tokens": cached, "input_tokens": prompt, "cached_fraction": ratio(cached, prompt),
            "cached_tokens_per_followup": ratio(cached, len(measured)),
            "truncated_pages": sum(page.get("truncated", False) for page in pages)}


def verification(schools, method):
    requests = [row for school in schools for row in school["methods"].get(method, {}).get("requests", ())]
    reasons = Counter(row["verification"] for row in requests if "verification" in row)
    null = reasons.pop("model_null", 0)
    time_removed = reasons.pop("start_not_near_date", 0)
    return {"model_null": null, "start_removed": time_removed, "rejected": sum(reasons.values()),
            "reasons": dict(sorted(reasons.items())),
            "errors": dict(sorted(Counter(row["error"] for row in requests if "error" in row).items()))}


def locations(code, day, urls):
    return [{"code": code, "url": url, "date": day} for url in sorted(urls)]


class Score:
    def __init__(self):
        self.counts = Counter()
        self.seconds = 0
        self.errors = {key: [] for key in ("false_positive", "false_negative", "date_not_found",
                                          "truth_page_unavailable")}

    def school(self, code, truth, pages, universe, predicted, seconds):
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
                if starts:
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
                totals[method].school(code, labels, school["pages"], universe, predicted, seconds)
        output[model] = {
            "schools": dict(counts),
            "unprocessed_schools": sum(counts[key] for key in ("missing_result", "pending", "budget", "running")),
            "unavailable_pages": sum(page["status"] != "complete" for school in schools.values()
                                     for page in school["pages"]),
            "seconds_per_attempted_school": ratio(sum(s.get("seconds", 0) for s in schools.values()),
                                                 sum("seconds" in s for s in schools.values())),
            "methods": {method: total.results(len(truth), include_errors) for method, total in totals.items()},
        }
        output[model]["methods"]["D"]["cache"] = d_cache(schools.values())
        for method in ("D", "E"):
            output[model]["methods"][method]["verification"] = verification(schools.values(), method)
    return output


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
    if args.config:
        config = read(args.config)
        matrix(config)
        args.schools = HERE / f"schools-{config['set']}.json"
        args.model.extend(config["models"])
    truth = {row["code"]: {day: label for day, label in row["dates"].items()
                           if BASELINE.isoformat() <= day <= LAST_DAY.isoformat()}
             for row in read(args.schools)}
    output = score(truth, (read(path) for path in args.results), args.model, not args.summary)
    if args.out is not None:
        write(args.out, output)
    else:
        print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
