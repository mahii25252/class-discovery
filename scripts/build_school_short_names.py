"""Rebuild the verifier's short school-name index from registry.json."""

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.date_judge.school_names import build_index
from collector.registry import read_json, write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    schools = read_json(args.registry, {}).get("schools", ())
    write_json(args.output, {"aliases": build_index(schools)})


if __name__ == "__main__":
    main()
