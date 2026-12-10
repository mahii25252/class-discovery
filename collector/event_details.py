"""Short excerpts and field tags based on published event descriptions."""

import re
import unicodedata

MAX_PUBLIC_TEXT = 40
# Keep the existing evidence rules for excerpt selection and automatic approvals.
EVIDENCE_FIELD_TERMS = {
    "it": r"プログラミング|情報処理|情報工学|データサイエンス|ゲーム制作|AI体験|ITエンジニア|Web制作",
    "design": r"デザイン|イラスト|アニメーション|グラフィック|建築|映像制作|デッサン|美術",
    "medical": r"看護|歯科|医療|臨床|薬学|理学療法|作業療法|リハビリ|救急救命|言語聴覚",
    "care": r"福祉|介護|保育|幼児教育|心理|社会福祉|こども学",
    "beauty": r"美容|理容|ヘアメイク|ネイル|エステ|ファッション|ブライダル|メイク体験",
    "food": r"調理|製菓|製パン|栄養|パティシエ|スイーツ|料理|カフェ",
    "engineering": r"工学|機械|ロボット|電気|電子|ものづくり|自動車|整備|土木|ドローン",
    "business": r"ビジネス|経営|経済|会計|簿記|観光|ホテル|公務員|マーケティング",
    "humanities": r"文学|歴史|外国語|英語|国際学|教育学|法学|社会学|人文学",
    "sports": r"スポーツ|トレーナー|フィットネス|体育|トレーニング",
    "nature": r"動物|ペット|農業|農学|畜産|植物|水族館|トリマー|獣医|環境科学",
    "music": r"音楽|声優|演劇|ダンス|舞台|ボーカル|楽器|音響",
}
FIELD_TERMS = {
    **EVIDENCE_FIELD_TERMS,
    "it": EVIDENCE_FIELD_TERMS["it"] + r"|e[ ・-]?スポーツ",
    "design": EVIDENCE_FIELD_TERMS["design"] + r"|(?<![A-Za-z0-9])(?:[23]D)?CG(?![A-Za-z0-9])",
    "medical": EVIDENCE_FIELD_TERMS["medical"] + r"|鍼灸|柔道整復|放射線",
    "food": EVIDENCE_FIELD_TERMS["food"] + r"|シェフ|ラーメン(?!\s*(?:構造|工法))|和食",
    "sports": EVIDENCE_FIELD_TERMS["sports"].replace("スポーツ", r"(?<!e)(?<!e[ ・-])スポーツ", 1),
    "nature": EVIDENCE_FIELD_TERMS["nature"] + r"|(?<!画像)(?<!写真)(?<!動画)トリミング",
}
FIELD_RULES = {key: re.compile(pattern, re.I) for key, pattern in FIELD_TERMS.items()}
EVIDENCE_FIELD_RULES = {key: re.compile(pattern, re.I) for key, pattern in EVIDENCE_FIELD_TERMS.items()}
ACTIVITY = re.compile(r"体験授業|授業体験|体験実習|模擬授業|模擬講義|模擬実習|体験講座|体験レッスン|実技体験|実習体験|実験体験|ミニ講義|ミニ授業|ワークショップ|制作体験|試乗体験|を(?:作る|つくる|作り|つくり|作って|つくって|(?:制作|製作|調理|組み立て|操作|実践|体験)(?:し|する|でき))|に(?:挑戦|触れる|触れて)")
ACTIVITY_HEADING = re.compile(r"^(?:体験授業|実習|模擬授業|体験メニュー|体験内容|体験プログラム|体験授業メニュー|体験講座|体験レッスン|授業内容|体験実習|学科別プログラム|模擬講義|模擬実習|ミニ講義|ミニ授業)(?:\s*[:：])?$")
GENERIC = re.compile(r"^(?:\d{1,2}:\d{2}\s*)?(?:(?:学科別|当日|入学|特別|ミニ|授業|学科|参加|コース別|選べる)\s*)?(?:オープンキャンパス|体験授業|模擬授業|ミニ講義|体験実習|ワークショップ)(?:\s*(?:・|、|/|／|&|＆|＋|と|や|および)?\s*(?:説明会|学校説明会?|学科説明会?|入試説明会?|施設見学|個別相談|見学|質疑応答|学校紹介|体験授業|模擬授業|体験実習|学科見学))*[。！!\s:：]*$")
PROGRAM_LABEL = re.compile(r"^(?:体験(?:授業|実習|講座|メニュー|内容|プログラム)|模擬(?:授業|講義|実習)|授業テーマ|テーマ|授業内容)\s*[:：|]\s*")
NO_PROGRAM_CONTENT = re.compile(r"^(?:(?:[\d:〜～~\s]+)?[・|：: ]*)?(?:時間|日程|会場|受付|集合|挨拶|オリエンテーション|キャンパスツアー|個別相談|入試説明|持ち物|体験授業詳細|詳細はこちら|coming\s*soon)|^(?:模擬(?:講義|実習)|ミニ授業|授業体験|体験(?:講座|レッスン)|実技体験)(?:[・、 /|＋&]*(?:学校説明会|個別相談|キャンパスツアー|学科紹介))*[。！!\s]*$", re.I)
PROGRAM_BOILERPLATE = re.compile(
    r"相談会|特典付与|日程変更|内容が変更|要事前予約|詳細は(?:下記|こちら)|"
    r"体験授業(?:のあとは|は当日下記|内容が|へのご参加)|"
    r"(?:ご|の)参加(?:が必要|は同じ|いただけます)|"
    r"(?:学科別|学科ごと|各学科).{0,20}(?:体験授業|コース).{0,12}(?:学科説明|体験授業$)|"
    r"実際の授業がわかる|好きなことを仕事にする|魅力を体験できることを楽しみ|"
    r"学校・学科説明を通じて|体験授業(?:・|&|と)説明会$"
)
ADMIN = re.compile(r"開始まで|申し込|申込|お問い合わせ|要予約|受付|定員|高校生限定|持参|アクセス|駐車場|持ち物|開催時|参加するには|交付|プレゼント|補助|支給")
TRANSPORT = re.compile(r"交通費.{0,12}(?:補助|支給|援助|サポート|一部負担|負担|助成)|(?:無料|0円).{0,6}(?:送迎|シャトルバス)|(?:送迎|シャトルバス).{0,8}無料")
GIFT = re.compile(r"ギフト券|ギフトカード|QUO\s*カード|クオカード|図書カード|商品券|電子マネー|Amazonギフト|PayPayポイント", re.I)
OTHER_GIFT = re.compile(r"記念品|ノベルティ|オリジナルグッズ|ランチ無料|無料ランチ|昼食付き")
OFFER = re.compile(r"プレゼント|進呈|贈呈|(?:を|が)もらえ|配布|贈り|お渡し|もれなく|参加特典|円分")
NO_BENEFIT = re.compile(r"対象外|対象となりません|実施しません|補助はありません|支給はありません|終了しました|中止|ご用意はありません")
CONDITION = re.compile(r"^(?:[※＊*]\s*)?(?:対象(?:者|地域|条件)?|適用条件|利用条件|要予約|初回|高校生|遠方|事前申請|当日持参|お一人様|上限|併用|本人のみ|受付方法|支給方法|進呈方法|\d+回目)(?:[：:\s]|の方|限り)")
BLOCKED_CONTEXT = re.compile(r"入試日程|出願|合格発表|開催報告|実施報告|アクセス|交通アクセス")
NO_ACTIVITY = re.compile(r"(?:体験授業|体験実習|模擬授業).{0,48}(?:ありません|行いません|実施しません)")
EXPLICIT_ABSENCE = re.compile(
    r"(?:体験授業|模擬授業|体験実習)(?:は|の実施は|の実施が)?(?:ありません|ございません|なし|行いません|実施しません)"
    r"|(?:学校|学科|入試)説明会のみ(?:[。\s]|$)"
)
PROMOTIONAL = re.compile(r"やりたいこと|新しい発見|気になるコース|楽しもう|リアルな授業|授業を体験しよう|よくわかる体験授業")
DATE_PREFIX = re.compile(
    r"^(?:(?:開催日時?|日時)\s*[:：]\s*)?(?:(?:20\d{2}\s*[./年-]\s*)?"
    r"\d{1,2}\s*[/年月.\-]\s*\d{1,2}日?\s*(?:\([月火水木金土日]\))?\s*)?"
    r"(?:\d{1,2}:\d{2}(?:\s*[~〜～-]\s*\d{1,2}:\d{2})?\s*)?"
)
BENEFIT_LINK_ONLY = re.compile(r"^(?:交通費(?:補助|支給|援助|助成|サポート)(?:制度)?)(?:はこちら|について|のご案内)?[。\s:：]*$")
SERIES = re.compile(
    r"(?:オープン[・ ]?キャンパス|オーキャン|体験入学)(?:への|の|に|へ|を).{0,35}(?:参加|来校)"
    r"|(?:各日|各回|全日程).{0,18}(?:参加|対象)"
)



