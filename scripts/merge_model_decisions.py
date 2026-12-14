"""Merge decisions from this run into the decisions already on the branch."""

import json
import sys


def main(target, local):
    items = {}
    for path in (target, local):
        with open(path, encoding="utf-8") as stream:
            for item in json.load(stream):
                items[(item.get("code"), item.get("url"), item.get("date"))] = item
    with open(target, "w", encoding="utf-8") as stream:
        json.dump(sorted(items.values(), key=lambda item: (item.get("code", ""), item.get("date", ""), item.get("url", ""))),
                  stream, ensure_ascii=False, separators=(",", ":"))
        stream.write("\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
