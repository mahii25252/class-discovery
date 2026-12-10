"""Keep local review artifacts outside the source tree."""

import argparse
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]


def work_path(value):
    path = Path(value).resolve()
    if path.is_relative_to(REPOSITORY):
        raise argparse.ArgumentTypeError("作業フォルダーはリポジトリの外に指定してください")
    return path


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("正の整数を指定してください")
    return number
