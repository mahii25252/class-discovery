"""Measure candidate recall and D question counts on non-test snapshots."""

import argparse
from pathlib import Path
import random
from statistics import mean, median

from collector.sources import read_html
from trial.candidates import TrialHTML, collect
from trial.pages import StoredPages
from trial.settings import BASELINE, HERE, LAST_DAY, ROOT, read


def measure(schools, directory):
    found = expected = pages = unavailable = 0
    per_school = []
    for school in schools:
        saved = StoredPages(directory / school["code"])
        observed = set()
        questions = 0
        for url in school["pages"]:
            try:
                page, _ = read_html({"url": url}, fetch=saved.fetch, parser_factory=TrialHTML,
                                    decode_errors="replace")
            except (OSError, ValueError):
                unavailable += 1
                continue
            dates = collect(page)
            pages += 1
            questions += len(dates)
            observed.update(dates)
        yes = {day for day in school["yes"] if BASELINE.isoformat() <= day <= LAST_DAY.isoformat()}
        found += len(yes & observed)
        expected += len(yes)
        per_school.append(questions)
    print(f"schools={len(schools)} pages={pages} unavailable_pages={unavailable} "
          f"found={found}/{expected} ({found / expected:.2%}) "
          f"D_questions={sum(per_school)} (mean/median/max={mean(per_school):.1f}/"
          f"{median(per_school):g}/{max(per_school)})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots", type=Path, default=ROOT.parent / "review" / "pages")
    args = parser.parse_args()
    dev = read(HERE / "schools-dev.json")
    excluded = {row["code"] for row in dev[:20] + read(HERE / "schools-test.json")}
    new_dev = {row["code"] for row in dev[20:]}
    public = read(ROOT / "school-reviewed-sessions.json")["schools"]
    pool = sorted(code for code in public if code not in excluded
                  and (args.snapshots / code / "pages.json").is_file())
    # Keep the first trial's comparison group, replacing any overlapping additions.
    sample = [code for code in random.Random(20271231).sample(pool, 220) if code not in new_dev][:200]
    print("dev")
    measure([{**row, "yes": [day for day, truth in row["dates"].items() if truth["label"] == "yes"]}
             for row in dev], args.snapshots)
    print("other")
    measure([{"code": code, "pages": public[code]["pages"],
              "yes": {session["date"] for session in public[code]["sessions"]
                      if session["status"] != "cancelled"}} for code in sample], args.snapshots)


if __name__ == "__main__":
    main()