def metadata(lines, url):
    """Classify only evidence handed over by the date-matching parser."""
    descriptions = []
    benefits = []
    absence = ""
    for index, (line, under_activity) in enumerate(lines):
        if not line or len(line) > 270 or BLOCKED_CONTEXT.search(line):
            continue
        if EXPLICIT_ABSENCE.search(line):
            absence = absence or line
            continue
        kind = (
            "transport" if TRANSPORT.search(line)
            else "gift" if GIFT.search(line) and OFFER.search(line)
            else "other" if OTHER_GIFT.search(line) and OFFER.search(line)
            else None
        )
        if kind and not NO_BENEFIT.search(line) and not BENEFIT_LINK_ONLY.fullmatch(line):
            conditions = [later for later, _ in lines[index + 1:index + 4] if CONDITION.search(later)]
            text = " ".join([line, *conditions])
            record = {"kind": kind, "text": text, "url": url}
            if short_public_text(text) and record not in benefits:
                benefits.append(record)
            continue
        detail = DATE_PREFIX.sub("", line).strip(" :：・●■◆▶")
        explicit_label = PROGRAM_LABEL.match(detail)
        if explicit_label:
            detail = detail[explicit_label.end():].strip()
        scoped = under_activity or bool(explicit_label)
        named_field = scoped and len(detail) < 6 and evidence_fields(detail)
        if (len(detail) <= MAX_PUBLIC_TEXT and ((6 if scoped else 10) <= len(detail) or named_field)
            and not GENERIC.fullmatch(detail) and not NO_ACTIVITY.search(line)
            and not NO_PROGRAM_CONTENT.search(detail) and not PROGRAM_BOILERPLATE.search(detail)
            and not ACTIVITY_HEADING.fullmatch(detail)
            and re.search(r"[ぁ-んァ-ヶ一-龯A-Za-z]", detail)
            and (ACTIVITY.search(detail) or scoped and not ADMIN.search(detail))
            and (not PROMOTIONAL.search(detail) or evidence_fields(detail))
        ):
            record = {"text": detail, "url": url}
            if record not in descriptions:
                descriptions.append(record)
    return {"activities": descriptions[:3], "benefits": benefits[:4],
            **({"activity_absence": absence} if absence else {})}


