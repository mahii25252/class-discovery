"""Build the homepage queue and import public, attributable school URL lists."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import ipaddress
import socket
from pathlib import Path
import re
from urllib.error import URLError
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from .discovery import NO_HTML_PATH, TITLE, clean_url, domain, name_key, parse_anchors, read_page, site_hosts
from .registry import read_json, write_json
from .transport import SourceError

MANABI = "https://high-school.manabi-map.app/data/"
MANABI_LICENSE = "https://creativecommons.org/licenses/by-sa/4.0/"
MEXT_VOCATIONAL = "https://www.mext.go.jp/a_menu/shougai/senshuu/1332600.htm"
VOCATIONAL_ASSOCIATIONS = "https://zensenkaku.gr.jp/association/index.html"
PREFECTURAL_HOST = re.compile(r"(?:^|\.)(?:lg\.jp|go\.jp|ed\.jp)$|(?:^|\.)pref\.[a-z-]+\.jp$")
SCHOOL_TYPES = {"high_school", "secondary_school", "technical_college"}
LINKS_PAGE = re.compile(r"会員|加盟|学校一覧|学校検索|リンク集|学校名簿|専修学校|専門学校一覧|高等学校一覧|県立学校")
SOCIAL = {
    "facebook.com", "instagram.com", "youtube.com", "youtu.be", "x.com", "twitter.com",
    "line.me", "lin.ee", "google.com", "maps.google.com", "shingakunet.com", "gakkou.net",
    "minkou.jp", "mynavi.jp", "valuecommerce.com", "navitime.co.jp",
    "tandai.jp", "best-shingaku.net", "js88.com",
}
EXCLUDED_LABEL = re.compile(r"地図|アクセス|募集要項|資料|PDF|パンフレット|SNS|お問い合わせ")


def now_japan():
    return datetime.now(ZoneInfo("Asia/Tokyo"))


def prefecture_stem(text):
    name = name_key(text)
    return name[:-1] if (name.endswith(("府", "県")) or name == "東京都") else name


def normalized_school(raw):
    text = name_key(raw)
    text = re.sub(r"^(?:国立|私立|専門学校)", "", text)
    return re.sub(r"^.{1,10}?(?:都立|道立|府立|県立|市立|町立|村立)", "", text)


def classify_url(url):
    host = urlsplit(url).hostname or ""
    if host.endswith(".ed.jp"):
        return "ed.jp"
    if host.endswith(".ac.jp"):
        return "ac.jp"
    if PREFECTURAL_HOST.search(host):
        return "government"
    return "other"


def published_url(base, href):
    """Retain the advertised scheme and permit only plain public, non-social addresses."""
    if not isinstance(href, str):
        return None
    normalized = clean_url(base, href)
    if not normalized or NO_HTML_PATH.search(urlsplit(normalized).path):
        return None
    host = domain(normalized)
    path = urlsplit(normalized).path.strip("/").split("/")
    google_school_site = host == "sites.google.com" and len(path) >= 2 and (
        path[0] in {"site", "view"} or path[0].endswith((".ed.jp", ".ac.jp", ".jp"))
    )
    if not google_school_site and any(host == blocked or host.endswith("." + blocked) for blocked in SOCIAL):
        return None
    if urlsplit(href).scheme == "http":
        normalized = urlunsplit(urlsplit(normalized)._replace(scheme="http"))
    return normalized


def name_index(schools):
    exact = defaultdict(set)
    aliases = defaultdict(set)
    for row in schools:
        exact[name_key(row["name"])].add(row["code"])
        aliases[normalized_school(row["name"])].add(row["code"])
    return exact, aliases


def lookup(label, exact, aliases):
    label = re.split(r"\s+(?:設置学科|※)|[（(]※", label, maxsplit=1)[0]
    match = exact.get(name_key(label)) or aliases.get(normalized_school(label)) or set()
    return next(iter(match)) if len(match) == 1 else None


def compatible_address(place, roster_address):
    city = name_key(place or "")
    # The publisher's municipality may omit the ward. City names are still a useful
    # second check, but unknown municipalities are left for the research queue.
    if len(city) < 2 or not roster_address:
        return False
    joined = name_key(roster_address)
    return city in joined[:35]


def match_manabi(schools, document):
    by_prefecture = defaultdict(list)
    by_code = {row["code"]: row for row in schools}
    for row in schools:
        if row["kind"] in SCHOOL_TYPES:
            by_prefecture[prefecture_stem(row["prefecture"])].append(row)
    indexes = {key: name_index(items) for key, items in by_prefecture.items()}
    results = defaultdict(dict)
    for row in document["schools"]:
        prefecture = prefecture_stem(row.get("prefecture") or "")
        if row.get("campus_type") != "main" or prefecture not in indexes:
            continue
        code = lookup(row["name"], *indexes[prefecture])
        if not code or not compatible_address(row.get("city"), by_code[code]["address"]):
            continue
        kind = by_code[code]["kind"]
        if (row["type"] == "kosen") != (kind == "technical_college"):
            continue
        raw_url = row.get("official_url")
        if not raw_url or not urlsplit(raw_url).scheme:
            continue
        url = published_url(MANABI, raw_url)
        if url:
            results[code][url] = {
                "url": url, "directory_url": MANABI, "domain_kind": classify_url(url),
                "origin": "manabi_map", "license": "CC BY-SA 4.0",
            }
    return {code: next(iter(values.values())) for code, values in results.items() if len(values) == 1}


def public_html(url):
    secure = clean_url(url, url)
    if not secure:
        return None
    try:
        html, final = read_page(secure, site_hosts(secure))
        return parse_anchors(html), final
    except (URLError, TimeoutError, SourceError, UnicodeError):
        return None


def association_roots(prefectures):
    """Only trust regional association links cited by the national federation itself."""
    page = public_html(VOCATIONAL_ASSOCIATIONS)
    if not page:
        return {}
    index, final = page
    roots = {}
    for href, label in index.links:
        url = published_url(final, href)
        if not url or domain(url) == domain(final) or not re.search("専修|専門学校", label):
            continue
        for number, name in prefectures.items():
            if prefecture_stem(name) in name_key(label):
                roots.setdefault(number, []).append(url)
    return roots


def approved_directories(schools, notes):
    prefectures = {row["prefecture_code"]: row["prefecture"] for row in schools}
    approved = association_roots(prefectures)
    results = defaultdict(list, {key: list(values) for key, values in approved.items()})
    authority = public_html(MEXT_VOCATIONAL)
    if authority:
        page, origin = authority
        for href, text in page.links:
            match = re.match(r"^\s*(\d{1,2})\.", text)
            url = published_url(origin, href)
            if match and url and PREFECTURAL_HOST.search(urlsplit(url).hostname):
                results[match[1].zfill(2)].append(url)
    for note in notes:
        region = note["code"]
        allowed = {domain(url) for url in approved.get(region, [])}
        candidates = []
        for hit in note.get("hits", []):
            url = published_url(MEXT_VOCATIONAL, hit["url"])
            if not url or not LINKS_PAGE.search(hit["title"]):
                continue
            host = urlsplit(url).hostname
            if domain(url) == domain(MEXT_VOCATIONAL):
                continue
            if PREFECTURAL_HOST.search(host) or domain(url) in allowed or domain(url) == "shigaku-tokyo.or.jp":
                candidates.append(url)
        results[region].extend(list(dict.fromkeys(candidates))[:6])
    return {key: list(dict.fromkeys(values)) for key, values in results.items()}


def links_from_page(page, source, exact, aliases):
    """Return school-to-outgoing links and exact-name links to directory profiles."""
    accepted = defaultdict(set)
    profiles = defaultdict(set)

    def route(code, href, label):
        target = published_url(source, href)
        if not target or target == source or EXCLUDED_LABEL.search(label):
            return
        outgoing = domain(source) != domain(target)
        if not outgoing and classify_url(target) == "government":
            return
        (accepted if outgoing else profiles)[code].add(target)

    for href, label in page.links:
        code = lookup(label, exact, aliases)
        if not code and " 設置学科" in label:
            code = lookup(label.split(" 設置学科", 1)[0].rsplit(" ", 1)[0], exact, aliases)
        if code:
            route(code, href, label)
    for cells, links in page.rows:
        codes = {code for title in cells if (code := lookup(title, exact, aliases))}
        if len(codes) == 1:
            code = next(iter(codes))
            for href, label in links:
                if TITLE.search(label) or re.search(r"^(?:HP|Web|https?://|www\.)", label, re.I):
                    route(code, href, label)
    return accepted, profiles


def match_directory(root, schools):
    exact, aliases = name_index(schools)
    page_result = public_html(root)
    if not page_result:
        return {}
    pending = [page_result]
    first, first_url = page_result
    explored = {first_url}
    for href, title in first.links:
        child = published_url(first_url, href)
        if (
            child and child not in explored and domain(child) == domain(first_url)
            and LINKS_PAGE.search(title) and not EXCLUDED_LABEL.search(title)
        ):
            explored.add(child)
            if data := public_html(child):
                pending.append(data)
        if len(explored) >= 5:
            break
    matches = {}
    for page, url in pending:
        links, profiles = links_from_page(page, url, exact, aliases)
        for code, options in links.items():
            if len(options) == 1:
                matches.setdefault(code, {"url": next(iter(options)), "directory_url": url})
        for code, options in profiles.items():
            if code in matches or len(options) != 1:
                continue
            profile = next(iter(options))
            data = public_html(profile)
            if not data:
                continue
            detail, final = data
            outside = {
                target for href, title in detail.links if TITLE.search(title)
                and (target := published_url(final, href)) and domain(target) != domain(final)
            }
            if len(outside) == 1:
                matches[code] = {"url": next(iter(outside)), "directory_url": profile}
    return matches


def is_public_host(host):
    try:
        records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(records) and all(ipaddress.ip_address(item[4][0]).is_global for item in records)


def same_school(school, headings, html):
    name = normalized_school(school["name"])
    if len(name) < 5 or not name:
        return False
    title = name_key(" ".join(headings[:6]))
    if re.search(r"閉校|閉園|ドメインの登録|ページが見つかりません", title):
        return False
    if name in title:
        return True
    # A generic landing page must explicitly identify the school as well as its locality.
    municipality = re.search(r"^.{0,5}?(?:都|道|府|県)(.{2,11}?(?:市|区|町|村))", school["address"])
    body = name_key(re.sub(r"<[^>]{0,500}>", "", html))
    return bool(municipality and name in body and name_key(municipality[1]) in body)


def homepage_identity(label):
    label = re.sub(r"^(?:都立|道立|府立|県立|市立|町立|村立)", "", label.strip())
    return normalized_school(label).replace("付属", "附属").replace("高校", "高等学校")


def matches_school_homepage(school, html):
    """Check the primary page identity and disambiguate shared school names by address."""
    page = parse_anchors(html)
    if re.search(
        r"閉校|閉園|ドメイン.{0,12}(?:登録|販売|取得)|ページが見つかりません|"
        r"domain.{0,15}(?:for sale|parking|expired)|buy this domain",
        " ".join((page.title, page.first_heading)), re.I,
    ):
        return False

    expected = homepage_identity(school["name"])
    if len(expected) < 5:
        return False
    labels = re.split(r"[｜|:：–—]|\s[-－]\s", page.title)
    labels = [re.sub(r"^(?:【公式】|\[公式\])|(?:公式(?:ウェブ)?サイト|ホームページ)$", "", label.strip())
              for label in labels]
    heading = next((label for label in labels if label and not re.fullmatch(
        r"トップ(?:ページ)?|ホーム(?:ページ)?|公式サイト|HOME|TOP", label, re.I
    )), page.first_heading)
    if homepage_identity(heading) != expected:
        return False
    if school.get("require_location"):
        address = name_key(school.get("address", ""))
        visible = re.sub(r"<(script|style|template)\b[^>]*>.*?</\1\s*>|<!--.*?-->", "", html, flags=re.I | re.S)
        return bool(address and address in name_key(re.sub(r"<[^>]*>", "", visible)))
    return True


def registered_homepages(manabi, curated):
    return {**read_json(manabi, {}), **read_json(curated, {})}


def effective_homepages(registered, research):
    homepages = dict(registered)
    for code, row in research.items():
        if not (home := row.get("homepage")):
            continue
        if moved_from := home.get("moved_from"):
            if registered.get(code, {}).get("url") == moved_from:
                homepages[code] = home
        else:
            homepages.setdefault(code, home)
    return homepages


def verify_leads(school, leads):
    matched = {}
    for candidate, directory in leads.items():
        candidate = published_url(MEXT_VOCATIONAL, candidate)
        if not candidate:
            continue
        host = urlsplit(candidate).hostname
        if not host or not is_public_host(host):
            continue
        try:
            secure = clean_url(candidate, candidate)
            html, final = read_page(secure, site_hosts(secure))
        except (URLError, TimeoutError, SourceError, UnicodeError):
            continue
        target = published_url(secure, final)
        if target and same_school(school, parse_anchors(html).headlines, html):
            matched[domain(target) + urlsplit(target).path.rstrip("/")] = created_record(
                {"url": target, "directory_url": directory, "origin": "website_verified"}
            )
    return next(iter(matched.values())) if len(matched) == 1 else None


def created_record(record):
    return {**record, "domain_kind": classify_url(record["url"])}


def write_queue(path, schools, results):
    waiting = [row for row in schools if row["code"] not in results]
    write_json(path, {
        "generated_at": now_japan().isoformat(timespec="seconds"),
        "school_count": len(schools), "matched": len(results), "pending_count": len(waiting),
        "matched_by_domain": dict(Counter(classify_url(row["url"]) for row in results.values())),
        "pending_by_kind": dict(Counter(row["kind"] for row in waiting)),
        "pending": waiting,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--roster", required=True, type=Path)
    parser.add_argument("--homepages", required=True, type=Path)
    parser.add_argument("--manabi-input", type=Path)
    parser.add_argument("--manabi-homepages", required=True, type=Path)
    parser.add_argument("--directory-hits", type=Path)
    parser.add_argument("--queue", required=True, type=Path)
    parser.add_argument("--secondary-leads", type=Path)
    args = parser.parse_args()
    schools = read_json(args.roster, {})["schools"]
    active = {row["code"] for row in schools}
    curated = {code: row for code, row in read_json(args.homepages, {}).items() if code in active}
    open_data = {code: row for code, row in read_json(args.manabi_homepages, {}).items() if code in active}
    if args.manabi_input:
        open_data = match_manabi(schools, read_json(args.manabi_input, {}))
        write_json(args.manabi_homepages, open_data)
    if args.directory_hits:
        results = {**open_data, **curated}
        regions = defaultdict(list)
        for row in schools:
            if row["code"] not in results:
                regions[row["prefecture_code"]].append(row)
        directed = approved_directories(schools, read_json(args.directory_hits, []))
        work = [(key, url) for key, urls in directed.items() if regions[key] for url in urls]
        with ThreadPoolExecutor(max_workers=8) as pool:
            jobs = [(key, url, pool.submit(match_directory, url, regions[key])) for key, url in work]
            for key, url, job in jobs:
                records = job.result()
                for code, item in records.items():
                    curated.setdefault(code, created_record(item))
                if records:
                    print(json.dumps({"prefecture": key, "matches": len(records), "directory": url}), flush=True)
        write_json(args.homepages, curated)
    if args.secondary_leads:
        leads = read_json(args.secondary_leads, {})
        work = [row for row in schools if row["code"] in leads and row["code"] not in open_data and row["code"] not in curated]
        discovered = 0
        with ThreadPoolExecutor(max_workers=12) as pool:
            checks = pool.map(lambda row: verify_leads(row, leads[row["code"]]), work)
            for row, record in zip(work, checks):
                if record:
                    curated[row["code"]] = record
                    discovered += 1
                    if discovered % 75 == 0:
                        write_json(args.homepages, curated)
                        print(json.dumps({"verified_site_updates": discovered}), flush=True)
        write_json(args.homepages, curated)
        print(json.dumps({"site_candidates": len(work), "site_verified": discovered}), flush=True)
    combined = {**open_data, **curated}
    write_queue(args.queue, schools, combined)
    print(json.dumps({
        "school_count": len(schools), "matched": len(combined), "curated": len(curated),
        "licensed_import": len(open_data), "pending": len(schools) - len(combined),
    }, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
