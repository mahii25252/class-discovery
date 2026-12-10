"""Read saved school pages with Codex in resumable batches."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

from collector.registry import read_json, write_json
from collector.reviewed import valid_day
from scripts.review.workspace import positive, work_path

BRIEF = Path(__file__).with_name("brief_review.md")
QUOTA = re.compile(r"usage limit|rate limit reached|quota exceeded", re.I)


def validate_label(label, batch, codes, baseline):
    if label["batch"] != batch or not isinstance(label["schools"], list):
        raise ValueError("バッチ情報が一致しません")
    schools = label["schools"]
    if sorted(school["code"] for school in schools) != sorted(codes):
        raise ValueError("学校コードが一致しません")
    for school in schools:
        if type(school["readable"]) is not bool or not isinstance(school["sessions"], list):
            raise ValueError("学校ごとの結果の形式を確認してください")
        if not school["readable"] and school["sessions"]:
            raise ValueError("読めなかった学校に開催回が含まれています")
        for session in school["sessions"]:
            day = session["date"]
            if not valid_day(day) or day < baseline:
                raise ValueError("基準日以降の開催日を指定してください")


def reviewed_batch(path, batch, codes, baseline):
    try:
        validate_label(read_json(path, {}), batch, codes, baseline)
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def run_batch(work, codex, batch, codes, baseline, timeout, brief):
    label_file = work / "labels" / f"{batch}.json"
    school_lines = []
    with TemporaryDirectory(dir=work, prefix=".batch-") as temp:
        folder = Path(temp)
        pages = folder / "pages"
        pages.mkdir()
        for code in codes:
            source = work / "pages" / code
            destination = pages / code
            destination.mkdir()
            for path in source.iterdir():
                if path.is_file() and (path.suffix == ".html" or path.name in {"school.json", "pages.json", "pages.txt"}):
                    shutil.copyfile(path, destination / path.name)
            school_lines.append(f"- {code} {read_json(source / 'school.json', {})['name']}")
        prompt = (brief.replace("@BATCH@", batch).replace("@COUNT@", str(len(codes)))
                 .replace("@BASELINE@", baseline).replace("@SCHOOLS@", "\n".join(school_lines)))
        output = folder / "result.json"
        log_file = work / "logs" / f"{batch}.log"
        with log_file.open("w", encoding="utf-8") as log:
            try:
                result = subprocess.run(
                    [codex, "-a", "never", "-c", "sandbox_workspace_write.network_access=false",
                     "exec", "-C", str(folder), "--skip-git-repo-check",
                     "--sandbox", "read-only", "--output-last-message", str(output), "-"],
                    input=prompt, text=True, encoding="utf-8", errors="replace",
                    stdout=log, stderr=subprocess.STDOUT, timeout=timeout, check=False,
                )
                if result.returncode:
                    with log_file.open("rb") as recorded:
                        recorded.seek(max(0, log_file.stat().st_size - 4000))
                        tail = recorded.read().decode("utf-8", errors="replace")
                    return "quota" if QUOTA.search(tail) else "failed"
                content = output.read_text(encoding="utf-8").strip()
                if fenced := re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", content, re.S):
                    content = fenced[1]
                label = json.loads(content)
                validate_label(label, batch, codes, baseline)
                write_json(label_file, label)
            except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
                log.write(f"\n結果を保存できませんでした ({type(error).__name__})\n")
                return "failed"
    return "ok"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=work_path, required=True)
    parser.add_argument("--baseline", type=date.fromisoformat, help="Defaults to the capture date setting")
    parser.add_argument("--workers", type=positive, default=3)
    parser.add_argument("--batch-size", type=positive, default=20)
    parser.add_argument("--max-batches", type=positive)
    parser.add_argument("--timeout", type=positive, default=3600, help="Seconds per batch")
    parser.add_argument("--codex", default="codex", help="Codex CLI executable")
    args = parser.parse_args()
    work = args.work_dir
    settings = read_json(work / "capture.json", None)
    if not settings or not (work / "robots-denied.json").is_file():
        parser.error("この作業フォルダーで先に fetch_pages を完了してください")
    baseline = settings["baseline"]
    if args.baseline and args.baseline.isoformat() != baseline:
        parser.error("保存時と同じ基準日を指定してください")
    ready = [code for code in settings["schools"] if
             read_json(work / "pages" / code / "pages.json", {})["review"] == "ready"]
    labels = work / "labels"
    labels.mkdir(exist_ok=True)
    if not ready:
        print("読み直しの対象はありません")
        return
    codex = shutil.which(args.codex)
    if not codex:
        parser.error("Codex CLI を実行できません。--codex で指定できます")
    (work / "logs").mkdir(exist_ok=True)
    plan_file = work / "batches.json"
    plan = {f"r{i // args.batch_size + 1:03}": ready[i:i + args.batch_size]
            for i in range(0, len(ready), args.batch_size)}
    if read_json(plan_file, plan) != plan:
        parser.error("再開には前回と同じ --batch-size を指定してください")
    write_json(plan_file, plan)
    remaining = [(batch, codes) for batch, codes in plan.items()
                 if not reviewed_batch(labels / f"{batch}.json", batch, codes, baseline)]
    selected = remaining[:args.max_batches]
    brief = BRIEF.read_text(encoding="utf-8")
    failed = False
    with ThreadPoolExecutor(max_workers=args.workers) as workers:
        for start in range(0, len(selected), args.workers):
            group = selected[start:start + args.workers]
            results = list(workers.map(
                lambda item: run_batch(work, codex, *item, baseline, args.timeout, brief), group,
            ))
            for (batch, _), status in zip(group, results):
                print(batch, status, flush=True)
            failed |= any(status != "ok" for status in results)
            if "quota" in results:
                break
    if failed:
        raise SystemExit("未完了のバッチがあります。logs を確認し、同じコマンドで再開できます。")


if __name__ == "__main__":
    main()