def short_public_text(text, names=None):
    name = (names or {}).get(text, text)
    return name if len(name) <= MAX_PUBLIC_TEXT and name.strip() else ""


def fields_for(text):
    text = unicodedata.normalize("NFKC", text)
    return [name for name, expression in FIELD_RULES.items() if expression.search(text)]


def evidence_fields(text):
    return [name for name, expression in EVIDENCE_FIELD_RULES.items() if expression.search(text)]


def supported_tags(events, today):
    supported = {}
    for event in events:
        if event["date"] < today.isoformat() or event.get("stale") or event.get("status") not in {"open", "scheduled"}:
            continue
        source_urls = set(event.get("source_urls") or []) | {event.get("official_url")}
        fields = set()
        for item in event.get("activities", ()):
            url = item["url"]
            text = short_public_text(item["text"])
            if not text or url not in source_urls or not url.startswith("https://"):
                continue
            if metadata([(text, True)], url)["activities"]:
                fields.update(evidence_fields(text))
        if fields:
            supported[event["id"]] = fields
    return supported


def event_metadata(items, title):
    activities = []
    benefits = []
    ocr = {}
    details_urls = {}
    for item in items:
        details = item.get("details", {})
        if url := details.get("detail_url"):
            details_urls[url] = None
        for entry in details.get("activities", []):
            if short_public_text(entry["text"]) and not any(saved["text"] == entry["text"] for saved in activities):
                activities.append(entry)
        for entry in details.get("benefits", []):
            if short_public_text(entry["text"]) and not any(
                saved["kind"] == entry["kind"] and saved["text"] == entry["text"] for saved in benefits
            ):
                benefits.append(entry)
        for entry in details.get("ocr_activities", []):
            if short_public_text(entry["text"]):
                ocr.setdefault(entry["text"], entry)
    fields = fields_for(" ".join([title, *(item["text"] for item in activities)]))
    return {
        **({"activities": activities[:3]} if activities else {}),
        **({"benefits": benefits[:4]} if benefits else {}),
        **({"fields": fields} if fields else {}),
        **({"ocr_activities": list(ocr.values())[:6]} if ocr and not activities else {}),
        **({"detail_url": next(iter(details_urls))} if len(details_urls) == 1 else {}),
    }
