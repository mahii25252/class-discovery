"""Shared dates and the pinned Actions inputs."""

import argparse
from datetime import date
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BASELINE = date(2026, 12, 12)
LAST_DAY = date(2027, 12, 31)
MODELS = ("gemma-26b", "gemma-e4b")
SET_SIZES = {"dev": 40, "test": 100, "test2": 100}


def selected_sets(group):
    if group == "both":
        return ("dev", "test")
    if isinstance(group, str):
        group = [group]
    if (not isinstance(group, list) or not group or
            any(item not in SET_SIZES for item in group) or len(set(group)) != len(group)):
        raise ValueError("invalid set")
    return tuple(group)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def matrix(config):
    group, models, shards = (config[key] for key in ("set", "models", "shards"))
    sets = selected_sets(group)
    if type(shards) is not int or not 1 <= shards <= min(SET_SIZES[item] for item in sets):
        raise ValueError("invalid set or shard count")
    if (not isinstance(models, list) or not models or any(model not in MODELS for model in models)
            or len(set(models)) != len(models) or len(models) * shards > 256):
        raise ValueError("invalid model selection")
    return {"include": [{"set": group, "model": model, "index": i, "total": shards}
                        for group in sets for model in models for i in range(shards)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("asset", choices=("matrix", "plan", "llama", *MODELS))
    args = parser.parse_args()
    if args.asset in ("matrix", "plan"):
        planned = matrix(read(HERE / "config.json"))
        if args.asset == "matrix":
            print(json.dumps(planned, separators=(",", ":")))
        else:
            for group in selected_sets(read(HERE / "config.json")["set"]):
                rows = [row for row in planned["include"] if row["set"] == group]
                if rows:
                    print(f"{group}=" + json.dumps({"include": rows}, separators=(",", ":")))
        return
    url, size, digest = read(HERE / "assets.json")[args.asset]
    print(url, size, digest)


if __name__ == "__main__":
    main()
