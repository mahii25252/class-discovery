"""Robots directives for the SchoolEventCatalog crawler."""

import re
from urllib.parse import quote, urlsplit

PRODUCT = "SchoolEventCatalog"
CACHE_SECONDS = 24 * 60 * 60
MAX_CRAWL_DELAY = 30
UNRESERVED = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~")
ESCAPE = re.compile(r"%([0-9a-fA-F]{2})")


def escaped_path(value):
    def normalize(match):
        char = chr(int(match[1], 16))
        return char if char in UNRESERVED else match[0].upper()

    return ESCAPE.sub(normalize, quote(value, safe="/?:@!$&'()*+,;=-._~%[]"))


def target(url):
    parts = urlsplit(url)
    path = parts.path or "/"
    return escaped_path(path + ("?" + parts.query if parts.query else ""))


def url_key(url):
    parts = urlsplit(url)
    return parts.hostname, target(url)


def matches(pattern, path):
    # Robots patterns match a prefix by default. Only '*' and terminal '$' are special.
    anchored = pattern.endswith("$")
    first, *rest = (pattern[:-1] if anchored else pattern).split("*")
    if not path.startswith(first):
        return False
    if not rest:
        return not anchored or len(first) == len(path)
    end = len(path)
    if anchored:
        last = rest.pop()
        if not path.endswith(last):
            return False
        end -= len(last)
    offset = len(first)
    for part in rest:
        index = path.find(part, offset, end)
        if index < 0:
            return False
        offset = index + len(part)
    return offset <= end


def directives(text):
    groups = []
    agents, rules, delays = [], [], []

    for line in text.splitlines():
        key, _, value = line.split("#", 1)[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if rules or delays:
                groups.append((agents, rules, delays))
                agents, rules, delays = [], [], []
            agents.append(value.lower())
        elif agents and key in {"allow", "disallow"}:
            rules.append([key == "allow", escaped_path(value)] if value.startswith("/") else None)
        elif agents and key == "crawl-delay" and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
            delays.append(min(float(value), MAX_CRAWL_DELAY + 1))
    groups.append((agents, rules, delays))
    agent = PRODUCT.lower()
    if not any(agent in agents for agents, _, _ in groups):
        agent = "*"
    return {
        "rules": [rule for agents, rules, _ in groups if agent in agents for rule in rules if rule],
        "delay": max((delay for agents, _, delays in groups if agent in agents for delay in delays), default=0),
    }


def allows(policy, url):
    if policy.get("denied"):
        return False
    path = target(url)
    _, allowed = max(
        ((len(ESCAPE.sub("x", pattern)), allow) for allow, pattern in policy.get("rules", ())
         if matches(pattern, path)),
        default=(0, True),
    )
    return allowed
