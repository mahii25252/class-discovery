"""Opt-in conversion of model decisions to the existing addition shape."""

from ..event_records import short_hash

MODEL_PUBLICATION_ENABLED = False


def model_additions(school, decisions, checked_at, *, enabled=MODEL_PUBLICATION_ENABLED):
    if not enabled:
        return []
    additions = []
    for item in decisions:
        if item.get("decision") != "accepted" or not item.get("name"):
            continue
        url, day = item.get("url"), item.get("date")
        if not isinstance(url, str) or not isinstance(day, str):
            continue
        additions.append({
            "id": short_hash(["model", school["code"], url, day])[:20],
            "school_code": school["code"], "date": day,
            "time": item.get("start"), "venue": None, "title": item["name"][:80],
            "status": "scheduled", "official_url": url, "registration_url": None,
            "source_urls": [url], "application_windows": [], "checked_at": checked_at,
        })
    return additions
