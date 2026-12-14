"""Build and read the small school-name index used by the trial verifier."""

from collections import defaultdict
import re
import unicodedata


TYPE_SUFFIXES = (
    "高等専門学校", "中等教育学校", "高等学校", "専門学校", "専修学校",
    "短期大学", "大学校", "小学校", "中学校", "高校", "高専", "大学",
)
PREFECTURE_PREFIX = re.compile(r"^(?:北海道|東京都|京都府|大阪府|[一-龯]{2,3}県)")
ESTABLISHER_PREFIX = re.compile(r"^(?:国立|公立|私立|[一-龯]{0,8}(?:都|道|府|県|市|町|村))立")


def compact(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


def short_forms(name, prefecture=""):
    """Return only useful four-or-more-character name stems."""
    value = compact(name)
    prefecture = compact(prefecture)
    candidates = [value]
    if prefecture and value.startswith(prefecture):
        candidates.append(value[len(prefecture):])
    candidates.append(PREFECTURE_PREFIX.sub("", value))
    candidates.extend(ESTABLISHER_PREFIX.sub("", item) for item in tuple(candidates))
    stems = set()
    for candidate in candidates:
        candidate = re.sub(r"^学校法人", "", candidate)
        candidate = PREFECTURE_PREFIX.sub("", candidate)
        candidate = re.sub(r"^立", "", candidate)
        candidate = ESTABLISHER_PREFIX.sub("", candidate)
        for suffix in TYPE_SUFFIXES:
            if candidate.endswith(suffix):
                candidate = candidate[:-len(suffix)]
                break
        if len(candidate) >= 4:
            stems.add(candidate)
    return tuple(sorted(stems))


def build_index(registry):
    aliases = defaultdict(list)
    for school in registry:
        for alias in short_forms(school["name"], school.get("prefecture", "")):
            aliases[alias].append(school["code"])
    return {alias: sorted(codes) for alias, codes in sorted(aliases.items())}
