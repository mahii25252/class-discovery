"""Share approved HTML responses between the collector and excerpt extraction."""

from pathlib import Path

from collector.discovery import site_hosts
from collector.reviewed import ReviewedRequests
from collector.sources import read_html
from collector.transport import SourceError
from trial.candidates import TrialHTML
from trial.settings import ROOT, read


class StoredPages:
    """Read a local capture through the same parser without making network requests."""

    def __init__(self, directory):
        self.directory = directory
        self.pages = {row["final_url"]: row for row in read(directory / "pages.json")["pages"]
                      if row["status"] == "saved"}

    def fetch(self, url, hosts):
        if url not in self.pages:
            raise SourceError("snapshot_unavailable")
        row = self.pages[url]
        encoding = row.get("detected_encoding") or row.get("charset") or ""
        return (self.directory / Path(row["file"]).name).read_bytes(), encoding.partition(" (")[0], url


class Pages:
    def __init__(self, school, registered, snapshot=None, shared=None):
        self.approved = set(school["pages"])
        self.homepage = school["home"]
        self.sources = {row["url"]: row for row in registered}
        self.requests = (StoredPages(snapshot / school["code"]) if snapshot is not None
                         else ReviewedRequests(self.homepage, self.approved))
        self.shared = shared
        self.responses = {}

    def source(self, url):
        return self.sources.get(url, {"kind": "calendar", "url": url, "weekday_year": True})

    def load(self, url):
        source = self.source(url)
        # A redirect can reach another approved URL. Reuse that response as well.
        if self.shared is not None and url in self.shared and self.shared[url] is not None:
            answer = self.shared[url]
            if isinstance(answer, Exception):
                raise answer
        else:
            try:
                answer = self.requests.fetch(url, site_hosts(url) | set(source.get("redirect_hosts", ())))
            except (OSError, ValueError) as error:
                if self.shared is not None and url in self.shared:
                    self.shared[url] = error
                raise
            if self.shared is not None:
                for key in {url, answer[2]} & self.shared.keys() & self.approved:
                    self.shared[key] = answer
        self.responses[url] = answer
        return read_html(source, fetch=self.fetch, parser_factory=TrialHTML, decode_errors="replace")

    def fetch(self, url, hosts):
        if url not in self.responses:
            raise SourceError("page_not_loaded")
        return self.responses[url]


def registered_sources():
    return read(ROOT / "school-sources.json")
