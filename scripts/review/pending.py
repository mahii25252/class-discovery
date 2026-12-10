#!/usr/bin/env python3
"""List long excerpts and audience candidates that still need review."""

import argparse
import hashlib
import json
import re

from collector.event_details import MAX_PUBLIC_TEXT
from collector.registry import read_json
from scripts.import_reviewed_sessions import load_labels
from scripts.review.workspace import work_path

AUDIENCE_FIELDS = ("name", "audience", "evidence")
CANDIDATE = re.compile(
    r"留学生|留学希望|外国(?:人|籍)|日本語(?:学校|学科|教育|コース)|国際学生|[Ii]nternational [Ss]tudents|[Ee]xchange [Ss]tudents|"
    r"社会人|大学生(?!活)|短大生|専門(?:学校)?生|学生限定|既卒|卒業者|大卒|短大卒|"
    r"編入|転入|転校|再(?:進学|入学)|リカレント|リスキリング|キャリアアップ|"
    r"職業訓練|委託訓練|求職|離職|職業能力開発|ハローワーク|"
    r"大学院|修士|博士|高卒|専攻科|別科|研究科|学士|助産|認定看護|"
    r"小学生|小[1-6１-６]|小学[1-6１-６]|小中学生|小学校(?:向け|対象)|未就学|児童向け|キッズ|親子|"
    r"在学生(?:向け|対象|限定)|在校生(?:向け|対象|限定)|スクーリング|"
    r"教員(?:向け|対象|限定)|教職員(?:向け|対象|限定)|教諭(?:向け|対象|限定)|先生方|学校関係者|進路指導|教育関係者|"
    r"学習塾|塾(?:関係者|対象|向け)|保護者(?:向け|対象|限定|のみ|説明会)|"
    r"一般向け|公開講座|市民講座|[0-9０-９]歳以上"
)
AUDIENCE_ONLY = re.compile(r"在学生|在校生|在籍者|卒業生|小学校|園児|児童|子[ど供]も|教員|教師|教諭|教職員|先生|教育者|塾|保護者|大人")
JUNIOR = re.compile(r"中学生|中学[1-3１-３]|中[1-3１-３]|中高生|中学校卒業(?:予定|見込)")
JUNIOR_SCOPE = re.compile(r"中学|中[1-3１-３]|中高生|中高(?!年)")
JUNIOR_SCHOOL = ("D1", "D2", "G1")
SENIOR = re.compile(r"高校生|高等学校生|高校[1-3１-３]|高[1-3１-３]|高校全学年")
LIMIT = re.compile(r"のみ|専用|限定|不可|除[くき外]|対象外|別日|参加でき|ご遠慮")


def audience_id(row):
    fields = [row.get(key) for key in ("code", "date", "start", *AUDIENCE_FIELDS)]
    identity = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def audience_candidates(labels, checked):
    seen = set(checked)
    for code, school in sorted(labels.items()):
        for session in school["sessions"]:
            fields = {key: session.get(key) for key in AUDIENCE_FIELDS}
            name, audience, evidence = (value if isinstance(value, str) else "" for value in fields.values())
            junior_school = code.startswith(JUNIOR_SCHOOL)
            target = JUNIOR if junior_school else SENIOR
            explicit_target = target.search(audience) and not LIMIT.search(audience)
            other_audience = CANDIDATE.search(audience) or AUDIENCE_ONLY.search(audience)
            review_audience = other_audience and not explicit_target
            if not (CANDIDATE.search(name) or CANDIDATE.search(evidence) or review_audience or
                    (not junior_school and JUNIOR_SCOPE.search(" ".join((name, audience, evidence))))):
                continue
            row = {"code": code, "school": school.get("name"), "date": session.get("date"),
                   "start": session.get("start"), **fields}
            fingerprint = audience_id(row)
            if fingerprint not in seen:
                seen.add(fingerprint)
                yield {"id": fingerprint, **row}


def pending_names(labels, names):
    pending = {}
    for school in labels.values():
        for session in school["sessions"]:
            for field in ("activities", "benefits"):
                details = session.get(field)
                if not isinstance(details, list):
                    continue
                for detail in details:
                    original = detail.get("text") if isinstance(detail, dict) else None
                    if isinstance(original, str) and len(original) > MAX_PUBLIC_TEXT and original not in names:
                        pending.setdefault(original, {
                            "text": original, "field": field, "school": school.get("name"),
                            "session": session.get("name"),
                        })
    return list(pending.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=work_path, required=True)
    args = parser.parse_args()
    folder = args.work_dir / "labels"
    if not folder.is_dir():
        parser.error("作業フォルダーに labels フォルダーが見つかりません")
    names = read_json(args.work_dir / "activity-names.json", {})
    checked = read_json(args.work_dir / "audience-checked.json", [])
    log = []
    labels = load_labels(folder, log)
    errors = {row["file"]: row["error"] for row in log if row["reason"] == "invalid_label_file"}
    data = {"activity_names": pending_names(labels, names),
            "audience": list(audience_candidates(labels, checked)), "label_errors": errors}
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
