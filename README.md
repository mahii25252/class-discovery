# 授業からえらぶ

体験授業から学校を探し、全国のオープンキャンパスの開催日・申込期限・公式案内を確認するサイトです。掲載申請は公開 GitHub Issue で受け付けます。

## オープンキャンパスの日次収集

文科省の学校コードCSVから、高校・中等教育学校・大学・短大・高専・専修学校の学校名簿を取り込む。専修学校の分類には専門課程以外も含まれる。行事の収集先は `school-sources.json` の学校コードに対応させる。URLが未登録の学校も名簿に載り、収集状況は `source_needed` になる。文科省が新版を公表したら `collector/registry.py` のCSV URLと基準日を更新する。

[文部科学省の学校コード一覧](https://www.mext.go.jp/b_menu/toukei/mext_01087.html)

### 確認・実行

Python 3.10以降で動作する。収集処理の追加ライブラリは不要。

```sh
python3 -m unittest discover -s tests -v
python3 -m collector --data-dir /tmp/school-catalog --roster-only
```

実際に収集するときは実行環境の `SARASHINA_API_KEY` にキーを設定する。学校を指定すると、その学校のデータを更新できる。

```sh
python3 -m collector --data-dir /tmp/school-catalog --school H133310000168
```

GitHub Actionsで動かすときはリポジトリの Actions secrets に `SARASHINA_API_KEY` を登録する。`Update catalog and publish Pages` の定期実行は2時間ごとに12組のうち1組を確認する。各校の組番号は学校コードで決まる。手動実行では組の指定、名簿のみ更新、名簿の再取得、失敗校のみ再試行を選べる。途中で時間上限に近づいた場合は処理済みの結果を保存し、次の同じ組で未処理の学校から確認する。

手動で `all_shards` と `sarashina_recheck` を指定すると、登録済みの開催案内と過去に確認した同一校公式サイトの開催案内を再照合する。開催候補のある学校は以前の抽出結果を使い回さず Sarashina で選別する。同じ再調査IDを指定すると未処理の学校から続けられ、疎通や API 制限で中断した場合も完了済みの学校は保存する。

結果は `catalog-data` ブランチに保存する。GitHub Actions は同じ実行で `site/` の画面と `schools.json`（学校と確認状況）、`events.json`（開催回）、`index.json`（件数と出典）をまとめて GitHub Pages に公開する。`registry.json` と `state/` は次回更新に使う。

### GitHub Pagesと掲載申請

公開設定は **Settings → Pages → Source → GitHub Actions**。定期実行と手動実行は **Update catalog and publish Pages**。main への画面・収集設定の変更は、保存済みの日程と最新の学校一覧を使って再公開する。Sarashina のキーを利用できない場合や API が 403 を返した場合は、公式案内で行事名と日付の対応を確認できる回を抽出する。申込フォームを確認できなかった回は、受付中と断定せず公式案内に誘導する。読めない資料については、直前までに確認した情報を保つ。

GitHub Actions での Sarashina API 呼び出しはVPN Gate の `public-vpn-102.opengw.net` を優先し、中継接続に失敗した場合は公開一覧とDNSが一致する同系列の日本の中継を使う。Sarashina が 403 を返した場合は中継を切り替えず、公式資料から取得する。VPN の経路は専用インターフェースに束縛した API の HTTPS ソケットに限る。学校サイト、Git 操作、Pages 配信は通常の通信経路を使う。利用できる中継がない場合は公式案内からの抽出を使う。手動実行の `vpn_probe` で、認証付き API 呼び出しを一度確認できる。

公開済みの日程は「開催日程」と「授業を探す」に表示する。学校種・分野で絞り込める。公式案内で開催回や対象条件を確認できた体験内容・参加特典には出典を添える。授業一覧ではカードを開くと学校名と公式案内が表示される。

学校検索で該当校を選択するか、掲載リクエストに学校名を入力する。フォームから公開 GitHub Issue の下書きが開き、GitHub で送信すると、学校名・所在地・学校コードを照合し、確認済み学校サイトや公的リンク集から候補を探して Issue に返信する。学校名・都道府県・学校コードをもとに公式サイトを確認し、掲載する学校は `school-homepages.json` に登録する。開催日程の公開ページを確認できた学校は `school-sources.json` にも登録すると、定期収集の対象になる。全国調査で確認した追加の案内は `catalog-data` の `school-research.json` に記録し、明確な日程を公式本文から更新する。

ローカル用の公開ファイルは、収集後に次のコマンドで生成できる。

```sh
python3 scripts/build_pages.py --catalog /tmp/school-catalog --output /tmp/class-discovery-pages --repository mahii25252/class-discovery
```

### 情報の扱い

- 公式のHTML案内と、日付をドロップダウンで選ぶ公開フォームに対応する。フォームの送信は行わない。学校別に `calendar` と `form` を登録し、都度変わる関連記事は補助資料として `optional` を指定できる。読み取りに失敗した必須資料は、前回データを確認待ちにする。
- 日付・時刻・会場を根拠と照合し、受付可能なフォームの選択肢や公式の受付表記を反映する。開催日とは別に申込枠ごとの期限を保存する。フォームと案内が食い違う回は `needs_review`。日付または受付状況を特定できない資料や、一般的な申込リンクだけが載るページは、それを根拠に受付中とはしない。
- 取得内容の差分がある学校の開催候補をSarashinaで整理する。モデルへ送るのは公開行事の短い根拠と日付・時刻・受付情報。HTML全文、入力された個人情報、検索結果のセッション付きURLは保存・送信しない。
- 収集に失敗した学校は直近の確認済みデータと確認日時を維持する。失敗または確認から36時間超の開催回を `stale` として表示できる。公開ファイルからは過去の開催回が外れる。
- PDFや画像のみで告知された日程、ログインが必要な申込先は、日次収集の範囲外。開催案内URLを登録した学校から日次収集に加わる。

### 公式サイトと開催案内URLを探す

公的機関・学校団体が公開するリンク集から、学校名を文科省の名簿と照合して公式サイトを探す。学校公式サイトのリンクをたどり、日付を読み取れる開催案内を候補にする。告知の単発記事や申込専用ページは確認用に残る場合がある。候補を見直してから `school-sources.json` に登録する。

```sh
python3 -m collector.discovery \
  --roster /tmp/school-catalog/registry.json \
  --homepages school-homepages.json \
  --prefecture 33 --max-pages 6 \
  --exclude-registered school-sources.json \
  --report /tmp/school-url-discovery.json
```

`school-homepages.json` には学校コード、学校サイトURL、照合元を保存する。`--reuse-homepages` を指定すると、保存した公式サイト一覧を使って案内だけを探す。`--prefecture` は複数回指定できる。レポートの `verified` は案内ページを取得し日付を読めたことを示す。現在受付中かは、日次収集側で確認する。

全国を再探索する場合は GitHub Actions の `Discover school event sources nationwide` を手動実行する。名簿全体を対象に、学校サイトのリンク、以前の開催案内URL、公開サイトマップを確認する。公式サイト未確認の学校は公的機関・学校団体の一覧と再照合する。案内が見つからない学校、接続できない学校、読める案内に今後の候補がない学校はそれぞれ集計する。

集計と学校別の結果は、実行の成果物と `catalog-data` の `school-source-sweep.json` に保存する。新たに確認した案内URLは `school-research.json` に記録し、Sarashinaの全国再調査の入力に加える。

### 全国の公式ホームページを補完する

`collector.homepage_registry` は全国名簿にある現行の学校だけを対象にする。既存の対応関係を優先し、同名の学校が複数ある場合は都道府県と所在地も確認する。 `.ed.jp`、`.ac.jp`、行政ドメイン、その他を記録する。専修学校が独自ドメインや設置法人のサイトを使う場合もある。

Sarashinaに外部検索をつなぎ、都道府県ごとの学校リンク集を探す。検索結果を都道府県コード・ページ名・公開URLから成るJSONとして渡すと、文科省や都道府県・教育委員会・学校団体の一覧を読み、未確認の学校を次の検索対象として書き出す。学校名が一致する公式リンクだけを記録する。

```sh
python3 -m collector.homepage_registry \
  --roster /tmp/school-catalog/registry.json \
  --homepages school-homepages.json \
  --manabi-homepages school-homepages-manabi.json \
  --queue /tmp/school-homepage-pending.json
```

`--directory-hits` に Sarashina が検索したリンク集の候補を渡せる。`--manabi-input` は Manabi Map の公開 API の学校一覧を取り込むオプション。候補サイトには公開一覧から得たURLを記録する。学校本体の最新案内や開催日程は別工程で確認する。

`school-homepages-manabi.json` は公開データをもとに、都道府県・学校名・所在地を照合して作成したURL一覧。既存の `school-homepages.json` とは別ファイルで管理し、サイト向けJSONを生成するときに合わせて参照する。

出典: Manabi Map（まなびマップ） https://high-school.manabi-map.app （CC BY-SA 4.0）

[公開データの収録条件](https://high-school.manabi-map.app/data/) · [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)

公開検索の結果が手元にある場合は `collector.homepage_selection` が候補の選択をSarashinaに依頼する。入力は `[{"code":"学校コード","hits":[{"title":"公開ページ名","url":"https://example.ac.jp/"}]}]` の形。現在のSarashina APIは検索結果を外から受け取るため、検索を接続せずに使うときは学校団体などの公開リンク集を入力にする。このコマンド自体はWeb検索を実行しない。

```sh
python3 -m collector.homepage_selection \
  --roster /tmp/school-catalog/registry.json \
  --searched /tmp/school-search-results.json \
  --homepages school-homepages.json \
  --manabi-homepages school-homepages-manabi.json \
  --queue /tmp/school-homepage-pending.json
```

## ボランティアの分野タグとランキング

開催回のカードから固定の分野タグを提案できます。Google ログインが必要です。採用されると、同じ開催回・同じ分野につき最初の採用に1ポイントが入り、分野フィルターに掲載されます。表示期間は日本時間の今日・月曜始まりの今週・累計です。採用済みのポイントは提案した日で集計されます。ランキングには自動生成の参加者名とポイントが表示されます。

### GitHub Pages で有効にする

1. Firebase の Spark プランでプロジェクトを用意し、ウェブアプリを登録します。Authentication の Google プロバイダーを有効にし、承認済みドメインに `mahii25252.github.io` を追加します。
2. Cloud Firestore の既定のデータベースを作成し、`firebase deploy --only firestore:rules --project <project-id>` でルールを公開します。Firebase コンソールの Firestore ルール画面に [firestore.rules](firestore.rules) を設定しても同じです。
3. `site/community-config.json` にウェブアプリの公開設定を登録します。必要な公開フィールドは `apiKey`、`authDomain`、`projectId`、`appId` です。main への反映後、GitHub Pages が更新されると有効になります。
4. 管理者の Google アカウントでサイトにログインしたあと、Firebase Authentication で UID を確認します。Firestore に `tagModerators/<UID>` ドキュメントを作成します。フィールドは任意です。再度ログインすると「管理者の審査」がメニューとランキングから開けます。

Firebase 未設定の間は既存の分野フィルターが使えます。設定後は、採用されたボランティアのタグを分野フィルターに使用します。

### 公式の体験内容と一致する提案を自動承認する

管理者の審査ページを開くか、提案を再読み込みすると、公開カタログにある開催回ごとの公式引用で分野を確認できたタグを自動採用します。反対票や要修正の記録がある提案は個別確認に残ります。中止・終了済み・情報が古い回や、学校名・イベント名にしか根拠がない分野は自動採用の対象外です。集計とタグ掲載は手動承認と同じデータに書き込みます。

管理者のログインなしで定期実行する場合は、`Auto-approve volunteer field tags` を GitHub Actions で使えます。Google Cloud の Workload Identity Federation に必要な権限を付与し、OIDC プロバイダーの条件を当リポジトリの数値 ID、main、`.github/workflows/approve-event-tags.yml` に限定します。リポジトリ変数 `TAG_REVIEW_WIF_PROVIDER`、`TAG_REVIEW_SERVICE_ACCOUNT`、`TAG_REVIEW_FIREBASE_PROJECT` の設定後、毎時または手動で実行できます。

### 過去の開催案内

公式情報から収集済みの日程は、日本時間で日付を過ぎてから最長365日間、過去の案内として表示します。表示するのは当時の開催案内です。申し込みリンクは終了した日程に出しません。

体験内容は、日程一覧の該当箇所と、そこからリンクされている同じ学校の公式案内を読みます。個別ページは日付と開始時刻が一致する回に使い、時刻で区別できない複数の回には共通の内容を割り当てません。

開催日、開催時刻、当日の受付、申込フォームにある時刻、申込日程は案内での役割に沿って表示します。明記されている時刻だけを表示し、申込フォームの選択肢は開催日ごとに読み取ります。複数回をまとめた公式ページでは、日付ごとの見出しや表の列を使い、開催日・申込開始・申込期限・体験内容を同じ回に結び付けます。受付開始だけが確認できた場合や、定員に達し次第終了する場合もその条件を表示します。

## 掲載情報と分野タグをみんなで確認する

「授業を探す」の開催回カードから「正しい情報か確認」を開き、公式案内を埋め込みまたは別タブで表示できます。タグ提案は「情報を確認」に並びます。Google アカウントで各確認に1票投じられ、投票者の識別子は本人だけが読めます。自分のタグ案には投票できません。確認票は審査の参考にし、管理者は掲載情報の確認結果やタグの採用・見送りを記録します。

既存の定期収集で、確認待ちの公開情報を最大5件ずつ個別に Sarashina に渡します。AI は当日の公式本文と見比べ、根拠、不一致の可能性、資料不足を参考判定として表示します。AIには公開された確認対象と公式本文を渡します。

開催回の「正しい情報か確認」から、体験内容が載った公式URLか、公開されている公式本文の引用（280文字以内）を審査に出せます。投稿者の同意後、出典のURL・本文と投票の集計が「情報を確認」に表示されます。投票者や投稿者のアカウント識別子は公開されません。AIは、URLの学校と対象開催回が一致するか、引用が本文にあるかを照合し、最終判断は管理者が行います。

### 体験授業の有無と貢献ポイント

開催回に「体験授業あり」「体験授業なし」「公式案内では確認できない」の判定を、公式URLまたは引用付きで提案できます。「なし」は説明会のみと明記されている場合などに使います。記載自体がない場合は「公式案内では確認できない」です。採用した判定は開催回の表示に反映され、収集時の体験内容が誤っていた場合も訂正できます。

管理者の審査ページでは、個別判断が必要な提案を上に表示します。開催日・開始時刻・提案内容が公式の根拠と一致し、反対票、ほかの提案、既存の確定判定がない体験授業の提案は、確認してから複数まとめて承認できます。一括承認時にも、投票と既存の判定を読み直します。

「体験授業なし」の開催回では、Google ログイン後に「AIに体験授業の再確認を依頼」を送れます。未確認の開催回は、本人が公式URLか引用を投稿すると依頼できます。各アカウントで直近60秒に5回までです。引用は申告として公式資料と区別し、同じ開催回で確認できた公式の根拠だけを結果に掲載します。次回以降の定期収集で参考判定を表示します。

採用された「あり・なし」の判定は2ポイント、採用された分野タグは1ポイントです。投票と「公式案内では確認できない」の報告は0ポイントです。同じ提案の再承認でポイントを重複加算しません。貢献の集計日は提案日です。

## 見学メモと公開する感想

「この端末」はブラウザーに保存します。「自分だけのクラウド」は Google ログインした利用者の UID ごとに Cloud Firestore に保存し、アプリからは本人だけが閲覧・変更できます。サイトの審査担当者も下書きにはアクセスできません。Firebase プロジェクトで Firestore のデータを読む IAM 権限を持つ運用者は、管理機能からアクセスできます。

開催回の「公開する感想を書く」では、本人が公開欄に入力して同意した本文を独立した公開データとして保存します。公開するのは感想と開催回の情報です。下書きや Google アカウントの情報は公開データに含みません。公開した感想は「公開した感想を管理」から取り消せます。
