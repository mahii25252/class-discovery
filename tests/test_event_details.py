from datetime import date
from unittest import TestCase

from collector.__main__ import add_display_details, public_events
from collector.event_details import event_metadata, fields_for, metadata, supported_tags
from collector.sources import PublicHTML, collect_page

DAY = date(2026, 12, 5)
URL = "https://school.example/events"


class EventDetailsTests(TestCase):
    def test_new_keywords_classify_actual_programs(self):
        for text, field in {
            "シェフと和食を作ろう": "food",
            "ラーメン作り": "food",
            "鍼灸と柔道整復の体験": "medical",
            "放射線技師の仕事": "medical",
            "犬のトリミング": "nature",
            "ｅスポーツ体験": "it",
            "３ＤＣＧを制作": "design",
            "声優のアフレコ体験": "music",
        }.items():
            with self.subTest(text=text):
                self.assertEqual(fields_for(text), [field])

    def test_generic_event_administration_does_not_imply_a_field(self):
        for text in (
            "学校情報と日程", "AIを活用した選抜方法の説明", "コース別説明会", "ACGとCGIの説明",
            "写真トリミングの体験", "ラーメン構造の体験",
        ):
            with self.subTest(text=text):
                self.assertEqual(fields_for(text), [])

    def test_search_fields_do_not_expand_automatic_approval(self):
        event = {"id": "example", "date": DAY.isoformat(), "status": "scheduled", "official_url": URL,
                 "fields": ["food"], "activities": [{"text": "ラーメン作りを体験する", "url": URL}]}
        self.assertEqual(fields_for(event["activities"][0]["text"]), ["food"])
        self.assertEqual(supported_tags([event], DAY), {})

    def test_merges_public_program_and_eligibility_for_the_correct_day(self):
        p = PublicHTML()
        p.feed("""<h1>オープンキャンパス</h1>
            <h2>2026年12月12日(土)</h2>
            <p>2026年12月12日(土) 10:00 オープンキャンパス</p>
            <h3>体験授業</h3><p>プログラミングでゲームを作ってみよう。</p>
            <p>参加者にQUOカード1,000円分をプレゼント</p><p>対象：事前予約した高校生</p>
            <h2>2026年12月19日(土)</h2>
            <p>2026年12月19日(土) 10:00 オープンキャンパス</p>""")
        p.close()
        p.flush()
        rows = collect_page(p, {"kind": "calendar"}, URL, DAY)
        choices = [event_metadata([row], "オープンキャンパス") for row in rows if row["start"] == "10:00"]
        self.assertIn("it", choices[0]["fields"])
        self.assertIn("ゲーム", choices[0]["activities"][0]["text"])
        self.assertIn("事前予約した高校生", choices[0]["benefits"][0]["text"])
        self.assertNotIn("benefits", choices[-1])

    def test_long_rule_and_ocr_text_is_omitted_with_its_full_conditions(self):
        activity = "プログラミングの体験授業で" + "説明と実習を行います。" * 4
        benefit = "参加者全員に図書カードを進呈"
        condition = "対象：事前予約して当日指定の受付窓口を訪れた高校生の方"
        short = {"text": "ロボット制作", "url": URL}
        lines = [(activity, True), (benefit, False), (condition, False), (short["text"], True)]
        self.assertEqual(metadata(lines, URL), {"activities": [short], "benefits": []})
        flyer = {**short, "image_url": URL + "/flyer.jpg"}
        details = {"ocr_activities": [{**flyer, "text": activity}, flyer]}
        self.assertEqual(event_metadata([{"details": details}], "")["ocr_activities"], [flyer])
        saved = {"title": "学校説明会", "official_url": URL, "application_windows": [],
                 "fields": ["it"], "activities": [{"text": activity, "url": URL}],
                 "ocr_activities": details["ocr_activities"],
                 "benefits": [{"kind": "gift", "text": benefit + " " + condition, "url": URL}]}
        published, = public_events([saved])
        self.assertEqual(published["ocr_activities"], [flyer])
        self.assertNotIn("activities", published)
        self.assertNotIn("benefits", published)
        self.assertNotIn("fields", published)

    def test_bare_invitation_or_link_does_not_become_a_benefit_or_program(self):
        details = metadata([
            ("交通費補助はこちら", False),
            ("オープンスクールは体験授業を実施しません。", False),
            ("体験授業&学校説明会", False),
        ], URL)
        self.assertEqual(details, {"activities": [], "benefits": []})

    def test_ambiguous_same_day_does_not_assign_another_session(self):
        e = {"date": "2026-12-12", "time": None, "title": "オープンキャンパス", "official_url": URL}
        row = {"url": URL, "details": {"benefits": [{"text": "初回参加でギフト券", "kind": "gift", "url": URL}]}}
        self.assertNotIn("benefits", add_display_details([e], {e["date"]: [
            {**row, "start": "10:00"}, {**row, "start": "15:00"},
        ]})[0])


