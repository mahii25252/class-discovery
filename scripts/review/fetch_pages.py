"""Save official school pages to a local directory for offline review."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from gzip import GzipFile
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.error import HTTPError
from urllib.parse import urlsplit

from collector.discovery import site_hosts
from collector.homepage_registry import is_public_host
from collector.registry import SCHOOL_CODE, read_json, write_json
from collector.transport import MAX_PUBLIC_BYTES, RobotsDenied, SourceError, read_public
from scripts.import_reviewed_sessions import load_labels
from scripts.review.page_text import (
    CHROME_PREFIX, Document, SchoolScope, build_home_index, document_base, is_strong,
    normalize_space, page_key, page_links, plain, target_url, text_lines,
)
from scripts.review.workspace import positive, work_path

REQUEST_LIMIT = 8
TEXT_LIMIT = 60_000
META_CHARSET = re.compile(rb"<meta\b[^>]{0,500}?charset\s*=\s*['\"]?([\w-]+)", re.I)
HTML_MARKUP = re.compile(r"<(?:!doctype\s+html|html\b|head\b|body\b|title\b|main\b|h[1-6]\b|p\b|div\b|table\b)", re.I)
INCOMPLETE = {"network_error", "robots_unavailable", "robots_crawl_delay_limit", "not_html", "request_limit_exceeded",
              "unexpected_redirect", "school_branch_mismatch", "source_too_large", "non_public_or_unresolved_host"}


def load_targets(catalog, sources_file, selections, codes):
    directory = read_json(catalog / "schools.json", None)["schools"]
    registered = read_json(sources_file, {})
    research = read_json(catalog / "school-research.json", {})
    sweep = read_json(catalog / "school-source-sweep.json", {}).get("schools", {})
    published = {row["school_code"] for row in read_json(catalog / "events.json", None)["events"]}
    discovered = {code for entries in (sweep, research) for code, row in entries.items()
                  if row.get("result") in {"verified", "review"} and (row.get("url") or row.get("source"))}
    eligible = set()
    if "published" in selections:
        eligible.update(published)
    if "discovered" in selections:
        eligible.update(discovered)
    if "registered" in selections:
        eligible.update(registered)
    if "all" in selections:
        eligible.update(school["code"] for school in directory)
    targets = []
    for school in directory:
        code = school["code"]
        if code not in eligible or codes and code not in codes:
            continue
        if not SCHOOL_CODE.fullmatch(code):
            raise ValueError("対象の学校コードが正しくありません")
        row = research.get(code, {})
        homepage = school.get("official_homepage") or (row.get("homepage") or {}).get("url")
        sources = registered.get(code) or ([row["source"]] if row.get("source") else [])
        if not sources:
            urls = [*school.get("source_urls", []), row.get("url"), sweep.get(code, {}).get("url")]
            sources = [{"kind": "calendar", "url": url} for url in dict.fromkeys(urls) if url]
        calendars = [source for source in sources if source.get("kind") == "calendar"]
        targets.append({**school, "official_homepage": homepage, "sources": calendars})
    if missing := set(codes) - {school["code"] for school in targets}:
        raise ValueError(f"指定条件に合う学校が見つかりません ({', '.join(sorted(missing))})")
    return targets, directory


def decode_html(raw, charset):
    content = raw
    if raw.startswith(b"\x1f\x8b"):
        with GzipFile(fileobj=BytesIO(raw)) as zipped:
            content = zipped.read(MAX_PUBLIC_BYTES + 1)
        if len(content) > MAX_PUBLIC_BYTES:
            raise SourceError("source_too_large")
    meta = META_CHARSET.search(content[:8192])
    bom = "utf-16" if content.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    for encoding in dict.fromkeys((bom, charset, meta[1].decode("ascii") if meta else None,
                                    "cp932", "euc-jp", "iso-2022-jp")):
        if not encoding or encoding.lower() in {"iso-8859-1", "latin-1", "windows-1252"}:
            continue
        if encoding.lower() in {"shift_jis", "shift-jis", "sjis", "x-sjis", "windows-31j"}:
            encoding = "cp932"
        try:
            return content.decode(encoding), encoding
        except (LookupError, UnicodeError):
            continue
    return content.decode("utf-8", errors="replace"), "utf-8 (replacement)"


class Capture:
    def __init__(self, directory, school, home_index, baseline, deferred_hosts):
        self.directory = directory
        self.school = school
        self.baseline = baseline
        self.scope = SchoolScope(school, home_index, baseline)
        self.deferred_hosts = deferred_hosts
        self.count = 0
        self.public_hosts = set()
        self.pages = []
        self.documents = {}

    def download(self, candidate):
        url, root = candidate["url"], candidate["root"]
        page = {**candidate, "final_url": None, "fetched_at": datetime.now(timezone.utc).isoformat()}
        if not self.scope.permitted(url, root):
            return {**page, "status": "excluded_url"}
        redirect_hosts = next((source.get("redirect_hosts", ()) for source in self.school["sources"]
                               if target_url(source["url"], source["url"]) == root), ())
        hosts = site_hosts(url) | site_hosts(root) | set(redirect_hosts)

        def before_request(destination):
            host = urlsplit(destination).hostname
            if host in self.deferred_hosts:
                raise SourceError("host_rate_limited")
            if not self.scope.permitted(target_url(destination, destination), root):
                raise SourceError("school_branch_mismatch")
            if host not in self.public_hosts:
                if not is_public_host(host):
                    raise SourceError("non_public_or_unresolved_host")
                self.public_hosts.add(host)
            if self.count >= REQUEST_LIMIT:
                raise SourceError("request_limit_exceeded")
            self.count += 1

        try:
            raw, charset, final = read_public(url, hosts, before_request=before_request)
            page["final_url"] = final
            html, encoding = decode_html(raw, charset)
            if not HTML_MARKUP.search(html[:8192]):
                return {**page, "status": "not_html"}
            document = Document(html)
        except RobotsDenied as error:
            return {**page, "status": "robots_disallowed", "denied_url": error.url}
        except HTTPError as error:
            with error:
                if error.code == 429:
                    self.deferred_hosts.add(urlsplit(error.url).hostname)
                return {**page, "status": f"http_{error.code}"}
        except SourceError as error:
            return {**page, "status": str(error)}
        except (OSError, ValueError, EOFError, RecursionError):
            return {**page, "status": "network_error"}

        filename = f"{len(self.pages) + 1:02}.html"
        (self.directory / filename).write_bytes(raw)
        self.documents[filename] = document
        return {**page, "status": "saved", "file": filename, "detected_encoding": encoding,
                "sha256": sha256(raw).hexdigest()}

    def next_page(self):
        visited = {page_key(url) for page in self.pages for url in (page["url"], page["final_url"]) if url}
        for source in self.school["sources"]:
            url = target_url(source["url"], source["url"])
            if url and page_key(url) not in visited:
                return {"url": url, "role": "primary", "depth": 0, "root": url}

        candidates = {}
        strong = False
        for page in self.pages:
            if page["status"] != "saved":
                continue
            document = self.documents[page["file"]]
            try:
                strong |= is_strong(document, self.baseline)
                if page["depth"] < 2:
                    for child in page_links(document, page["final_url"], page["root"], self.scope, page["depth"]):
                        key = page_key(child["url"])
                        if key not in visited and (key not in candidates or child["score"] > candidates[key]["score"]):
                            candidates[key] = child
            except RecursionError:
                continue
        if candidates:
            choice = min(candidates.values(), key=lambda row: (-row["score"], row["depth"], row["url"]))
            choice.pop("score")
            return choice
        if not strong and self.scope.home and page_key(self.scope.home) not in visited:
            return {"url": self.scope.home, "role": "homepage", "depth": 0, "root": self.scope.home}
        return None

    def write_text(self):
        sections = []
        chrome_seen = set()
        saved = [page for page in self.pages if page["status"] == "saved"]
        for page in saved:
            doc = self.documents[page["file"]]
            url = page["final_url"]
            header = f"## {url}\n<title> {doc.title or '（タイトルなし）'}\n"
            try:
                lines = []
                for line in text_lines(doc.root, document_base(doc, url)):
                    if line.startswith(CHROME_PREFIX):
                        line = line.removeprefix(CHROME_PREFIX)
                        if line in chrome_seen:
                            continue
                        chrome_seen.add(line)
                    lines.append(line)
                body = "\n".join(lines)
            except RecursionError:
                body = normalize_space(plain(doc.root, TEXT_LIMIT))
            marker = "\n［本文表示の上限。残りはHTML原本を確認］"
            budget = TEXT_LIMIT // len(saved)
            if len(body) > budget:
                body = body[:budget - len(marker)].rsplit("\n", 1)[0] + marker
            sections.append(header + body)
        (self.directory / "pages.txt").write_text("\n\n".join(sections) + "\n", encoding="utf-8")

    def run(self):
        while self.count < REQUEST_LIMIT and (candidate := self.next_page()):
            page = self.download(candidate)
            self.pages.append(page)
            if page["status"] in {"http_429", "host_rate_limited"}:
                break
        self.write_text()
        return self.pages


def incomplete(page):
    status = page["status"]
    return status in INCOMPLETE or status.startswith("http_5") or status in {
        "http_401", "http_403", "http_429", "host_rate_limited",
    }


def comparable(pages):
    return sorted((page["url"], page["final_url"] or "", page["status"], page.get("sha256", ""))
                  for page in pages)


def save_school(folder, school, index, baseline, previous, already_reviewed, hosts, locks):
    code = school["code"]
    destination = folder / code
    if destination.exists():
        return code, read_json(destination / "pages.json", None)["review"]
    with TemporaryDirectory(dir=folder, prefix=".capture-") as temp:
        storage = Path(temp)
        # Serialize schools sharing their main host. Redirects also use the shared transport spacing.
        start = school.get("official_homepage") or next((row["url"] for row in school["sources"]), "")
        host = (urlsplit(start).hostname or "").removeprefix("www.")
        with locks[host]:
            pages = Capture(storage, school, index, baseline, hosts).run()
        previous_capture = read_json(previous / "pages" / code / "pages.json", {}) if previous else {}
        if not any(page["status"] == "saved" for page in pages) or any(map(incomplete, pages)):
            review = "incomplete"
        elif (code in already_reviewed or previous_capture.get("review") == "unchanged") and (
            comparable(pages) == comparable(previous_capture.get("pages", []))
        ):
            review = "unchanged"
        else:
            review = "ready"
        write_json(storage / "school.json", school)
        write_json(storage / "pages.json", {"pages": pages, "review": review})
        storage.rename(destination)
    return code, review


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True, help="Local copy of the catalog")
    parser.add_argument("--work-dir", type=work_path, required=True)
    parser.add_argument("--baseline", type=date.fromisoformat, required=True)
    parser.add_argument("--selection", action="append", choices=("published", "discovered", "registered", "all"))
    parser.add_argument("--school", action="append", default=[])
    parser.add_argument("--sources", type=Path, default=Path("school-sources.json"))
    parser.add_argument("--previous", type=work_path, help="Previous completed review directory")
    parser.add_argument("--workers", type=positive, default=8)
    args = parser.parse_args()
    if args.previous == args.work_dir:
        parser.error("--previous と --work-dir は別の場所を指定してください")
    if args.previous and not (args.previous / "pages").is_dir():
        parser.error("--previous に前回の pages が必要です")
    selection = args.selection or (["all"] if args.school else ["published", "discovered"])
    targets, directory = load_targets(args.catalog, args.sources, selection, args.school)
    if not targets:
        parser.error("対象の学校が見つかりません")
    folder = args.work_dir / "pages"
    folder.mkdir(parents=True, exist_ok=True)
    settings = {"baseline": args.baseline.isoformat(), "previous": str(args.previous or ""),
                "schools": [school["code"] for school in targets]}
    settings_path = args.work_dir / "capture.json"
    prior_settings = read_json(settings_path, settings)
    if prior_settings != settings:
        parser.error("同じ作業フォルダーを再開するときは前回と同じ対象・基準日を指定してください")
    write_json(settings_path, settings)
    labels = load_labels(args.previous / "labels", []) if args.previous else {}
    reviewed = {code for code, label in labels.items() if label.get("readable") is True}
    index = build_home_index(directory)
    hosts, locks = set(), defaultdict(Lock)
    with ThreadPoolExecutor(max_workers=args.workers) as workers:
        for code, status in workers.map(
            lambda school: save_school(folder, school, index, args.baseline, args.previous, reviewed, hosts, locks),
            targets,
        ):
            print(code, status, flush=True)
    denied = sorted({url for school in targets
                     for page in read_json(folder / school["code"] / "pages.json", {})["pages"]
                     if page.get("denied_url") for url in (page["url"], page["denied_url"])})
    write_json(args.work_dir / "robots-denied.json", denied)


if __name__ == "__main__":
    main()
