"""Approve volunteer field tags supported by the current official event evidence."""

import argparse
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from collector.event_details import supported_tags

JAPAN = ZoneInfo("Asia/Tokyo")


def ranking_periods(created_at):
    day = created_at.astimezone(JAPAN).date()
    monday = day - timedelta(days=day.weekday())
    return [f"day-{day}", f"week-{monday}", "all"]


def review_supported(db, firestore, reference, supported):
    @firestore.transactional
    def review(transaction):
        proposal = reference.get(transaction=transaction).to_dict()
        if not proposal or proposal.get("status") != "pending":
            return "unchanged"

        event_id, field = proposal["eventId"], proposal["field"]
        if field not in supported.get(event_id, ()):
            return "unchanged"

        activity = db.collection("activityDecisions").document(event_id).get(transaction=transaction).to_dict() or {}
        queue_ref = db.collection("reviewQueue").document(f"{event_id}_{field}")
        queue = queue_ref.get(transaction=transaction).to_dict() or {}
        if activity.get("activity") == "absent" or queue.get("incorrect", 0) or queue.get("state") == "needs_correction":
            return "unchanged"

        event_tags = db.collection("approvedEventTags").document(event_id)
        record = event_tags.get(transaction=transaction).to_dict() or {}
        fields = record.get("fields", [])
        decision = "rejected" if field in fields else "approved"
        if decision == "approved":
            transaction.set(event_tags, {"fields": [*fields, field]})
            if queue.get("state") == "open":
                transaction.update(queue_ref, {"state": "verified", "updatedAt": firestore.SERVER_TIMESTAMP})
            alias = sha256(("class-discovery-tag:" + proposal["uid"]).encode()).hexdigest()[:24]
            for period in ranking_periods(proposal["createdAt"]):
                score = db.document("tagRankings", period, "scores", alias)
                transaction.set(score, {"points": firestore.Increment(1)}, merge=True)
        transaction.update(reference, {"status": decision, "reviewedAt": firestore.SERVER_TIMESTAMP})
        return decision

    return review(db.transaction())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--project", required=True)
    args = parser.parse_args()

    from google.cloud import firestore
    from google.cloud.firestore_v1.base_query import FieldFilter

    calendar = json.loads(args.events.read_text(encoding="utf-8"))
    supported = supported_tags(calendar["events"], datetime.now(JAPAN).date())
    if not supported:
        print("公式の体験内容から分野を確認できる開催回がありません。")
        return
    db = firestore.Client(project=args.project)
    decisions = {"approved": 0, "rejected": 0, "unchanged": 0}
    proposals = db.collection("tagProposals")
    pending = proposals.where(filter=FieldFilter("status", "==", "pending")).get()
    for proposal in sorted(pending, key=lambda item: item.get("createdAt")):
        data = proposal.to_dict()
        if data.get("field") in supported.get(data.get("eventId"), ()):
            decision = review_supported(db, firestore, proposal.reference, supported)
            decisions[decision] += 1
    print(f"自動採用 {decisions['approved']}、重複 {decisions['rejected']} 件")


if __name__ == "__main__":
    main()