class LinkedProgramsTests(TestCase):
    @staticmethod
    def page(content):
        page = PublicHTML()
        page.feed(content)
        page.close()
        page.flush()
        return page

    def test_only_linked_session_gets_the_program(self):
        from unittest.mock import patch
        from collector.programs import attach_linked_programs

        listing = self.page("""
            <h1>オープンキャンパス</h1>
            <a href="/events/day">12月12日(土) オープンキャンパス</a>
            <a href="https://other.example/events/program">体験内容</a>
        """)
        detail = self.page("""
            <h1>オープンキャンパス</h1>
            <p>開催日：2026年12月12日(土) 10:00</p>
            <h2>体験プログラム</h2><p>犬のお手入れ実習</p>
        """)
        rows = [
            {"date": "2026-12-12", "form": False, "start": "10:00"},
            {"date": "2026-12-12", "form": False, "start": "15:00"},
            {"date": "2026-12-19", "form": False, "start": "10:00"},
        ]
        child = URL + "/day"
        with patch("collector.programs.read_html", return_value=(detail, child)) as fetched:
            attach_linked_programs([(URL, listing)], rows, DAY, "https://school.example/")
        self.assertEqual(fetched.call_count, 1)
        self.assertEqual(fetched.call_args.args[0]["url"], child)
        self.assertEqual(event_metadata(rows[:1], "")["activities"], [
            {"text": "犬のお手入れ実習", "url": child},
        ])
        self.assertNotIn("details", rows[1])
        self.assertNotIn("details", rows[2])

    def test_same_day_with_two_linked_sessions_does_not_enrich_unknown_time(self):
        from unittest.mock import patch
        from collector.programs import attach_linked_programs

        listing = self.page('<a href="/events/day">体験メニュー</a>')
        detail = self.page("""
            <h1>オープンキャンパス</h1>
            <p>開催日：2026年12月12日(土) 10:00</p><p>プログラミングの体験授業</p>
            <p>開催日：2026年12月12日(土) 15:00</p><p>音楽制作の模擬講義</p>
        """)
        rows = [{"date": "2026-12-12", "form": False, "start": None}]
        with patch("collector.programs.read_html", return_value=(detail, URL + "/day")):
            attach_linked_programs([(URL, listing)], rows, DAY, "https://school.example/")
        self.assertNotIn("details", rows[0])

    def test_scope_and_label_admit_short_concrete_text_and_reject_schedule_placeholders(self):
        result = metadata([
            ("体験メニュー：ロボット操作", False),
            ("受付 10:00", True),
            ("模擬講義", True),
            ("当日の時間", True),
        ], URL)
        self.assertEqual(result["activities"], [
            {"text": "ロボット操作", "url": URL},
        ])

    def test_program_follows_two_links_and_skips_ocr_for_text_found_at_depth_two(self):
        from unittest.mock import patch
        from collector.programs import attach_linked_programs

        scope = "https://school.example/"
        listing = self.page('<a href="/events/day">12月12日(土) オープンキャンパス</a>')
        detail = self.page('''<h1>オープンキャンパス</h1><p>開催日 2026年12月12日 10:00</p>
                           <img src="flyer.jpg"><a href="/events/day/program">体験メニュー</a>''')
        program = self.page('''<h1>オープンキャンパス</h1><p>開催日 2026年12月12日 10:00</p>
                            <p>家具の組み立てを体験します。</p>''')
        row = {"date": "2026-12-12", "form": False, "start": "10:00"}
        with patch("collector.programs.read_html", side_effect=[(detail, URL + "/day"), (program, URL + "/day/program")]) as read, \
                patch("collector.programs.FlyerOCR") as ocr:
            attach_linked_programs([(URL, listing)], [row], DAY, scope, enable_ocr=True)
        self.assertEqual([call.args[0]["url"] for call in read.call_args_list], [URL + "/day", URL + "/day/program"])
        self.assertEqual(event_metadata([row], "")["detail_url"], URL + "/day")
        self.assertIn("組み立て", event_metadata([row], "")["activities"][0]["text"])
        ocr.return_value.programs.assert_not_called()

    def test_ocr_only_attaches_to_the_matching_session_and_retains_flyer_source(self):
        from unittest.mock import patch
        from collector.ocr import recognized_programs
        from collector.programs import attach_linked_programs

        listing = self.page('<a href="/events/day">12月12日(土) オープンキャンパス</a>')
        detail = self.page('''<h1>職業研究フェスタ</h1><p>開催日 2026年12月12日 10:00</p>
                           <img src="img/flyer.jpg"><p>プログラミング学科</p>''')
        source = URL + "/day"
        flyer = URL + "/img/flyer.jpg"
        text = ["職業研究フェスタ2026", "12/12(土)", "プログラミング学科", "1昌に2つの職業を体験できる!"]
        self.assertEqual(recognized_programs(text, detail, "2026-12-13", source, flyer), [])
        program = recognized_programs(text, detail, "2026-12-12", source, flyer)
        self.assertEqual(program, [{"text": "プログラミング学科", "url": source, "image_url": flyer, "type": "department"}])
        rows = [{"date": "2026-12-12", "form": False, "start": time} for time in ("10:00", "15:00")]
        with patch("collector.programs.read_html", return_value=(detail, source)), patch("collector.programs.FlyerOCR") as ocr:
            ocr.return_value.programs.return_value = program
            attach_linked_programs([(URL, listing)], rows, DAY, None, enable_ocr=True)
        self.assertEqual(event_metadata(rows[:1], "")["ocr_activities"], program)
        self.assertNotIn("activities", event_metadata(rows[:1], ""))
        self.assertNotIn("ocr_activities", event_metadata(rows[1:], ""))
