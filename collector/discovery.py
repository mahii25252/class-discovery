"""Find event pages by following school websites cited by public directories."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from html.parser import HTMLParser
import ipaddress
import json
from pathlib import Path
import posixpath
import re
import unicodedata
from urllib.error import URLError
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from .registry import read_json, write_json
from .sources import PublicHTML, collect_page
from .transport import SourceError, read_public

DIRECTORIES = (
    ("https://www.okayama-c.ed.jp/", "33", ("high_school", "secondary_school"), "links"),
    ("https://www.consortium-okayama.jp/link/index.html", "33", ("university", "junior_college", "technical_college"), "links"),
    ("https://www.senkaku.okayama.okayama.jp/search/", "33", ("vocational_school",), "profiles"),
    ("https://www.janu.jp/link/", None, ("university",), "links"),
    ("https://www.mext.go.jp/b_menu/link/daigaku2.htm", None, ("university",), "links"),
    ("https://www.kosen-k.go.jp/nationwide/all_kosen_linkmap", None, ("technical_college",), "links"),
    ("https://www.shidaikyo.or.jp/apuji/member/index.html", None, ("university",), "links"),
    ("https://www.shidairen.or.jp/university/", None, ("university",), "links"),
    ("https://www.kotankyo.jp/link/", None, ("junior_college",), "links"),
)
EVENT_LINK = re.compile(
    r"オープン[ ・‐-]?(?:キャンパス|スクール|ハイスクール)|オーキャン|open[ _-]?(?:campus|school|highschool)|"
    r"体験入学|体験授業|学校(?:説明|見学)会|入試説明会|オープンスクール", re.I,
)
EVENT_PATH = re.compile(r"open[-_]?campus|open[-_]?school|opencam|taiken|(?:^|/)(?:oc|os)(?:/|\.html?$)", re.I)
ENTRY_LINK = re.compile(r"受験生|中学生|入学案内|入試情報|入学希望|進学希望|admissions?|entrance|nyushi|junior.high|exam", re.I)
ARCHIVE = re.compile(r"/(?:20\d{2}/\d{1,2}(?:/\d{1,2})?|archives/\d+|news[/_-]\d+)(?:/|$)")
AUDIENCE_MISMATCH = re.compile(r"教員対象|教職員対象|中学校(?:の)?学校説明会|小学生(?:の方|対象)|社会人(?:の方|対象)|/(?:workers|_chuugaku)(?:/|$)")
IRRELEVANT_LINK = re.compile(r"受付終了|参加申[し]?込|資料請求|開催報告|レポート|感想|申込フォーム|cancel|(^|/)(?:apply|contact)(?:/|\.|$)", re.I)
PUBLIC_QUERY_KEYS = {"page_id", "p", "id"}
NO_HTML_PATH = re.compile(r"\.(?:pdf|jpg|jpeg|png|gif|zip|xlsx?|docx?|ics)(?:$|/)", re.I)
HAN_PREFECTURE = re.compile(r"^(?:岡山県立|岡山市立|倉敷市立|津山市立|玉野市立|井原市立|高梁市立|笠岡市立|備前市立)")
BRACKET = re.compile(r"\s+")
TITLE = re.compile(r"学校(?:の)?(?:公式)?(?:ウェブ|WEB|Web)?サイト|学校ホームページ|公式ホームページ|公式サイト|ホームページ")


class Anchors(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.anchor = None
        self.headline = None
        self.headlines = []
        self.title = ""
        self.first_heading = ""
        self.rows = []
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "tr":
            self.row = ([], [])
        elif tag in {"th", "td"} and self.row:
            self.cell = []
        if tag == "a" and attrs.get("href"):
            self.anchor = (attrs["href"], [attrs.get("aria-label") or attrs.get("title") or ""])
        elif tag == "img" and self.anchor and attrs.get("alt"):
            self.anchor[1].append(attrs["alt"])
        if tag in {"title", "h1", "h2"}:
            self.headline = []

    def handle_data(self, value):
        if self.anchor is not None:
            self.anchor[1].append(value)
        if self.headline is not None:
            self.headline.append(value)
        if self.cell is not None:
            self.cell.append(value)

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor:
            href, parts = self.anchor
            link = (href, " ".join(" ".join(parts).split()))
            self.links.append(link)
            if self.row:
                self.row[1].append(link)
            self.anchor = None
        if tag in {"th", "td"} and self.row and self.cell is not None:
            self.row[0].append(" ".join(" ".join(self.cell).split()))
            self.cell = None
        if tag == "tr" and self.row:
            self.rows.append(self.row)
            self.row = None
            self.cell = None
        if tag in {"title", "h1", "h2"} and self.headline is not None:
            label = " ".join(" ".join(self.headline).split())
            self.headlines.append(label)
            if tag == "title" and not self.title:
                self.title = label
            if tag == "h1" and not self.first_heading:
                self.first_heading = label
            self.headline = None


def name_key(raw):
    return BRACKET.sub("", unicodedata.normalize("NFKC", raw)).strip("・")


def aliases(school):
    name = name_key(school["name"])
    kind = school["kind"]
    result = {name}
    if kind in {"high_school", "secondary_school"}:
        result.add(HAN_PREFECTURE.sub("", name))
    if kind == "vocational_school":
        result.add(re.sub(r"^専門学校", "", name))
    if kind == "technical_college":
        result.add(re.sub(r"(?:工業|商船)?高等専門学校$", "高専", name))
        result.add(re.sub(r"(?:工業|商船)?高等専門学校$", "工業高等専門学校", name))
    return result


def clean_url(base, href):
    try:
        candidate = urlsplit(urljoin(base, href.strip()))
        hostname = candidate.hostname
        if candidate.scheme not in {"http", "https"} or not hostname or "." not in hostname:
            return None
        if candidate.username or candidate.password or candidate.port not in (None, 80, 443):
            return None
        if hostname.endswith((".localhost", ".local", ".internal")):
            return None
        try:
            ipaddress.ip_address(hostname)
            return None
        except ValueError:
            pass
        pairs = parse_qsl(candidate.query)
        if any(key not in PUBLIC_QUERY_KEYS or not value.isdigit() for key, value in pairs):
            return None
        path = quote(candidate.path or "/", safe="/%:@!$&'()*+,;=-._~")
        return urlunsplit(("https", hostname, path, urlencode(pairs), ""))
    except (TypeError, ValueError):
        return None


def domain(url):
    return urlsplit(url).hostname.removeprefix("www.")


def site_hosts(url):
    host = urlsplit(url).hostname
    root = host.removeprefix("www.")
    return {host, root, f"www.{root}"}


def site_path(url):
    return tuple(posixpath.normpath(unquote(urlsplit(url).path) or "/").strip("/").split("/"))


def school_branch(url):
    path = site_path(url)
    if domain(url) == "o-hara.ac.jp" and path[:2] == ("osaka", "gakkou") and len(path) > 2:
        return path[:3]
    for index, segment in enumerate(path[:3]):
        if segment in {"site", "school", "schools", "hp"} and len(path) > index + 1:
            return path[:index + 2]
    return ()


def unscoped_group_site(url):
    return domain(url) == "o-hara.ac.jp" and site_path(url)[0] in {"", "senmon", "osaka"} and not school_branch(url)


def anchored_school_site(homepage, candidate):
    home, dest = domain(homepage), domain(candidate)
    if dest != home and not dest.endswith("." + home):
        return False
    if unscoped_group_site(homepage):
        return False
    home_path = site_path(homepage)
    candidate_path = site_path(candidate)
    prefix = home_path[0]
    if home == "sites.google.com":
        return len(home_path) >= 2 and dest == home and candidate_path[:2] == home_path[:2]
    school = school_branch(homepage)
    if school:
        return candidate_path[:len(school)] == school
    if not prefix or "." in prefix or prefix in {"index", "top", "home", "ja", "pc"}:
        return True
    return candidate_path[0] == prefix


def read_page(url, hosts, *, redirect_hosts=None):
    raw, charset, final = read_public(url, hosts, redirect_hosts=redirect_hosts)
    for encoding in (charset, "utf-8-sig", "cp932", "euc-jp"):
        if encoding:
            try:
                return raw.decode(encoding), final
            except (LookupError, UnicodeError):
                continue
    raise SourceError("unknown_encoding")


def parse_anchors(html):
    document = Anchors()
    document.feed(html)
    document.close()
    return document


def match_school(label, indexed):
    normalized = name_key(label)
    normalized = normalized.split("(※", 1)[0]
    normalized = re.sub(r"^.{1,18}?大学機構(?=.+大学$)", "", normalized)
    normalized = re.sub(r"^国立高等専門学校機構", "", normalized)
    matches = indexed.get(normalized, set())
    return next(iter(matches)) if len(matches) == 1 else None


def index_directory(directory, schools):
    url, prefecture, kinds, mode = directory
    indexed = defaultdict(set)
    for school in schools:
        if school["kind"] in kinds and (prefecture is None or school["prefecture_code"] == prefecture):
            for name in aliases(school):
                indexed[name].add(school["code"])
    html, final = read_page(url, site_hosts(url))
    entries = {}
    wait_for_profiles = []
    page = parse_anchors(html)
    for href, label in page.links:
        candidate = clean_url(final, href)
        if not candidate or NO_HTML_PATH.search(urlsplit(candidate).path):
            continue
        code = match_school(label, indexed)
        if code is None and mode == "profiles" and " 設置学科" in label:
            name_and_location = label.split(" 設置学科", 1)[0]
            code = match_school(name_and_location.rsplit(" ", 1)[0], indexed)
        if code is None:
            continue
        if mode == "profiles" and domain(candidate) == domain(final) and "/products/" in candidate:
            wait_for_profiles.append((code, candidate))
        elif mode == "links" and domain(candidate) != domain(final):
            entries.setdefault(code, {"url": candidate, "directory_url": url})

    if prefecture == "33" and kinds[0] == "high_school":
        for cells, links in page.rows:
            codes = {code for cell in cells if (code := match_school(cell, indexed)) is not None}
            if len(codes) != 1:
                continue
            for href, _ in links:
                candidate = clean_url(final, href)
                if candidate and domain(candidate).endswith(".okayama-c.ed.jp"):
                    entries.setdefault(codes.pop(), {"url": candidate, "directory_url": url})
                    break

    def public_profile(item):
        code, page_url = item
        try:
            html, final = read_page(page_url, site_hosts(page_url))
        except (URLError, TimeoutError, SourceError):
            return None
        for href, label in parse_anchors(html).links:
            external = clean_url(final, href)
            if external and domain(external) != domain(final) and TITLE.search(label):
                return code, {"url": external, "directory_url": page_url}
        return None

    if wait_for_profiles:
        with ThreadPoolExecutor(max_workers=3) as pool:
            for result in pool.map(public_profile, list(dict.fromkeys(wait_for_profiles))):
                if result:
                    code, entry = result
                    entries.setdefault(code, entry)
    return entries


def is_archive(url):
    parsed = urlsplit(url)
    return bool(
        ARCHIVE.search(parsed.path) or re.search(r"/20\d{2}(?:0[1-9]|1[0-2])[^/]*\.html?$", parsed.path)
        or any(key == "p" for key, _ in parse_qsl(parsed.query))
    )


def link_priority(url, label):
    path = urlsplit(url).path
    if IRRELEVANT_LINK.search(label + " " + path) or AUDIENCE_MISMATCH.search(label + " " + path):
        return 0
    slug, label_match = bool(EVENT_PATH.search(path)), bool(EVENT_LINK.search(label))
    score = 8 * slug + 8 * label_match + 3 * bool(ENTRY_LINK.search(label + " " + path))
    if is_archive(url) or re.search(r"/(?:news|topics|blog|post)/", path):
        score -= 8
    return max(score, 0)


def recurring_event_candidates(url, html, page, today):
    heading = " ".join(page.headlines[:3])
    if is_archive(url) or AUDIENCE_MISMATCH.search(urlsplit(url).path + " " + heading):
        return []
    hint = " ".join(page.headlines[:12])
    if not (EVENT_LINK.search(hint) or EVENT_PATH.search(urlsplit(url).path)):
        return []
    parser = PublicHTML()
    parser.feed(html)
    parser.close()
    parser.flush()
    try:
        return collect_page(parser, {"kind": "calendar", "weekday_year": True}, url, today)
    except SourceError:
        return []


def discover_school(home, today, max_pages, *, seeds=(), fetch_page=None, sitemap=None, include_dates=False):
    homepage = clean_url(home["url"], home["url"])
    if homepage is None:
        return {"result": "fetch_failed", "url": None, "pages_checked": 0}
    read = fetch_page or read_page
    frontier = {homepage: 100}
    for seed in seeds:
        link = clean_url(homepage, seed)
        if link and link != homepage and anchored_school_site(homepage, link):
            frontier[link] = max(9, link_priority(link, ""))
    visited = set()
    alternative = None
    dated_alternative = None
    errors = 0
    for _ in range(max_pages):
        if not frontier and sitemap:
            for url in sitemap(homepage):
                if anchored_school_site(homepage, url) and url not in visited:
                    frontier[url] = link_priority(url, "")
            sitemap = None
        if not frontier:
            break
        url = max(frontier, key=frontier.get)
        priority = frontier.pop(url)
        visited.add(url)
        try:
            html, final = read(url, site_hosts(url) | site_hosts(homepage))
        except (URLError, TimeoutError, SourceError):
            errors += 1
            continue
        final = clean_url(url, final)
        if not final or not anchored_school_site(homepage, final):
            errors += 1
            continue
        if final != homepage and urlsplit(url).path.strip("/") and not urlsplit(final).path.strip("/"):
            continue
        page = parse_anchors(html)
        if url != homepage or EVENT_PATH.search(urlsplit(homepage).path):
            candidates = recurring_event_candidates(final, html, page, today)
            if candidates:
                result = {"result": "verified", "url": final, "pages_checked": len(visited)}
                if not include_dates:
                    return result
                future = {row["date"] for row in candidates if row["date"] >= today.isoformat()
                          and row["status"] != "cancelled"}
                result["upcoming_candidates"] = len(future)
                if future:
                    return result
                dated_alternative = dated_alternative or result
        if url != homepage and (priority >= 8 or EVENT_LINK.search(" ".join(page.headlines[:3]))):
            alternative = alternative or final
        for href, label in page.links:
            link = clean_url(final, href)
            if not link or link in visited or NO_HTML_PATH.search(urlsplit(link).path):
                continue
            if not anchored_school_site(homepage, link):
                continue
            score = link_priority(link, label)
            if score:
                frontier[link] = max(score, frontier.get(link, 0))
    if dated_alternative:
        return {**dated_alternative, "pages_checked": len(visited)}
    result = "review" if alternative else "fetch_failed" if errors == len(visited) else "not_found"
    if include_dates and result == "not_found" and errors:
        result = "partially_checked"
    return {"result": result, "url": alternative, "pages_checked": len(visited)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--roster", required=True, type=Path, help="registry.json from the collector")
    parser.add_argument("--homepages", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--prefecture", action="append", default=[], help="Crawl this two-digit prefecture, repeatable")
    parser.add_argument("--reuse-homepages", action="store_true", help="Skip directory requests and use the saved homepage list")
    parser.add_argument("--max-pages", type=int, default=4, choices=range(1, 9))
    parser.add_argument("--exclude-registered", type=Path)
    args = parser.parse_args()

    roster = read_json(args.roster, None)
    if not roster or not roster.get("schools"):
        parser.error("学校名簿を生成して --roster に registry.json を指定してください")
    schools = roster["schools"]
    today = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    active_codes = {school["code"] for school in schools}
    homepages = {}
    directories = []
    old = read_json(args.homepages, {})
    if args.reuse_homepages and not old:
        parser.error("--reuse-homepages には取込済みの学校URL一覧が必要です")
    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs = [] if args.reuse_homepages else [
            (directory, pool.submit(index_directory, directory, schools)) for directory in DIRECTORIES
        ]
        for directory, job in jobs:
            try:
                records = job.result()
                directories.append({"url": directory[0], "matched": len(records)})
                for code, record in records.items():
                    homepages.setdefault(code, record)
            except (URLError, TimeoutError, SourceError) as error:
                directories.append({"url": directory[0], "error": type(error).__name__})
    homepages = {code: value for code, value in {**old, **homepages}.items() if code in active_codes}
    if not homepages:
        raise SystemExit("学校サイトを1件も照合できません")
    write_json(args.homepages, homepages)
    print(json.dumps({"matched_homepages": len(homepages), "directories": directories}, ensure_ascii=False), flush=True)
    if not args.report:
        return
    excluded = read_json(args.exclude_registered, {}) if args.exclude_registered else {}
    targets = [
        school for school in schools if school["code"] in homepages and school["code"] not in excluded
        and (not args.prefecture or school["prefecture_code"] in args.prefecture)
    ]

    def collect(school):
        code = school["code"]
        result = discover_school(homepages[code], today, args.max_pages)
        return {"school_code": code, "school": school["name"], **homepages[code], "discovery": result}

    with ThreadPoolExecutor(max_workers=7) as pool:
        report = list(pool.map(collect, targets))
    write_json(args.report, {"checked_on": today.isoformat(), "schools": report})
    print(json.dumps({"result_counts": Counter(item["discovery"]["result"] for item in report)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
