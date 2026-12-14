# 開催日程の集め方

```mermaid
flowchart LR
  A[学校と公式案内を探す] --> B[公式ページを読む]
  B --> C[日付・対象・出典を検査する]
  C --> D[開催日程を公開する]
  D --> E[変更や中止を毎日見張る]
  E --> C
```

学校名と所在地は文部科学省の学校コード一覧を使います。案内が分からない学校は公的機関や学校団体のリンク集から探します。日程には公式案内へのリンクを、体験内容や特典にはそれぞれの出典を付けます。[文部科学省の学校コード一覧](https://www.mext.go.jp/b_menu/toukei/mext_01087.html)

## 自動で行うことと、人が行うこと

- **毎日の更新**は GitHub Actions の **Update catalog and publish Pages** が担当します。2時間ごとに12組のうち1組の学校を確認します。登録済みの案内や全国探索で確認した案内から、日程の追加・変更・中止を確認し、GitHub Pages に反映します。取得できなかった場合は、直前の確認済み日程と確認日時を保ち、古い情報であることを表示します。
- **学校を広く探し直す場合**は、担当者が **Discover school event sources nationwide** を実行します。探索結果は `school-source-sweep.json` と `school-research.json` に残ります。
  登録済みの学校トップが別のホストへ移り、移転先で同じ学校と確認できた場合は、登録URLが更新されるまで次回以降も移転先を使います。
- **数か月ごとの読み直し**は担当者が行います。保存した公式ページを Codex で読み、日付・対象・体験内容を照合してから確認済み日程に加えます。

- **新しく増えた日付の判定（観察中）**は、毎日の確認で見つかった未確認日だけを質問キューに記録します。本文は保存せず、別の `model-decisions` ブランチでローカルモデルの判定を蓄積します。現在は公開データに反映しません。

## 掲載の基準

- 高校なら主に中学生、大学・短大・専門学校なら主に高校生が参加できる、日付が決まった学校主催の説明会・体験授業・見学会などを載せます。日時が決まったオンライン開催も対象です。
- 小学生だけ、社会人だけ、留学生だけの回、毎日選べる個別相談や見学の枠、入試日・申込期限・開催報告は除きます。受付時刻と開催時刻は区別し、開始時刻が確認できない回は空欄にします。
- 体験内容や特典は原文で確認し、40字以内の短い名前に出典を付けます。日程は公式HTMLを根拠にします。公式本文で日程が分かる回は、チラシの画像から体験内容を補足する場合があります。過去の案内は最長365日間確認できます。

## 学校サイトの扱い

取得前に `robots.txt` を確認し、取得不可のページは使いません。同じホストでは1秒以上間隔を空け、`Crawl-delay` が指定されていれば従います。投稿フォームの送信やログインは行いません。学校の文章・画像をまとめて転載せず、日程と短い内容を出典付きで案内します。訂正・掲載停止は公開サイトのフッター「学校関係者の方へ」から、公開リポジトリの Issue に学校名と対象ページをお知らせください。

## 保存したページを読み直す

リポジトリのルートで実行します。Python 3.10以降と Codex CLI が必要です。以下の `CATALOG` は `catalog-data` のローカル複製、`WORK` はリポジトリ外の新しい作業フォルダーです。基準日は実施日に合わせます。

```sh
CATALOG=../school-catalog
WORK=../school-review-2027-04
BASELINE=2027-04-01

python3 -m scripts.review.fetch_pages --catalog "$CATALOG" --work-dir "$WORK" \
  --baseline "$BASELINE" --selection published --selection discovered --workers 8
python3 -m scripts.review.run_review --work-dir "$WORK" --workers 3
python3 -m scripts.review.pending --work-dir "$WORK" > "$WORK/pending.json"
```

- 保存時の `--selection` は `published`（開催回を掲載中）、`discovered`（全国探索や掲載申請で案内候補が見つかった学校）、`registered`（案内を登録済み）、`all`（名簿全体）。`--school 学校コード` は繰り返し指定できます。
- 前回の作業フォルダーを保存時に `--previous` で渡すと、前回確認済みで、取得先とHTMLが同じ学校の読み直しを省きます。取得が途中で止まった場合や読み直しが失敗した場合は、同じコマンドで再開できます。取得済みで `incomplete` の学校を再取得するときは、新しい作業フォルダーを使います。
- [体験内容と対象者の確認手順](../scripts/review/brief_finish.md) に沿って `pending.json` を確認します。前回から引き継ぐ場合は、短い名前と対象者の確認記録を新しい作業フォルダーに複製します。

```sh
python3 scripts/import_reviewed_sessions.py --review-dir "$WORK" --baseline "$BASELINE" \
  --report "$WORK/check.json" --output "$WORK/school-reviewed-sessions.json"
python3 -m collector --data-dir "$CATALOG" --roster-only \
  --reviewed-sessions "$WORK/school-reviewed-sessions.json"
```

差分だけ読み直した場合は、変換時に前回の `school-reviewed-sessions.json` を `--previous` で指定します。報告とプレビューを確認してから、新しい確認済みファイルをリポジトリ直下に反映します。HTML・下読み結果・作業ログは作業フォルダーに保管します。

## 困ったときの確認場所

- **日程がない・古い**場合は、公式案内と画面の確認日時、GitHub Actions の学校コード別ログ、`catalog-data` の `state/` を確認します。
- **読み直しで除外された**場合は、`pages/<学校コード>/pages.json` の取得状況、`logs/` の読み取りログ、`check.json` の除外理由を確認します。
- **学校の分野で出てこない**場合は、`school-fields.json` の学校コードと分野IDを確認します。開催回の公式情報に分野がある場合はそちらを使います。承認されたタグも絞り込みに使われます。
