"""Keep headings, tables and local link context from captured HTML."""

from collections import defaultdict, deque
from dataclasses import dataclass, field
from html.parser import HTMLParser
from itertools import zip_longest
import os
from pathlib import PurePosixPath
import re
import unicodedata
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

from collector.discovery import (
    AUDIENCE_MISMATCH, EVENT_LINK, EVENT_PATH, IRRELEVANT_LINK, NO_HTML_PATH,
    anchored_school_site, clean_url, domain, site_path,
)
from collector.programs import PROGRAM_LINK
from collector.sources import EVENT, FULL_DATE, SHORT_DATE, WEEKDAY, date_spans

REPORT = re.compile(r"開催報告|実施報告|開催しました|実施しました|開催の様子|入試結果|合格発表|合否|"
                    r"教(?:職)?員(?:の方|向け|対象|用)|教員説明会|アーカイブ|開催レポート|過去の開催|"
                    r"(?:^|[/_-])(?:report|archives?|exam[-_]?results?|results?|teachers?)(?:[/_.-]|$)", re.I)
SUBMISSION = re.compile(r"(?:^|/)(?:submit|confirm|thanks|complete|login|logout|wp-admin|wp-json|"
                        r"cart|checkout)(?:[/_.-]|$)|/(?:cgi-bin|wp-login)(?:[/_.-]|$)", re.I)
FORM_LINK = re.compile(r"申(?:し)?込(?:み|む|はこちら)|予約する|予約フォーム|申請|エントリーフォーム|"
                       r"(?:^|[/_-])(?:apply|reserve|reservation|form)(?:[/_.-]|$)", re.I)
SCHEDULE = re.compile(r"開催(?:日程|日時|予定|情報|概要|一覧)|日程(?:一覧|表)|イベント(?:日程|一覧|情報|カレンダー)|"
                      r"スケジュール|説明会|見学会|入学体験|体験(?:入学|授業|実習|講座)|school[-_]?tour|"
                      r"(?:^|[/_-])(?:schedule|calendar|briefing|meeting|guidance|session)(?:[/_.-]|$)", re.I)
PROGRAM = re.compile(r"体験(?:メニュー|内容|プログラム|授業|実習)|模擬(?:授業|講義|実習)|"
                     r"当日(?:の流れ|の内容|のプログラム)|ワークショップ|workshop", re.I)
DETAIL = re.compile(r"^(?:詳細(?:を見る|はこちら)?|もっと見る|(?:詳しくは)?こちら(?:から)?|"
                    r"詳しく見る|read more|view details?|more|details?)[。→＞>」]*$", re.I)
OFF_TOPIC = re.compile(r"部活動・生徒会|キャリア教育|進路指導|アクセス|交通案内|資料請求|入試要項|"
                       r"募集要項|転学|編入学|事務取扱時間|授業時間|留学|海外研修|アンケート|参加者の声|動画はこちら|"
                       r"検索|language|bookmark|サイトマップ|プライバシー|"
                       r"別(?:の)?(?:学校|校舎|キャンパス)|他(?:の)?(?:校舎|キャンパス)", re.I)
OFF_TOPIC_PATH = re.compile(
    r"(?:^|/)(?:access|map|faq|privacy|tuition|scholarship|staff|modal[_-][^/]*|voice|"
    r"studyabroad|movie|search|sitemap)(?:[/_.-]|$)", re.I,
)
YEAR_IN_PATH = re.compile(r"(?:^|[/_.-])(20\d{2})(?=$|[/_.-]|年度?|(?:0[1-9]|1[0-2])(?:\d{2})?(?:[/_.-]|$))")
YEAR_IN_TEXT = re.compile(r"(?<!\d)(20\d{2})(?:年度?|[./-]\d)|令和\s*(元|\d{1,2})\s*年度?")
CAMPUS_MARKERS = {"campus", "campuses", "school", "schools", "site"}
DIRECTORY_DOMAINS = {"tandai.jp", "high-school.manabi-map.app"}


def normalized(text):
    return normalize_space(unicodedata.normalize("NFKC", text))


def normalize_space(text):
    return " ".join(text.split())


