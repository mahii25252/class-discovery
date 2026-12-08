"""Resolve a school request and find public event candidates without using submitted URLs."""

import argparse
import json
from pathlib import Path
import re
from urllib.error import URLError
from urllib.parse import urlsplit

from collector.__main__ import collect_school, japanese_now
from collector.discovery import DIRECTORIES, discover_school, index_directory
from collector.homepage_registry import is_public_host, prefecture_stem
from collector.registry import read_json
from collector.transport import SourceError


FIELDS = {"学校名", "都道府県", "学校コード"}


def request_fields(body):
    parts = re.split(r"(?m)^###\s+([^\n]+)\s*\n", body[:6000])
    return {key.strip(): value.strip().split("\n", 1)[0].strip()[:100]
            for key, value in zip(parts[1::2], parts[2::2]) if key.strip() in FIELDS}


def research(fields, schools, homes, registered, swept):
    school_name = fields.get("学校名", "")
    prefecture = fields.get("都道府県", "")
    code = fields.get("学校コード", "")
    matches = [
        school for school in schools if school["name"] == school_name
        and (not prefecture or prefecture == "未記入" or prefecture_stem(prefecture) == prefecture_stem(school["prefecture"]))
        and (not code or code == "未記入" or school["code"] == code)
    ]
    intro = "### 掲載リクエストの自動調査\n\n"
    if len(matches) != 1:
        return intro + "学校を一意に照合できませんでした。文科省の学校名と都道府県をお知らせください。"
    school = matches[0]
    code = school["code"]
    summary = [f'{school["name"]}（{school["prefecture"]}、学校コード `{code}`）', ""]
    sources = registered.get(code, [])
    home = homes.get(code) or swept.get(code, {}).get("homepage")
    if not sources:
        record = swept.get(code, {})
        if record.get("source"):
            sources = [record["source"]]
    if not sources and not home:
        for directory in DIRECTORIES:
            _, region, kinds, _ = directory
            if (region and region != school["prefecture_code"]) or school["kind"] not in kinds:
                continue
            try:
                home = index_directory(directory, [school]).get(code)
            except (URLError, TimeoutError, SourceError):
                continue
            if home:
                break
    if not sources and home:
        host = urlsplit(home["url"]).hostname
        if host and is_public_host(host):
            result = discover_school(home, japanese_now().date(), 4)
            if result["result"] == "verified":
                sources = [{"url": result["url"], "kind": "calendar", "weekday_year": True}]
    if not sources:
        summary.append("公開資料から開催案内のURLを確認できませんでした。管理者が内容を確認します。")
        if home:
            summary.append(f'\n[照合した学校サイト]({home["url"]})')
        return intro + "\n".join(summary)
    sources = [source for source in sources if urlsplit(source["url"]).hostname
               and is_public_host(urlsplit(source["url"]).hostname)]
    if not sources:
        return intro + "確認に使える公式案内がありませんでした。管理者が内容を確認します。"
    summary.extend(["公式の開催案内候補", "", *[f'- <{row["url"]}>' for row in sources[:4]], ""])
    now = japanese_now()
    state, _ = collect_school(school, sources[:4], {}, None, now.date(), now)
    events = state.get("events", [])
    if events:
        summary.append("確認できた開催日（最大10件）")
        summary.extend(f'- {row["date"]} {row.get("time") or ""} {row["title"]}' for row in events[:10])
    else:
        summary.append("開催日は公式案内から確定できませんでした。")
    summary.extend(["", "掲載や登録の変更は管理者が確認します。"])
    return intro + "\n".join(summary)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("event", type=Path)
    parser.add_argument("data", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    event = read_json(args.event, {})
    issue = event.get("issue", {})
    if event.get("action") != "opened" or type(issue.get("number")) is not int:
        raise ValueError("Expected a newly opened issue")
    schools = read_json(args.data / "registry.json", {})["schools"]
    homes = read_json(Path("school-homepages-manabi.json"), {}) | read_json(Path("school-homepages.json"), {})
    registered = read_json(Path("school-sources.json"), {})
    swept = read_json(args.data / "school-research.json", {})
    body = research(request_fields(issue.get("body") or ""), schools, homes, registered, swept)
    args.output.write_text(body + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
