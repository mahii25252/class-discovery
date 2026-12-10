"""Assemble the static site and public catalog feeds for GitHub Pages."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from shutil import copyfile, copytree

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_FEEDS = ("index.json", "schools.json", "events.json")
SITE_FILES = (
    "index.html", "style.css", "cards.js", "app.js", "schedule.js", "community.js", "review.js", "moderation.js", "notes.js",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repository", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", args.repository):
        parser.error("--repository には owner/repository を指定してください")
    if args.output.exists() and any(args.output.iterdir()):
        parser.error("--output には空のディレクトリを指定してください")

    for filename in PUBLIC_FEEDS:
        with (args.catalog / filename).open(encoding="utf-8") as source:
            json.load(source)

    data = args.output / "data"
    data.mkdir(parents=True)
    for filename in SITE_FILES:
        copyfile(ROOT / "site" / filename, args.output / filename)
    copytree(ROOT / "site" / "assets", args.output / "assets")
    for filename in PUBLIC_FEEDS:
        copyfile(args.catalog / filename, data / filename)
    deployment_config = {"repository": args.repository}
    config_file = ROOT / "site" / "community-config.json"
    firebase = os.environ.get("CLASS_DISCOVERY_FIREBASE_CONFIG")
    if firebase is None and config_file.is_file():
        firebase = config_file.read_text(encoding="utf-8")
    if firebase:
        config = json.loads(firebase)
        if not isinstance(config, dict) or not all(
            isinstance(config.get(key), str) and config[key].strip()
            for key in ("apiKey", "authDomain", "projectId", "appId")
        ):
            parser.error("Firebase ウェブアプリの公開設定が正しくありません")
        deployment_config["firebase"] = {
            key: config[key] for key in ("apiKey", "authDomain", "projectId", "appId")
        }
    deployment = json.dumps(deployment_config)
    (args.output / "deployment.js").write_text(
        f"window.schoolSiteConfig = Object.freeze({deployment});\n", encoding="utf-8",
    )
    # A changed file gets a new URL, so a cached script never runs against a newer page.
    index = args.output / "index.html"
    index.write_text(re.sub(
        r'(?<==")\./([a-z]+\.(?:js|css))(?=")',
        lambda match: f"./{match[1]}?v={sha256((args.output / match[1]).read_bytes()).hexdigest()[:10]}",
        index.read_text(encoding="utf-8"),
    ), encoding="utf-8")
    (args.output / ".nojekyll").touch()


if __name__ == "__main__":
    main()
