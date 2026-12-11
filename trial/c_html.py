"""Compact the captured HTML in memory for method C."""

from bisect import bisect_left
from html import escape
from html.parser import HTMLParser
import re

from collector.reviewed_dates import date_references, normalized

TAGS = frozenset("""
head title body header main article section nav aside footer div p blockquote pre code
h1 h2 h3 h4 h5 h6 ul ol li dl dt dd table caption thead tbody tfoot tr th td
a span strong em b i u small sub sup time mark figure figcaption details summary
form fieldset legend label select optgroup option button address
""".split())
SKIP = {"script", "style", "svg"}
BASE64 = re.compile(r"data:[^,\s]{0,160};base64,[A-Za-z0-9+/=_-]+|[A-Za-z0-9+/_-]{128,}={0,2}", re.I)
YEAR = re.compile(r"(?<!\d)20\d{2}(?!\d)|令和\s*[元1-9]|(?<!\w)R\s*[1-9]")
BLOCKS = frozenset("title h1 h2 h3 h4 h5 h6 p li dt dd th td caption option div".split())
IMPLIED_END = {
    "p": ({"p"}, {"div", "section", "article"}),
    "li": ({"li"}, {"ul", "ol"}),
    "dt": ({"dt", "dd"}, {"dl"}), "dd": ({"dt", "dd"}, {"dl"}),
    "tr": ({"tr"}, {"table", "thead", "tbody", "tfoot"}),
    "td": ({"td", "th"}, {"tr"}), "th": ({"td", "th"}, {"tr"}),
    "option": ({"option"}, {"select", "optgroup"}),
    "optgroup": ({"optgroup", "option"}, {"select"}),
}


class CompactHTML(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.hidden = []
        self.parts = []
        self.serial = 0
        self.pending_break = None
        self.space = False
        for chunk in source:
            self.feed(chunk)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.hidden.append(tag)
        if self.hidden:
            return
        if tag == "img":
            if alt := dict(attrs).get("alt"):
                self.push("img-alt")
                self.handle_data(alt)
                self.stack.pop()
        elif tag == "br":
            if self.parts and self.parts[-1][0][:len(self.stack)] == tuple(self.stack):
                self.pending_break = tuple(self.stack)
        elif tag in TAGS:
            if tag in IMPLIED_END:
                ends, boundaries = IMPLIED_END[tag]
                for i in range(len(self.stack) - 1, -1, -1):
                    parent = self.stack[i][0]
                    if parent in ends:
                        del self.stack[i:]
                        if tag != "optgroup" or parent == "optgroup":
                            break
                    elif parent in boundaries:
                        break
            self.push(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag in TAGS or tag in SKIP:
            self.handle_endtag(tag)

    def push(self, tag):
        self.serial += 1
        self.stack.append((tag, self.serial))

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, text):
        if self.hidden:
            return
        original = BASE64.sub("", text)
        text = " ".join(original.split())
        if not text:
            self.space = self.space or bool(self.parts)
            return
        path = tuple(self.stack)
        if self.pending_break is not None:
            if self.pending_break == path[:len(self.pending_break)]:
                self.parts.append((self.pending_break, None))
            self.pending_break = None
        if (self.space or original[:1].isspace()) and self.parts and self.parts[-1][1] is not None:
            text = " " + text
        self.space = original[-1:].isspace()
        # Bound the individual fragments so a giant paragraph can be trimmed in pieces.
        for start in range(0, len(text), 512):
            self.parts.append((path, text[start:start + 512]))

    def render(self, indices=None):
        output = []
        previous = ()
        indices = range(len(self.parts)) if indices is None else sorted(indices)
        for i in indices:
            path, text = self.parts[i]
            if text is None and (not output or output[-1] == "<br>"):
                continue
            common = 0
            for a, b in zip(previous, path):
                if a != b:
                    break
                common += 1
            output.extend(f"</{tag}>" for tag, _ in reversed(previous[common:]))
            output.extend(f"<{tag}>" for tag, _ in path[common:])
            output.append("<br>" if text is None else escape(text, quote=False))
            previous = path
        output.extend(f"</{tag}>" for tag, _ in reversed(previous))
        return "".join(output)

    def nearest_dates(self):
        """Rank fragments by proximity to visible date or year evidence."""
        groups = {}
        for i, (path, text) in enumerate(self.parts):
            if text is None:
                continue
            block = next((node for node in reversed(path) if node[0] in BLOCKS), None)
            groups.setdefault(block or i, []).append(i)
        anchors = []
        for group in groups.values():
            for offset, i in enumerate(group):
                text = self.parts[i][1]
                if offset + 1 < len(group):
                    text += self.parts[group[offset + 1]][1][:24]
                value = normalized(text)
                if YEAR.search(value) or next(date_references(value, allow_day_only=True), None):
                    anchors.append(i)
        anchors.sort()

        def distance(i):
            if not anchors:
                return i
            right = bisect_left(anchors, i)
            return min(abs(i - anchor) for anchor in anchors[max(0, right - 1):right + 1])

        return sorted(range(len(self.parts)), key=lambda i: (distance(i), i))

    def fit(self, count, limit):
        html = self.render()
        original_chars = len(html)
        tokens = count(html)
        if tokens <= limit:
            return html, original_chars, tokens

        order = self.nearest_dates()
        html, tokens = "", count("")
        low, high = 1, len(order) - 1
        while low <= high:
            size = (low + high) // 2
            candidate = self.render(order[:size])
            used = count(candidate)
            if used <= limit:
                html, tokens = candidate, used
                low = size + 1
            else:
                high = size - 1
        return html, original_chars, tokens