def target_url(base, href):
    """Normalize a public document URL with the collector's query allowlist."""
    if not href or len(href) > 2048 or "\\" in href or re.search(r"[\x00-\x1f\x7f]", href):
        return None
    try:
        raw = urlsplit(urljoin(base, href))
        if raw.scheme not in {"http", "https"}:
            return None
        if raw.port not in (None, 443 if raw.scheme == "https" else 80):
            return None
        if not raw.hostname or not raw.hostname.isascii() or raw.hostname.endswith("."):
            return None
        if raw.path.startswith("//") or "\\" in unquote(raw.path):
            return None
        if any(part in {".", ".."} for part in unquote(raw.path).split("/")):
            return None
        if any(re.search(r"[\x00-\x1f\x7f]", part) for part in (unquote(raw.path), unquote(raw.query))):
            return None
        clean = clean_url(base, href)
        if not clean or len(clean) > 2048 or NO_HTML_PATH.search(unquote(raw.path)):
            return None
        if raw.query and (not parse_qsl(raw.query) or re.search(r"[^a-z0-9_=&%]", raw.query, re.I)):
            return None
        return clean
    except (ValueError, TypeError):
        return None


def url_key(url):
    parts = urlsplit(url)
    path = parts.path
    path = re.sub(r"%[0-9a-f]{2}", lambda match: match[0].upper(), path, flags=re.I)
    return parts.scheme, parts.hostname, path or "/", tuple(sorted(parse_qsl(parts.query)))


def page_key(url):
    scheme, host, path, query = url_key(url)
    path = re.sub(r"/(?:index|default)\.(?:html?|php|aspx?)$", "/", path, flags=re.I)
    return scheme, host, path.rstrip("/") or "/", query


def usable_path(url, baseline):
    path = unquote(urlsplit(url).path)
    return not (SUBMISSION.search(path) or REPORT.search(path) or old_path(path, baseline))


def old_path(path, baseline):
    return any(int(match[1]) < baseline.year for match in YEAR_IN_PATH.finditer(path))


def school_prefix(url):
    path = site_path(url)
    if path == ("",):
        return ()
    if "." in path[-1]:
        path = path[:-1]
    return path


class SchoolScope:
    def __init__(self, school, home_index, baseline):
        self.baseline = baseline
        self.code = school["code"]
        home = school.get("official_homepage")
        self.home = target_url(home, home) if home else None
        if self.home and domain(self.home) in DIRECTORY_DOMAINS:
            self.home = None
        self.seeds = {source["url"]: source for source in school["sources"]}
        self.home_index = home_index

    def permitted(self, url, root, label="", context=""):
        if not url or not usable_path(url, self.baseline):
            return False
        if url == root:
            return True
        dest, root_domain = domain(url), domain(root)
        source = next((source for seed, source in self.seeds.items() if page_key(seed) == page_key(root)), {})
        approved = {host.removeprefix("www.") for host in source.get("redirect_hosts", ())}
        if dest != root_domain and not dest.endswith("." + root_domain) and dest not in approved:
            return False
        path = site_path(url)
        root_path = site_path(root)
        owners = self.home_index.get(dest, {})
        own = owners.get(self.code)
        for code, (prefix, name, _) in owners.items():
            if code == self.code:
                continue
            if prefix and path[:len(prefix)] == prefix and (not own or len(prefix) > len(own[0])):
                return False
            if len(name) >= 5 and name in label and (not own or own[1] not in label):
                return False
        if own and self.other_campus(own, owners, label, context):
            return False
        if self.home and domain(self.home) == root_domain:
            if anchored_school_site(self.home, root):
                return dest in approved or anchored_school_site(self.home, url)
            if root == self.home:
                return anchored_school_site(self.home, url)
        for index, segment in enumerate(root_path[:-1]):
            if segment in CAMPUS_MARKERS and index + 1 < len(path) and path[:index + 1] == root_path[:index + 1]:
                if path[index + 1] != root_path[index + 1]:
                    return False
        if (len(self.home_index.get(root_domain, {})) > 1 or root_domain == "sites.google.com") and root_path[0]:
            if path[0] != root_path[0]:
                return False
        return dest in approved or dest == root_domain

    def other_campus(self, own, owners, label, context):
        if not label and not context:
            return False
        local, other = set(), set()
        for code, (_, name, area) in owners.items():
            if code == self.code:
                continue
            common = os.path.commonprefix([own[1], name])
            own_suffix, other_suffix = own[1][len(common):], name[len(common):]
            if len(common) < 5 or not any(re.fullmatch(r"[^校]{1,8}校", value)
                                          for value in (own_suffix, other_suffix)):
                continue
            local.add(own_suffix[:-1] if own_suffix.endswith("校") else own[2])
            other.add(other_suffix[:-1] if other_suffix.endswith("校") else area)
        local.discard("")
        other.difference_update(local | {""})

        def names(text, places):
            return any(re.search(r"[\[【]\s*" + re.escape(place) + r"\s*[\]】]|" + re.escape(place)
                                 + r"\s*(?:校|キャンパス)", text) for place in places)

        if names(label, local):
            return False
        if names(label, other):
            return True
        return names(context, other) and not names(context, local)


