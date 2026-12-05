"""Load the national school registry and the verified source configuration."""

import csv
import io
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from .transport import read_public

MEXT_BASE = "https://www.mext.go.jp/content/20260825-mxt_chousa01-000011635_"
ROSTER_URLS = tuple(MEXT_BASE + suffix + ".csv" for suffix in ("2-1", "2-2", "4", "6"))
SCHOOL_TYPES = {
    "D1": "high_school",
    "D2": "secondary_school",
    "F1": "university",
    "F2": "junior_college",
    "G1": "technical_college",
    "H1": "vocational_school",
}
SCHOOL_CODE = re.compile(r"[A-Z]\d{12}\Z")


def read_json(path, default):
    if not path.exists():
        return default
    with path.open(encoding="utf-8") as source:
        return json.load(source)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def parse_csv(raw):
    try:
        data = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        data = raw.decode("cp932")
    rows = csv.reader(io.StringIO(data))
    header = next((row for row in rows if row and row[0] == "学校コード"), [])
    columns = {name.replace("\r", "").replace("\n", ""): i for i, name in enumerate(header)}
    required = ("学校コード", "学校種", "都道府県番号", "学校名", "学校所在地", "属性情報廃止年月日")
    if any(name not in columns for name in required):
        raise ValueError("学校コードCSVの必須列を確認できません")
    for row in rows:
        if len(row) < len(header):
            continue
        code, kind, prefecture, name, address, abolished = (
            row[columns[column]].strip() for column in required
        )
        if kind[:2] not in SCHOOL_TYPES or not SCHOOL_CODE.fullmatch(code) or not name or abolished:
            continue
        prefecture_match = re.fullmatch(r"(\d{2})\((.+)\)", prefecture)
        if prefecture_match is None:
            raise ValueError(f"都道府県番号の形式が不明です: {code}")
        yield {
            "code": code,
            "name": name,
            "kind": SCHOOL_TYPES[kind[:2]],
            "prefecture_code": prefecture_match[1],
            "prefecture": prefecture_match[2],
            "address": address,
        }


def refresh_roster(date, local_files=()):
    files = [path.read_bytes() for path in local_files] if local_files else [
        read_public(url, {"www.mext.go.jp"}, max_bytes=8_000_000)[0] for url in ROSTER_URLS
    ]
    schools = {}
    for raw in files:
        for record in parse_csv(raw):
            code = record["code"]
            if code in schools and schools[code] != record:
                raise ValueError(f"学校コードが異なる学校情報に使われています: {code}")
            schools[code] = record
    if not schools or (not local_files and len(schools) < 8_000):
        raise ValueError(f"学校コードCSVの取込件数が少なすぎます: {len(schools)}")
    return {
        "checked_on": date.isoformat(),
        "source_as_of": None if local_files else "2026-05-01",
        "source_urls": [] if local_files else list(ROSTER_URLS),
        "schools": sorted(schools.values(), key=lambda school: school["code"]),
    }


def load_sources(path, schools):
    by_code = {school["code"]: school for school in schools}
    entries = read_json(path, None)
    if not isinstance(entries, dict):
        raise ValueError("公式URL設定は学校コードをキーにしたJSONオブジェクトが必要です")
    for code, sources in entries.items():
        if code not in by_code:
            raise ValueError(f"学校コードが名簿に見つかりません: {code}")
        if not isinstance(sources, list) or not sources:
            raise ValueError(f"公式URLの設定がありません: {code}")
        for source in sources:
            url = urlsplit(source["url"])
            if (
                source["kind"] not in {"calendar", "form"}
                or url.scheme != "https"
                or not url.hostname
                or url.username or url.password or url.fragment or url.port not in (None, 443)
            ):
                raise ValueError(f"URLまたは取得方式の設定を確認してください: {code}")
    return entries
