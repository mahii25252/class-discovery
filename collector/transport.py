"""Read registered public sources under the site's robots directives."""

from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from threading import Lock
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import BaseHandler, HTTPRedirectHandler, Request, build_opener

from .robots import CACHE_SECONDS, MAX_CRAWL_DELAY, PRODUCT, allows, directives, url_key

USER_AGENT = f"{PRODUCT}/1.0 (public school event schedules)"
MAX_PUBLIC_BYTES = 1_500_000
MAX_ROBOTS_BYTES = 512_000
DENY_FILE = Path(__file__).with_name("robots-deny.json")


class SourceError(ValueError):
    pass


class RobotsDenied(SourceError):
    def __init__(self, url):
        super().__init__("robots_disallowed")
        self.url = url


def check_destination(url, allowed_hosts):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https" or not parsed.hostname or parsed.hostname not in allowed_hosts
        or parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443)
    ):
        raise SourceError("unexpected_redirect")


class RestrictedRedirect(HTTPRedirectHandler):
    def __init__(self, hosts, redirect_hosts=None):
        self.hosts = hosts
        self.redirect_hosts = redirect_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if self.redirect_hosts:
            self.hosts.update(self.redirect_hosts(newurl))
        check_destination(newurl, self.hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class PublicPolicies:
    def __init__(self):
        self.lock = Lock()
        self.host_locks = defaultdict(Lock)
        self.restore({})

    def restore(self, state, run=None):
        self.policies = state.get("hosts", {})
        self.redirects = {}
        self.denied_redirects = set(state.get("denied_redirects", ()))
        self.run = run
        same_run = state if run and state.get("run") == run else {}
        self.failures = set(same_run.get("unavailable_hosts", ()))
        self.long_delay_hosts = set(same_run.get("long_delay_hosts", ()))
        self.last_request = same_run.get("last_request", {})
        self.pages = defaultdict(int)
        self.known_denied = {url_key(url) for url in json.loads(DENY_FILE.read_text(encoding="utf-8"))["bad"]}

    def snapshot(self):
        saved = {"hosts": self.policies, "denied_redirects": sorted(self.denied_redirects)}
        if self.run:
            now = time.monotonic()
            saved.update(run=self.run, unavailable_hosts=sorted(self.failures),
                         long_delay_hosts=sorted(self.long_delay_hosts),
                         last_request={host: (start, delay) for host, (start, delay) in self.last_request.items()
                                       if now - start < MAX_CRAWL_DELAY})
        return saved

    def excludes(self, url):
        return redirect_key(url) in self.denied_redirects or any(
            url_key(source) in self.known_denied or not allows(self.policies.get(urlsplit(source).hostname, {}), source)
            for source in (url, self.redirects.get(url)) if source
        )

    def policy(self, host, allowed_hosts):
        with self.host_locks[host]:
            if host in self.failures:
                raise SourceError("robots_unavailable")
            previous = self.policies.get(host, {})
            if previous.get("expires", 0) > time.time():
                return previous
            try:
                policy = read_robots(host, self, allowed_hosts)
            except (OSError, SourceError) as error:
                self.failures.add(host)
                raise SourceError("robots_unavailable") from error
            policy["expires"] = int(time.time()) + CACHE_SECONDS
            self.policies[host] = policy
            return policy

    def reserve(self, host, delay, *, page):
        host = host.removeprefix("www.")
        long_delay = delay > MAX_CRAWL_DELAY
        while True:
            with self.lock:
                if long_delay and (self.pages[host] or host in self.long_delay_hosts):
                    raise SourceError("robots_crawl_delay_limit")
                now = time.monotonic()
                interval = 1 if long_delay else max(1, delay)
                last, last_interval = self.last_request.get(host, (now - interval, 0))
                wait = last + max(last_interval, interval) - now
                if wait <= 0:
                    self.last_request[host] = now, interval
                    if page:
                        self.pages[host] += 1
                        if long_delay:
                            self.long_delay_hosts.add(host)
                    return
            time.sleep(wait)


class PublicRequestSpacing(BaseHandler):
    def __init__(self, policies, allowed_hosts, *, robots_file=False, before_request=None):
        self.policies = policies
        self.allowed_hosts = allowed_hosts
        self.robots_file = robots_file
        self.before_request = before_request

    def https_request(self, request):
        url = request.full_url
        host = urlsplit(url).hostname
        if self.robots_file:
            self.policies.reserve(host, 1, page=False)
        else:
            if url_key(url) in self.policies.known_denied:
                raise RobotsDenied(url)
            if self.before_request:
                self.before_request(url)
            policy = self.policies.policy(host, self.allowed_hosts)
            if not allows(policy, url):
                raise RobotsDenied(url)
            self.policies.reserve(host, policy["delay"], page=True)
        return request


def read_robots(host, policies, allowed_hosts):
    base = host.removeprefix("www.")
    hosts = allowed_hosts & {base, "www." + base}
    opener = build_opener(RestrictedRedirect(hosts), PublicRequestSpacing(policies, hosts, robots_file=True))
    request = Request(f"https://{host}/robots.txt", headers={"User-Agent": USER_AGENT})
    try:
        with opener.open(request, timeout=12) as response:
            raw = response.read(MAX_ROBOTS_BYTES + 1)
            if len(raw) > MAX_ROBOTS_BYTES:
                raise SourceError("robots_too_large")
            return directives(raw.decode("utf-8-sig", errors="replace"))
    except HTTPError as error:
        with error:
            if error.code == 404:
                return {"delay": 0}
            if error.code in (401, 403):
                return {"denied": True}
            raise


PUBLIC_POLICIES = PublicPolicies()


def redirect_key(url):
    # A redirect may carry a session-bearing URL. Save only the requested URL's digest.
    return sha256(url.encode()).hexdigest()


def read_public(url, allowed_hosts, *, max_bytes=MAX_PUBLIC_BYTES, before_request=None, redirect_hosts=None):
    check_destination(url, allowed_hosts)
    allowed_hosts = set(allowed_hosts)
    opener = build_opener(RestrictedRedirect(allowed_hosts, redirect_hosts),
                          PublicRequestSpacing(PUBLIC_POLICIES, allowed_hosts, before_request=before_request))
    request = Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with opener.open(request, timeout=12) as response:
            raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise SourceError("source_too_large")
            final = response.geturl()
            if final != url:
                PUBLIC_POLICIES.redirects[url] = final
            else:
                PUBLIC_POLICIES.redirects.pop(url, None)
            PUBLIC_POLICIES.denied_redirects.discard(redirect_key(url))
            return raw, response.headers.get_content_charset(), final
    except RobotsDenied as error:
        if error.url != url:
            PUBLIC_POLICIES.denied_redirects.add(redirect_key(url))
        raise
