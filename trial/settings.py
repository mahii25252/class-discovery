"""Shared dates and the pinned Actions inputs."""

import argparse
from datetime import date
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BASELINE = date(2026, 12, 12)
LAST_DAY = date(2027, 12, 31)
MODELS = ("gemma-e4b", "qwen-9b", "gemma-12b", "gemma-26b", "gpt-oss", "qwen-35b")
LARGE_MODELS = {"gemma-26b", "gpt-oss", "qwen-35b"}
SET_SIZES = {"dev": 40, "test": 100}


def context_size(model):
    return 16384 if model in LARGE_MODELS else 32768


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def matrix(config):
    group, models, shards = (config[key] for key in ("set", "models", "shards"))
    if group not in SET_SIZES or type(shards) is not int or not 1 <= shards <= SET_SIZES[group]:
        raise ValueError("invalid set or shard count")
    if (not isinstance(models, list) or not models or any(model not in MODELS for model in models)
            or len(set(models)) != len(models) or len(models) * shards > 256):
        raise ValueError("invalid model selection")
    return {"include": [{"set": group, "model": model, "index": i, "total": shards}
                        for model in models for i in range(shards)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("asset", choices=("matrix", "llama", *MODELS))
    args = parser.parse_args()
    if args.asset == "matrix":
        print(json.dumps(matrix(read(HERE / "config.json")), separators=(",", ":")))
        return
    url, size, digest = read(HERE / "assets.json")[args.asset]
    print(url, size, digest)


if __name__ == "__main__":
    main()
