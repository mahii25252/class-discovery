"""Measure extraction against dev and a fixed, separate set of local snapshots."""

import argparse
from datetime import date
from math import ceil
from pathlib import Path
import random
from statistics import mean, median

from collector.sources import read_html
from trial.candidates import TrialHTML, collect, page_body
from trial.inference import BATCH_SIZE
from trial.pages import StoredPages
from trial.settings import BASELINE, HERE, LAST_DAY, ROOT, read


def measure(schools, directory):
    found = expected = dates = requests = pages = unavailable = chars_a = chars_b = 0
    per_school = []
    for school in schools:
        code = school["code"]
        saved = StoredPages(directory / code)
        observed = set()
        candidates = 0
        for url in school["pages"]:
            try:
                page, _ = read_html({"url": url}, fetch=saved.fetch, parser_factory=TrialHTML,
                                    decode_errors="replace")
            except (OSError, ValueError):
                unavailable += 1
                continue
            items, lines_by_day = collect(page)
            candidates += len(items)
            requests += ceil(len(items) / BATCH_SIZE)
            pages += 1
            chars_b += sum(sum(len(value) for value in item.values()) for item in items)
            chars_a += len(page_body(page, lines_by_day))
            observed.update(item["date"] for item in items)
        yes = {day for day in school["yes"] if BASELINE <= date.fromisoformat(day) <= LAST_DAY}
        found += len(yes & observed)
        expected += len(yes)
        dates += len(observed)
        per_school.append(candidates)
    print(f"schools={len(schools)} pages={pages} unavailable_pages={unavailable} "
          f"found={found}/{expected} ({found / expected:.1%}) "
          f"candidates_per_school(mean/median/max)={mean(per_school):.1f}/{median(per_school):g}/{max(per_school)} "
          f"requests={requests} ({requests / len(schools):.1f}/school) dates={dates / len(schools):.1f}/school "
          f"chars_A={chars_a / len(schools):.0f}/school chars_B={chars_b / len(schools):.0f}/school")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots", type=Path, default=ROOT.parent / "review" / "pages")
    args = parser.parse_args()
    dev = read(HERE / "schools-dev.json")
    excluded = {row["code"] for row in dev + read(HERE / "schools-test.json")}
    public = read(ROOT / "school-reviewed-sessions.json")["schools"]
    pool = sorted(code for code in public if code not in excluded
                  and (args.snapshots / code / "pages.json").is_file())
    sample = random.Random(20271231).sample(pool, 200)
    print("dev")
    measure([{**row, "yes": [day for day, truth in row["dates"].items() if truth["label"] == "yes"]}
             for row in dev], args.snapshots)
    print("other")
    measure([{"code": code, "pages": public[code]["pages"],
              "yes": {session["date"] for session in public[code]["sessions"]
                      if session["status"] != "cancelled"}} for code in sample], args.snapshots)


if __name__ == "__main__":
    main()
