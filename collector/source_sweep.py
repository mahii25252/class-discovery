"""Revisit public school sites and record the results of a nationwide source search."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
import hashlib
import json
import re
import time
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from .__main__ import japanese_now, timestamp
from .discovery import (
    DIRECTORIES, EVENT_PATH, clean_url, discover_school, domain, index_directory, is_archive, parse_anchors,
    read_page, site_hosts,
)
from .homepage_registry import (
    approved_directories, created_record, effective_homepages, homepage_identity, is_public_host, match_directory,
    matches_school_homepage, published_url, registered_homepages, same_school, verify_leads,
)
from .registry import load_sources, read_json, write_json
from .transport import SourceError, check_destination

SHARDS = 8
WORKERS = 8
MANABI_HOMEPAGES = Path("school-homepages-manabi.json")
CURATED_HOMEPAGES = Path("school-homepages.json")


def short_college_profiles(schools, profiles):
    entries = {}
    cutoff = time.monotonic() + 600
    for school in schools:
        if (code := school["code"]) not in profiles:
            continue
        if time.monotonic() >= cutoff:
            break
        profile = profiles[code]
        try:
            html, final = read_page(profile, site_hosts(profile))
        except (URLError, TimeoutError, SourceError):
            continue
        page = parse_anchors(html)
        if not same_school(school, page.headlines, html):
            continue
        links = {
            url for cells, anchors in page.rows if re.search(r"学校(?:公式)?(?:ホームページ|URL)|公式サイト", " ".join(cells))
            for href, _ in anchors if (url := published_url(final, href)) and domain(url) != domain(final)
        }
        if len(links) == 1:
            entries[code] = {"url": links.pop(), "directory_url": final}
    print(json.dumps({"short_college_profile_links": len(entries)}), flush=True)
    return entries


def directory_candidates(schools, missing, profiles):
    regions = defaultdict(list)
    for school in schools:
        if school["kind"] == "vocational_school":
            regions[school["prefecture_code"]].append(school)
    leads = defaultdict(dict)
    regional_directories = approved_directories(schools, [])
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        jobs = [pool.submit(index_directory, directory, schools) for directory in DIRECTORIES]
        if profiles:
            jobs.append(pool.submit(short_college_profiles, schools, profiles))
        jobs.extend(
            pool.submit(match_directory, url, regional_schools)
            for region, regional_schools in regions.items()
            if any(school["code"] in missing for school in regional_schools)
            for url in regional_directories.get(region, [])
        )
        for job in jobs:
            try:
                directory = job.result()
            except (URLError, TimeoutError, SourceError) as error:
                print(f"Directory unavailable: {type(error).__name__}", flush=True)
                continue
            for code in directory.keys() & missing:
                record = directory[code]
                leads[code][record["url"]] = record["directory_url"]
        candidates = [(school["code"], pool.submit(verify_leads, school, leads[school["code"]]))
                      for school in schools if leads.get(school["code"])]
        return {code: record for code, job in candidates if (record := job.result())}


def prepare(catalog, output):
    now = japanese_now()
    schools = read_json(catalog / "registry.json", {})["schools"]
    registered = load_sources(Path("school-sources.json"), schools)
    previous = read_json(catalog / "school-research.json", {})
    registrations = registered_homepages(MANABI_HOMEPAGES, CURATED_HOMEPAGES)
    homepages = effective_homepages(registrations, previous)
    names = Counter(homepage_identity(school["name"]) for school in schools)
    profiles = {}
    for code, record in homepages.items():
        url = clean_url(record["url"], record["url"])
        if url and domain(url) == "tandai.jp" and urlsplit(url).path.startswith("/university/"):
            profiles[code] = url
    homepages = {code: record for code, record in homepages.items()
                 if published_url(record["url"], record["url"])}
    missing = {school["code"] for school in schools} - homepages.keys()
    newly_found = directory_candidates(schools, missing, profiles) if missing else {}
    homepages.update(newly_found)
    targets = []
    for school in schools:
        code = school["code"]
        research = previous.get(code, {})
        sources = [item["url"] for item in registered.get(code, [])]
        if research.get("source"):
            sources.append(research["source"]["url"])
        if research.get("url"):
            sources.append(research["url"])
        home = homepages.get(code)
        if not home and (registered.get(code) or research.get("source")):
            # A previously verified event source can still be checked without a homepage record.
            home = {"url": sources[0]}
        website = clean_url(home["url"], home["url"]) if home else None
        scope = domain(website) if website else code
        shard = int(hashlib.sha256(scope.encode()).hexdigest()[:8], 16) % SHARDS
        targets.append({
            "code": code, "shard": shard, "scope": scope, "home": home, "seeds": sources,
            **({"new_home": newly_found[code]} if code in newly_found else {}),
            **({"registered_url": registrations[code]["url"], "name": school["name"],
                "address": school.get("address", ""), "require_location": names[homepage_identity(school["name"])] > 1}
               if code in registrations and code in homepages and code not in newly_found else {}),
        })
    write_json(output, {"checked_at": timestamp(now), "targets": targets})
    print(json.dumps({"schools": len(targets), "official_homepages": len(targets) - sum(
        not target["home"] for target in targets), "homepages_found": len(newly_found)}), flush=True)


@lru_cache(maxsize=16384)
def public_host(host):
    return is_public_host(host)


def fetch_public_page(url, hosts):
    public_hosts = {host for host in hosts if public_host(host)}
    if urlsplit(url).hostname not in public_hosts:
        raise SourceError("non_public_school_host")
    return read_page(url, public_hosts)


def homepage_redirect_hosts(url):
    if not published_url(url, url):
        raise SourceError("unexpected_redirect")
    host = urlsplit(url).hostname
    check_destination(url, {host})
    hosts = {candidate for candidate in site_hosts(url) if public_host(candidate)}
    if host not in hosts:
        raise SourceError("non_public_school_host")
    return hosts


def discover_target(target, today):
    home = target["home"]
    if not home:
        return {"result": "homepage_needed", "url": None, "pages_checked": 0}
    start = clean_url(home["url"], home["url"])
    initial = error = moved = None
    if target.get("registered_url") and start:
        try:
            initial = read_page(start, homepage_redirect_hosts(start), redirect_hosts=homepage_redirect_hosts)
            html, final = initial
            if domain(final) != domain(start):
                url = published_url(final, final)
                if not url or not matches_school_homepage(target, html):
                    raise SourceError("unverified_homepage_redirect")
                moved = created_record({
                    "url": url, "directory_url": start, "origin": "website_verified",
                    "moved_from": target["registered_url"],
                })
                home, start = moved, url
        except (OSError, SourceError) as exc:
            error = exc

    def fetch(url, hosts):
        if url == start:
            if error:
                raise error
            if initial is not None:
                return initial
        return fetch_public_page(url, hosts)

    result = discover_school(home, today, 7, seeds=target["seeds"], fetch_page=fetch,
                             sitemap=event_sitemap, include_dates=True)
    if homepage := moved or target.get("new_home"):
        result["homepage"] = homepage
    return result


def read_sitemap(url, origin):
    try:
        xml, _ = fetch_public_page(url, site_hosts(origin))
        return ElementTree.fromstring(xml)
    except (URLError, TimeoutError, SourceError, ElementTree.ParseError):
        return None


@lru_cache(maxsize=8192)
def sitemap_event_urls(origin):
    url = urljoin(origin, "/sitemap.xml")
    root = read_sitemap(url, origin)
    if root is None:
        return ()
    pages = [root]
    checked = 0
    for child in root.findall("{*}sitemap/{*}loc"):
        candidate = clean_url(origin, child.text or "")
        if not candidate or domain(candidate) != domain(origin):
            continue
        path = urlsplit(candidate).path
        if path.endswith(".xml") and (EVENT_PATH.search(path) or re.search(r"pages?[-_.]", path)):
            checked += 1
            if (page := read_sitemap(candidate, origin)) is not None:
                pages.append(page)
            if checked == 2:
                break
    urls = []
    for page in pages:
        for entry in page.findall("{*}url/{*}loc"):
            candidate = clean_url(origin, entry.text or "")
            if (candidate and domain(candidate) == domain(origin) and EVENT_PATH.search(urlsplit(candidate).path)
                    and not is_archive(candidate)):
                urls.append(candidate)
    return tuple(dict.fromkeys(urls))


def event_sitemap(homepage):
    parts = urlsplit(homepage)
    return sitemap_event_urls(f"{parts.scheme}://{parts.netloc}/")


def scan(plan, shard, output):
    data = read_json(plan, {})
    today = japanese_now().date()
    targets = [target for target in data["targets"] if target["shard"] == shard]
    groups = defaultdict(list)
    for target in targets:
        groups[target["scope"]].append(target)

    def lookup(group):
        return {target["code"]: discover_target(target, today) for target in group}

    found = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        jobs = [pool.submit(lookup, group) for group in groups.values()]
        for job in as_completed(jobs):
            before = len(found)
            found.update(job.result())
            if len(found) // 100 > before // 100:
                print(json.dumps({"shard": shard, "checked": len(found), "total": len(targets)}), flush=True)
    write_json(output, {"shard": shard, "results": found})
    print(json.dumps({"shard": shard, "checked": len(found), "outcomes": Counter(
        row["result"] for row in found.values())}), flush=True)


def combine(plan, parts, output):
    data = read_json(plan, {})
    targets = {target["code"]: target["shard"] for target in data["targets"]}
    results = {}
    for shard in range(SHARDS):
        part = read_json(parts / f"school-sources-{shard}.json", {})
        if part.get("shard") != shard:
            raise ValueError(f"Missing or incorrect result for shard {shard}")
        expected = {code for code, number in targets.items() if number == shard}
        if set(part["results"]) != expected:
            raise ValueError(f"School list does not match shard {shard}")
        results.update(part["results"])
    totals = Counter(row["result"] for row in results.values())
    totals["verified_no_upcoming_candidates"] = sum(
        row["result"] == "verified" and not row.get("upcoming_candidates") for row in results.values()
    )
    totals["verified_with_upcoming_candidates"] = totals["verified"] - totals["verified_no_upcoming_candidates"]
    report = {"checked_at": data["checked_at"], "school_count": len(results), "totals": totals, "schools": results}
    write_json(output, report)
    print(json.dumps({key: value for key, value in report.items() if key != "schools"}), flush=True)


def merge(report_file, catalog):
    report = read_json(report_file, {})
    registry = read_json(catalog / "registry.json", {})["schools"]
    registered = load_sources(Path("school-sources.json"), registry)
    active = {school["code"] for school in registry}
    path = catalog / "school-research.json"
    research = read_json(path, {})
    registrations = registered_homepages(MANABI_HOMEPAGES, CURATED_HOMEPAGES)
    updates = Counter()
    for code, row in report["schools"].items():
        if code not in active:
            continue
        current = research.get(code, {})
        updated = dict(current)
        registration = registrations.get(code, {}).get("url")
        current_home = current.get("homepage")
        homepage_moved = False
        if home := row.get("homepage"):
            if moved_from := home.get("moved_from"):
                if registration == moved_from and current_home != home:
                    updated["homepage"] = home
                    homepage_moved = True
                    updates["homepages_moved"] += 1
            elif not current_home or (
                current_home.get("moved_from") and current_home["moved_from"] != registration
            ):
                updated["homepage"] = home
                updates["homepages_added"] += 1
        if (code not in registered and not current.get("source") and row["result"] == "verified"
                and (homepage_moved or current.get("result") != "verified" or row.get("upcoming_candidates"))):
            updated.update(result="verified", url=row["url"], pages_checked=row["pages_checked"])
            if (current.get("result"), current.get("url")) != ("verified", row["url"]):
                updates["new_verified_event_urls"] += 1
        if updated != current:
            research[code] = updated
    write_json(path, research)
    write_json(catalog / "school-source-sweep.json", report)
    print(json.dumps(dict(updates)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    arguments = {
        "prepare": ("catalog", "output"),
        "scan": ("plan", "shard", "output"),
        "combine": ("plan", "parts", "output"),
        "merge": ("report_file", "catalog"),
    }
    for name, fields in arguments.items():
        command = actions.add_parser(name)
        for field in fields:
            if field == "shard":
                command.add_argument(field, type=int, choices=range(SHARDS))
            else:
                command.add_argument(field, type=Path)
    args = vars(parser.parse_args())
    action = args.pop("action")
    {"prepare": prepare, "scan": scan, "combine": combine, "merge": merge}[action](**args)


if __name__ == "__main__":
    main()
