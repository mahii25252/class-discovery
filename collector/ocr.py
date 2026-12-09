"""Read a bounded set of public event flyers with Tesseract."""

from collections import defaultdict
import csv
import io
import os
import re
import shutil
import subprocess
from urllib.error import URLError
from urllib.parse import urlsplit

from .discovery import clean_url, school_branch
from .event_details import metadata
from .sources import clean
from .transport import SourceError, read_public

MAX_IMAGE_BYTES = 2_000_000
MAX_IMAGE_PIXELS = 6_000_000
MAX_FLYERS = 3
RASTER = re.compile(r"\.(?:png|jpe?g)$", re.I)
IMAGE_DECORATION = re.compile(r"logo|banner|icon|sprite|ogp|header|footer|サムネイル|ロゴ|アイコン", re.I)
PROGRAM = re.compile(r"体験|模擬|フェスタ|ワークショップ|実習")
GENERIC_PROGRAM = re.compile(r"(?:学科|職業|授業|学校|進路)を体験|体験できる(?:イベント|オープンキャンパス)")
DEPARTMENT = re.compile(r"[ぁ-んァ-ヿ一-龯A-Za-z0-9・+]{3,30}(?:学科|コース)$")
FLYER_DATE = re.compile(r"(?<![\d/])(?:(20\d{2})[年/.-])?(\d{1,2})(?:月|/|\.)(\d{1,2})(?:日)?(?![\d/:])")
FLYER_YEAR = re.compile(r"(?:フェスタ|オープンキャンパス)(20\d{2})(?!\d)")
DEADLINE_LINE = re.compile(r"締[め]?切|申込期限|申込み期限|お申し込み.*まで")


def image_size(raw):
    if raw.startswith(b"\x89PNG\r\n\x1a\n") and raw[12:16] == b"IHDR":
        return int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")
    if not raw.startswith(b"\xff\xd8"):
        return 0, 0
    position = 2
    while position + 9 < len(raw) and raw[position] == 255:
        marker = raw[position + 1]
        if marker == 255:
            position += 1
            continue
        if marker in {192, 193, 194, 195}:
            return int.from_bytes(raw[position + 7:position + 9], "big"), int.from_bytes(raw[position + 5:position + 7], "big")
        size = int.from_bytes(raw[position + 2:position + 4], "big")
        if marker in {217, 218} or size < 2:
            break
        position += 2 + size
    return 0, 0


def tesseract_lines(raw):
    engine = shutil.which("tesseract")
    if not engine:
        return []
    width, height = image_size(raw)
    if min(width, height) < 360 or width * height > MAX_IMAGE_PIXELS:
        return []
    env = {key: value for key, value in os.environ.items() if key in {"PATH", "TESSDATA_PREFIX", "LANG", "LC_ALL"}}
    result = subprocess.run(
        [engine, "stdin", "stdout", "-l", "jpn+eng", "--psm", "11", "tsv"],
        input=raw, capture_output=True, timeout=10, env={**env, "OMP_THREAD_LIMIT": "1"}, check=False,
    )
    if result.returncode:
        return []
    words = defaultdict(list)
    for row in csv.DictReader(io.StringIO(result.stdout.decode("utf-8", errors="replace")), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row.get("level") != "5" or not row.get("text"):
            continue
        confidence = float(row["conf"])
        if confidence >= 0:
            key = tuple(row[part] for part in ("block_num", "par_num", "line_num"))
            words[key].append((row["text"], confidence))
    return [line for tokens in words.values() if sum(conf for _, conf in tokens) >= 45 * len(tokens)
            and (line := clean(" ".join(word for word, _ in tokens)))][:160]


def same_image_site(page_url, image_url):
    if urlsplit(page_url).hostname != urlsplit(image_url).hostname:
        return False
    owner = school_branch(page_url)
    other = school_branch(image_url)
    return not other or other == owner


def flyer_urls(page, url, event_heading):
    candidates = {}
    for href, alt, headings in page.images:
        if event_heading not in headings or IMAGE_DECORATION.search(href + " " + alt):
            continue
        source = clean_url(url, href)
        if source and same_image_site(url, source) and RASTER.search(urlsplit(source).path):
            candidates[source] = max(candidates.get(source, 0), 1 + bool(PROGRAM.search(alt)))
    return sorted(candidates, key=candidates.get, reverse=True)


def recognized_programs(lines, page, date, url, image_url):
    compact = [re.sub(r"\s+", "", line) for line in lines]
    year, month, day = map(int, date.split("-"))
    event_years = {int(value) for line in compact for value in FLYER_YEAR.findall(line)}
    if event_years and event_years != {year}:
        return []
    dates = [match.groups() for line in compact if not DEADLINE_LINE.search(line) for match in FLYER_DATE.finditer(line)]
    if dates and not any((not y or int(y) == year) and (int(m), int(d)) == (month, day) for y, m, d in dates):
        return []
    if not any(PROGRAM.search(line) for line in compact):
        return []
    activities = metadata([(line, False) for line in compact if not GENERIC_PROGRAM.search(line)], url)["activities"]
    result = [{**item, "image_url": image_url} for item in activities]
    known = {}
    for value in [*page.blocks, *(label for _, label in page.links)]:
        name = re.sub(r"\s*[（(][^）)]*[）)]\s*$", "", value).strip()
        key = re.sub(r"\s+", "", name).casefold()
        if DEPARTMENT.fullmatch(key):
            known.setdefault(key, name)
    flyer_text = " ".join(compact).casefold()
    for key, name in known.items():
        if key in flyer_text:
            result.append({"text": name, "url": url, "image_url": image_url, "type": "department"})
    return result


class FlyerOCR:
    def __init__(self):
        self.lines_by_url = {}
        self.available = bool(shutil.which("tesseract"))

    def programs(self, page, url, day, event_heading):
        if not self.available:
            return []
        found = {}
        for image in flyer_urls(page, url, event_heading)[:2]:
            if image not in self.lines_by_url:
                if len(self.lines_by_url) >= MAX_FLYERS:
                    continue
                lines = []
                try:
                    raw, _, final = read_public(image, {urlsplit(image).hostname}, max_bytes=MAX_IMAGE_BYTES)
                    if same_image_site(url, final) and RASTER.search(urlsplit(final).path):
                        lines = tesseract_lines(raw)
                except (OSError, URLError, SourceError, subprocess.TimeoutExpired, ValueError):
                    pass
                self.lines_by_url[image] = lines
            for item in recognized_programs(self.lines_by_url[image], page, day, url, image):
                found.setdefault(item["text"], item)
        return list(found.values())[:6]
