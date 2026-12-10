"""Extract searchable evidence from official HTML without running scripts."""

from html import unescape
import re
from urllib.parse import unquote

from .reviewed_dates import normalized
from .sources import BLOCKS, SKIP, PublicHTML

ESCAPE = re.compile(r'\\(?:[\\/"nrt]|u([0-9a-fA-F]{4})(?:\\u([0-9a-fA-F]{4}))?)')
ESCAPED_CHARACTERS = {r"\/": "/", r'\"': '"', r"\n": "\n", r"\r": "\r", r"\t": "\t"}
DATE_CUE = re.compile(r"[0-9０-９]\s*[月./．／－-]\s*[0-9０-９]")
DATE_QUERY = re.compile(r"[?&](?:[a-z_]*date|[a-z_]*day|ymd)=", re.I)
PROSE_BOUNDARY = (BLOCKS | SKIP | {"td", "th", "option"}) - {"br"}


def decode_escapes(text):
    def decode(match):
        first, second = match.groups()
        if first is None:
            return ESCAPED_CHARACTERS.get(match[0], match[0])
        parts = [int(first, 16)]
        if second:
            parts.append(int(second, 16))
        return b"".join(part.to_bytes(2, "little") for part in parts).decode("utf-16-le", "surrogatepass")

    return ESCAPE.sub(decode, text)


def quote_key(text):
    return "".join(normalized(text).split())


class ReviewedHTML(PublicHTML):
    def __init__(self, select_name=None):
        super().__init__(select_name)
        self.evidence_fragments = []
        self.hidden_dates = set()
        self.comments = []
        self.prose_parts = []

    def finish_prose(self):
        if self.prose_parts:
            self.evidence_fragments.append(" ".join(self.prose_parts))
            self.prose_parts.clear()

    def close(self):
        super().close()
        self.finish_prose()

    def handle_comment(self, value):
        self.comments.append(value)

    def flush(self):
        if self.parts:
            self.evidence_fragments.append(" ".join(self.parts))
        super().flush()

    def handle_data(self, value):
        if self.skip and self.skip[-1] == "script":
            self.evidence_fragments.append(value)
            decoded = unescape(decode_escapes(value))
            if decoded != value:
                self.evidence_fragments.append(decoded)
            if DATE_CUE.search(decoded):
                self.hidden_dates.add(decoded)
        elif not self.skip and value.strip():
            self.prose_parts.append(value)
        super().handle_data(value)

    def handle_starttag(self, tag, attributes):
        if not self.skip:
            if tag in PROSE_BOUNDARY:
                self.finish_prose()
            for key, value in attributes:
                if not value:
                    continue
                self.evidence_fragments.extend((value, f'{key}="{value}"', f"{key}='{value}'"))
                decoded = decode_escapes(unquote(value))
                if decoded != value:
                    self.evidence_fragments.extend((decoded, f'{key}="{decoded}"'))
                if (key in {"value", "datetime"} or key.startswith("data-") or DATE_QUERY.search(decoded)
                    ) and DATE_CUE.search(decoded):
                    self.hidden_dates.add(decoded)
            if attributes:
                self.evidence_fragments.append(self.get_starttag_text())
        super().handle_starttag(tag, attributes)

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if not self.skip and tag in PROSE_BOUNDARY:
            self.finish_prose()

    def searchable_html(self):
        # Keep unrelated attributes, blocks and scripts apart during substring checks.
        return "\0".join(map(quote_key, (*self.evidence_fragments, *self.options)))