@dataclass
class Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    parent: object = None
    children: list = field(default_factory=list)


VOID = set("area base br col embed hr img input link meta param source track wbr".split())
SKIP = {"script", "style", "template", "svg", "noscript"}
BLOCK = set("address article aside blockquote caption dd div dl dt fieldset figcaption figure "
            "footer form h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section table ul".split())
HEADINGS = {f"h{i}" for i in range(1, 7)}
CHROME = re.compile(r"(?:^|[ _-])(?:site[-_]?header|global[-_]?(?:nav|menu)|g[-_]?nav|header[-_]?(?:wrap|menu)|"
                    r"footer|breadcrumb|utility[-_]?nav|social[-_]?links)(?:[ _-]|$)", re.I)
CARD = re.compile(r"card|event|schedule|article|item|box|entry", re.I)
CHROME_PREFIX = "\x01"


class Document(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.root = Node("document")
        self.stack = [self.root]
        self.anchors = []
        self.form_actions = []
        self.base = None
        self.title = ""
        self.feed(text)
        self.close()
        title = next(iter(descendants(self.root, {"title"})), None)
        if title:
            self.title = normalize_space(plain(title))

    def close_optional(self, tags, boundary):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag in tags:
                del self.stack[i:]
                return
            if self.stack[i].tag in boundary:
                return

    def handle_starttag(self, tag, attrs):
        if tag in BLOCK:
            self.close_optional({"p"}, {"table", "td", "th", "article", "section"})
        if tag == "a":
            self.close_optional({"a"}, {"td", "th", "li"})
        if tag == "li":
            self.close_optional({"li"}, {"ol", "ul"})
        if tag in {"dt", "dd"}:
            self.close_optional({"dt", "dd"}, {"dl"})
        if tag in {"td", "th"}:
            self.close_optional({"td", "th"}, {"tr", "table"})
        if tag == "tr":
            self.close_optional({"tr"}, {"tbody", "thead", "tfoot", "table"})
        if tag in {"thead", "tbody", "tfoot"}:
            self.close_optional({"thead", "tbody", "tfoot"}, {"table"})
        node = Node(tag, {key: value or "" for key, value in attrs}, self.stack[-1])
        node.parent.children.append(node)
        if tag not in VOID:
            self.stack.append(node)
        if tag == "a" and node.attrs.get("href"):
            self.anchors.append(node)
        elif tag in {"form", "button", "input"}:
            action = node.attrs.get("action") if tag == "form" else node.attrs.get("formaction")
            if action:
                self.form_actions.append(action)
        elif tag == "base" and not self.base:
            self.base = node.attrs.get("href")

    def handle_endtag(self, tag):
        self.close_optional({tag}, set())

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def ancestors(node):
    while node.parent:
        node = node.parent
        yield node


def descendants(node, tags, stop=()):
    pending = list(reversed(node.children))
    while pending:
        child = pending.pop()
        if isinstance(child, Node) and child.tag not in SKIP:
            if child.tag in tags:
                yield child
            if child.tag not in stop:
                pending.extend(reversed(child.children))


def plain(node, limit=1200):
    parts = []
    remaining = limit
    pending = [node]
    while pending and remaining > 0:
        item = pending.pop()
        if isinstance(item, str):
            parts.append(item[:remaining])
            remaining -= len(item)
        elif item.tag not in SKIP:
            if item.tag == "img":
                pending.append(item.attrs.get("alt", ""))
            else:
                if item.tag in BLOCK or item.tag in {"br", "tr", "td", "th"}:
                    parts.append(" ")
                    pending.append(" ")
                pending.extend(reversed(item.children))
    return "".join(parts)


def visible_rows(text):
    return dated_context(text) or EVENT_LINK.search(text) or EVENT.search(text) or PROGRAM.search(text)


def display_url(base, value):
    try:
        joined = urljoin(base, value)
        parts = urlsplit(joined)
        if parts.scheme in {"http", "https", "mailto", "tel"}:
            return joined
    except ValueError:
        pass
    return ""


def image_text(node, base):
    src = node.attrs.get("data-src") or node.attrs.get("data-original") or node.attrs.get("src", "")
    if not src or src.startswith("data:"):
        srcset = node.attrs.get("data-srcset") or node.attrs.get("srcset", "")
        if not srcset.startswith("data:"):
            sources = srcset.split(",", 1)[0].split()
            if sources:
                src = sources[0]
    filename = ""
    try:
        if not src.startswith("data:"):
            filename = PurePosixPath(unquote(urlsplit(urljoin(base, src)).path)).name if src else ""
    except ValueError:
        pass
    alt = normalize_space(re.sub(r"<br\s*/?>", " ", node.attrs.get("alt", ""), flags=re.I))
    fields = " / ".join(part for part in (alt, filename) if part)
    return f" ［画像 {fields}］ " if fields else ""


def inline(node, base):
    if isinstance(node, str):
        return node
    if node.tag in SKIP or node.tag == "head":
        return ""
    if node.tag == "img":
        return image_text(node, base)
    if node.tag == "br":
        return "\n"
    value = "".join(inline(child, base) for child in node.children)
    if node.tag == "a":
        url = display_url(base, node.attrs.get("href", "")) if node.attrs.get("href") else ""
        label = normalize_space(value) or normalize_space(node.attrs.get("aria-label") or node.attrs.get("title", ""))
        return f"{label} <{url}>" if url and label else f"<{url}>" if url else label
    if node.tag == "option":
        return "\n" + normalize_space(value)
    return f"\n{value}\n" if node.tag in BLOCK else value


def table_lines(table, base):
    carry = {}
    for row in descendants(table, {"tr"}, {"table"}):
        cells = list(descendants(row, {"td", "th"}, {"td", "th", "tr", "table"}))
        columns = {column: label for column, (remaining, label) in carry.items()}
        carry = {column: (remaining - 1, label) for column, (remaining, label) in carry.items()
                 if remaining > 1}
        column = 0
        for cell in cells:
            while column in columns:
                column += 1
            value = tuple(line.replace("|", "｜") for raw in inline(cell, base).splitlines()
                          if (line := normalize_space(raw))) or ("",)
            try:
                span = max(1, min(100, int(cell.attrs.get("colspan", 1))))
                height = max(1, min(100, int(cell.attrs.get("rowspan", 1))))
            except ValueError:
                span, height = 1, 1
            for i in range(span):
                columns[column + i] = value if i == 0 else ("↳",)
                if height > 1:
                    carry[column + i] = height - 1, columns[column + i]
            column += span
        if columns:
            values = [columns.get(i, ("",)) for i in range(max(columns) + 1)]
            compact = " | ".join(" / ".join(lines) for lines in values)
            if len(compact) <= 160:
                yield "| " + compact + " |"
            else:
                for i, cells in enumerate(zip_longest(*values, fillvalue="")):
                    yield ("  | " if i else "| ") + " | ".join(cells) + " |"


def text_lines(node, base):
    if node.tag in SKIP or node.tag in {"head", "title"} or node.attrs.get("aria-hidden") == "true":
        return
    if node.tag == "table":
        for caption in descendants(node, {"caption"}, {"table"}):
            yield normalize_space(inline(caption, base))
        yield from table_lines(node, base)
        return
    if node.tag in HEADINGS:
        value = normalize_space(inline(node, base))
        if value:
            yield "#" * int(node.tag[1]) + " " + value
        return
    if node.tag == "li":
        if any(isinstance(child, Node) and child.tag in {"ul", "ol", "table"} for child in node.children):
            lines = text_children(node, base)
        else:
            lines = (normalize_space(line) for line in inline(node, base).splitlines())
        first = True
        for line in filter(None, lines):
            yield ("- " if first else "  ") + line
            first = False
        return
    if node.tag == "hr":
        yield "---"
        return
    page_header = node.tag == "header" and not any(
        parent.tag in {"article", "main", "section"} for parent in ancestors(node)
    )
    if (page_header or node.tag in {"nav", "footer"}
            or node.attrs.get("role") in {"navigation", "contentinfo", "banner"}
            or CHROME.search(node.attrs.get("class", "") + " " + node.attrs.get("id", ""))):
        for line in text_children(node, base):
            if visible_rows(normalized(re.sub(r"<[^>]*>", "", line))):
                yield CHROME_PREFIX + line.removeprefix(CHROME_PREFIX)
        return
    yield from text_children(node, base)


def text_children(node, base):
    pending = []

    def flush():
        for raw in "".join(pending).splitlines():
            if line := normalize_space(raw):
                yield line
        pending.clear()

    for child in node.children:
        if isinstance(child, Node) and (child.tag in BLOCK or child.tag in {"html", "body", "head", "title"}):
            yield from flush()
            yield from text_lines(child, base)
        else:
            pending.append(inline(child, base))
    yield from flush()


def explicit_dates(text, baseline):
    dates = date_spans(text, baseline, weekday_inference=True)
    if not dates and any(WEEKDAY.match(text[match.end():]) for match in SHORT_DATE.finditer(text)):
        dates = date_spans(text, baseline, year_hint=baseline.year)
    return [day for _, _, day in dates]


def old_text(text, baseline):
    years = [int(year) if year else 2018 + (1 if era == "元" else int(era))
             for year, era in YEAR_IN_TEXT.findall(text)]
    return bool(years) and max(years) < baseline.year


def dated_context(text):
    return bool(FULL_DATE.search(text) or SHORT_DATE.search(text))


def event_context(text):
    return bool(EVENT.search(text) or EVENT_LINK.search(text) or SCHEDULE.search(text))


def anchor_context(anchor):
    parent = anchor.parent
    fallback = ""
    while parent and parent.tag not in {"main", "body", "html", "document", "table", "ul", "ol", "nav", "footer", "header"}:
        row = parent.tag in {"tr", "li", "article", "dt", "dd"}
        box = parent.tag == "div" and CARD.search(parent.attrs.get("class", ""))
        if row or box or parent.tag in {"div", "p", "section"}:
            limit = 850 if row else 450
            value = normalized(plain(parent, limit + 1))
            # A broad container can include many independent events or menu items.
            if len(value) > limit or len(list(descendants(parent, {"a"}))) > (4 if row else 2):
                break
            if row or (box and (dated_context(value) or event_context(value))):
                return value
            if dated_context(value):
                return value
            if not fallback:
                fallback = value
        parent = parent.parent
    return fallback


def nearby_heading(anchor):
    node = anchor
    while node.parent and node.parent.tag not in {"body", "html", "document"}:
        siblings = node.parent.children
        for i, sibling in enumerate(siblings):
            if sibling is node:
                break
        preceding = [child for child in siblings[:i] if isinstance(child, Node) and child.tag in HEADINGS | {"caption"}]
        if preceding:
            return normalized(plain(preceding[-1], 150))
        node = node.parent
    return ""


def document_base(doc, url):
    return (display_url(url, doc.base) or url) if doc.base else url


def page_links(doc, url, root, scope, depth):
    baseline = scope.baseline
    base = document_base(doc, url)
    actions = {url_key(link) for href in doc.form_actions if (link := target_url(base, href))}
    for anchor in doc.anchors:
        label = normalize_space(plain(anchor, 500)) or normalize_space(
            anchor.attrs.get("aria-label") or anchor.attrs.get("title", "")
        )
        href = anchor.attrs["href"].strip()
        if not href or href.startswith("#"):
            continue
        child = target_url(base, href)
        if not child or url_key(child) in actions:
            continue
        if scope.home and page_key(child) == page_key(scope.home):
            continue
        path = unquote(urlsplit(child).path)
        name = normalized(label)
        hint = f"{name} {path}"
        if (AUDIENCE_MISMATCH.search(hint) or IRRELEVANT_LINK.search(hint) or REPORT.search(hint)
                or FORM_LINK.search(hint) or OFF_TOPIC_PATH.search(path)):
            continue
        context = anchor_context(anchor)
        heading = nearby_heading(anchor) if dated_context(context) or EVENT_PATH.search(path) else ""
        if heading and dated_context(heading) and heading not in context:
            context = normalize_space(f"{heading} {context}")
        if not scope.permitted(child, root, name, context):
            continue
        dates, local_dates = explicit_dates(name, baseline), explicit_dates(context, baseline)
        if old_text(name, baseline) or old_text(context, baseline):
            continue
        if (dates and max(dates) < baseline) or (local_dates and max(local_dates) < baseline):
            continue
        if context and REPORT.search(context) and not (dates and max(dates) >= baseline):
            continue
        dated = dated_context(name)
        event = event_context(name)
        programme = bool(PROGRAM_LINK.search(name) or PROGRAM.search(name))
        if OFF_TOPIC.search(name) and not (dated and (event or programme)):
            continue
        event_path = bool(EVENT_PATH.search(path))
        leaf = "/" + path.rstrip("/").rsplit("/", 1)[-1]
        relevant_leaf = bool(EVENT_PATH.search(leaf) or SCHEDULE.search(leaf))
        dated_card = dated_context(context) and (
            event_context(context) or event_context(heading) or event_context(doc.title)
        )
        detail = not name or bool(DETAIL.fullmatch(name))
        local_detail = detail and (dated_card or (event_context(context) and len(context) > len(name)))
        generic_programme = bool(re.fullmatch(r"(?:当日の)?(?:プログラム|メニュー|流れ)", name))
        program_path = bool(re.search(r"/programs?(?:[/_.-]|$)", path, re.I)) and (
            event_path or (generic_programme and event_context(doc.title)) or event_context(context)
        )
        dated_label = dated and (event or event_path or programme)
        score = (10 * event + 11 * programme + 7 * relevant_leaf + 4 * program_path
                 + 8 * dated_label + 12 * (detail and dated_card) + 4 * local_detail)
        if not (event or programme or relevant_leaf or program_path or local_detail or dated_label):
            continue
        if any(day >= baseline for day in dates or local_dates):
            score += 5
        yield {"url": child, "role": "linked", "linked_from": url, "link_text": label,
               "link_context": context, "depth": depth + 1, "root": root, "score": score}


def is_strong(doc, baseline):
    main = next(descendants(doc.root, {"main"}), doc.root)
    nearby = deque(maxlen=4)
    for raw in text_lines(main, ""):
        if raw.startswith(CHROME_PREFIX):
            continue
        line = normalized(re.sub(r"<[^>]*>", "", raw))
        days = explicit_dates(line, baseline)
        if (dated_context(line) and (not days or max(days) >= baseline)
                and not REPORT.search(line) and not re.search(r"更新日|投稿日|掲載日", line)):
            if event_context(" ".join([*nearby, line])) or event_context(doc.title):
                return True
        nearby.append(line)
    return False


def build_home_index(directory):
    index = defaultdict(dict)
    for school in directory:
        value = school.get("official_homepage")
        if value and (url := target_url(value, value)):
            address = normalized(school.get("address") or "")
            area = re.match(r"(?:東京都|北海道|大阪府|京都府|.{2,3}県)((?:[^市区町村]|市川|四日市){1,9})[市区町村]", address)
            index[domain(url)][school["code"]] = (
                school_prefix(url), normalized(school["name"]), area[1] if area else "",
            )
    return index
