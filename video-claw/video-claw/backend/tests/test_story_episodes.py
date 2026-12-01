import unittest
from unittest.mock import Mock, patch

from core.story_episodes import adapt_story, checked_ranges, plan_story


class StoryEpisodeTests(unittest.TestCase):
    def test_preserve_chapters_and_exclude_identified_front_and_back_matter(self):
        source = "# Title\n\n## Dedication\nFor T.\n## Chapter I\nA.\n## Chapter II\nB.\n## Edition information\npublisher"
        ask = Mock(side_effect=AssertionError("should not call a model"))
        plan = plan_story(source, None, {}, ask)
        self.assertEqual([e["act_title"] for e in plan], ["Chapter I", "Chapter II"])
        self.assertEqual(source[plan[0]["source_start"]:plan[-1]["source_end"]],
                         "## Chapter I\nA.\n## Chapter II\nB.\n")
        self.assertEqual(plan[0]["source_end"], plan[1]["source_start"])
        for text in ("第一章 起程\n她上车。\n第二章 重逢\n她下车。", "## 出发\n她上车。\n## 重逢\n她下车。"):
            self.assertEqual(len(plan_story(text, None, {}, ask)), 2)

    def test_unheaded_single_paragraph_split_and_scene_provenance(self):
        source = "她得到了车票。她登上夜车。多年后，她回到了车站。"
        def ask(template, validate, **values):
            if template == "story_plan":
                self.assertEqual(values["count"], 2)
                return validate([dict(end=2, title="启程", summary="坐车离开"),
                                 dict(end=3, title="归来", summary="多年后返回")])
            end = int(values["source"].splitlines()[-1].split()[0])
            return validate([dict(end=end, entities=[dict(kind="location",name="车站")], content="她走过站台。")])
        plan = plan_story(source, 2, {"instructions":"保留离别"}, ask)
        self.assertEqual(source[plan[1]["source_start"]:], "多年后，她回到了车站。")
        episodes = adapt_story(source, plan, {}, ask, lambda *_: None)
        for ep in episodes:
            self.assertNotIn("scenes", ep)
            scene, = ep["paragraphs"]
            self.assertEqual(scene["source_start"], ep["source_start"])
            self.assertEqual(scene["source_end"], ep["source_end"])
            self.assertIn(scene["content"], ep["content"])

    def test_select_single_chapter_keeps_number_range_and_neighbors(self):
        source = "## Chapter I\nOne.\n## Chapter II\nTwo.\n## Chapter III\nThree."
        plan = plan_story(source, None, {}, Mock())
        def ask(template, validate, **values):
            context = values["context"]
            self.assertEqual(context["following_source"], "## Chapter III")
            self.assertIn("Two.", values["source"])
            self.assertNotIn("One.", values["source"])
            return validate([dict(end=int(values["source"].splitlines()[-1].split()[0]), entities=[], content="Wind.")])
        episode, = adapt_story(source, plan, {}, ask, Mock(), 2)
        self.assertEqual(episode["episode_number"], 2)
        self.assertEqual(episode["paragraphs"][0]["paragraph_id"], "p_02_01")
        self.assertEqual(episode["source_start"], plan[1]["source_start"])
        with self.assertRaises(ValueError):
            adapt_story(source, plan, {}, Mock(), Mock(), 4)

    def test_adaptation_batches_keep_source_and_edits_without_creating_scenes(self):
        from core.story_episodes import sync_screenplay
        text = "At night he repairs the wing. At dawn he hears a child."
        plan = [dict(episode_number=1, act_title="Meeting", source_start=0, source_end=len(text), summary="")]
        calls = []
        def adapt(template, validate, **v):
            calls.append(v)
            return validate([dict(end=len(calls), entities=[], content="<action>" + v["source"].split(" ",1)[1])])
        with patch("core.story_episodes.WINDOW", 35):
            ep, = adapt_story(text, plan, {}, adapt, Mock())
        first, second = ep["paragraphs"]
        self.assertNotIn("scenes",ep)
        self.assertEqual(first["source_end"], second["source_start"])
        self.assertEqual(calls[1]["context"]["previous_script_tail"], first["content"])
        ep["content"] = ep["content"].replace("hears a child", "hears the voice")
        sync_screenplay(ep)
        self.assertIn("hears the voice", ep["paragraphs"][1]["content"])
        self.assertEqual(ep["paragraphs"][1]["source_start"], second["source_start"])

    def test_long_text_reads_every_batch_before_global_plan(self):
        source = ("她等待迟到的火车。" * 2000) + ("三年后她回到故乡。" * 2000)
        windows = []
        def ask(template, validate, **values):
            lines = values["source"].splitlines()
            first = int(lines[0].split()[0])
            end = int(lines[-1].split()[0])
            if template == "story_read":
                windows.append((first, end))
                self.assertEqual(values["instructions"], "保留火车，每集不超过一分钟")
                self.assertNotIn("request", values)
                return validate([dict(end=end, summary="乘车回家")])
            self.assertNotIn("episode_seconds", values)
            self.assertEqual(values["instructions"], "保留火车，每集不超过一分钟")
            self.assertIsNone(values["count"])
            self.assertNotIn("request", values)
            with self.assertRaises(ValueError):
                validate([dict(end=1,title="Unknown",summary="Missing evidence"), dict(end=end,title="Return",summary="End")])
            return validate([dict(end=windows[0][1], title="出发", summary="等车"), dict(end=end, title="返回", summary="回乡")])
        plan = plan_story(source, None, {"instructions":"保留火车，每集不超过一分钟", "episode_seconds":60}, ask)
        self.assertGreater(len(windows), 1)
        self.assertEqual(windows[0][0], 1)
        self.assertEqual(windows[-1][1], 4000)
        self.assertTrue(all(a[1]+1 == b[0] for a,b in zip(windows, windows[1:])))
        self.assertEqual(plan[0]["source_end"], len("她等待迟到的火车。") * windows[0][1])
        self.assertEqual(plan[-1]["source_end"], len(source))

    def test_recursive_read_preserves_printed_source_numbers(self):
        source = "\n".join(["A" * 55 + "."] * 24)
        rounds = set()
        def ask(template, validate, **values):
            rows = values["source"].splitlines()
            numbers = [int(line.split()[0]) for line in rows]
            if template == "story_plan":
                self.assertEqual(numbers[-1], 24)
                self.assertTrue(all(line.endswith("A group returns.") for line in rows))
                return validate([dict(end=24, title="Return", summary="They return.")])
            reading_notes = rows[0].endswith("A group returns.")
            rounds.add(reading_notes)
            if reading_notes and len(numbers) > 1 and numbers[-1] - 1 not in numbers:
                with self.assertRaises(ValueError):
                    validate([dict(end=numbers[-1]-1, summary="Unknown boundary"),
                              dict(end=numbers[-1], summary="The end")])
            return validate([dict(end=numbers[-1], summary="A group returns.")])
        with patch("core.story_episodes.WINDOW", 125):
            episode, = plan_story(source, 1, {}, ask)
        self.assertEqual(rounds, {True, False})
        self.assertEqual(source[episode["source_start"]:episode["source_end"]], source)

    def test_read_feedback_only_on_retry(self):
        from core.production import validated_ask
        agent = Mock()
        agent._cancellable_query.side_effect = ["[]", '[{"end":1,"summary":"They return."}]']
        result = validated_ask(agent, {"llm_model":"offline", "session_id":"offline"}, "story_read",
                               lambda rows: checked_ranges(rows, 1, 1, require_title=False),
                               category="script", source="1 They return.", instructions="", validation_feedback="")
        first, retry = [call.args[1] for call in agent._cancellable_query.call_args_list]
        self.assertNotIn("<feedback>", first)
        self.assertIn("<feedback>", retry)
        self.assertIn("nonempty list", retry)
        self.assertEqual(result, [dict(end=1, summary="They return.")])

    def test_explicit_count_matching_chapters_still_plans(self):
        source = "Chapter I\nShe waits.\nChapter II\nShe leaves."
        def ask(template, validate, **values):
            self.assertEqual(template, "story_plan")
            self.assertEqual(values["count"], 2)
            return validate([dict(end=1, title="Opening", summary="An opening"),
                             dict(end=4, title="Departure", summary="She leaves")])
        rows = plan_story(source, 2, {}, ask)
        self.assertEqual(rows[1]["source_start"], source.index("She waits."))
        by_chapter = plan_story(source, None, {"episode_seconds": 60}, Mock(side_effect=AssertionError))
        self.assertEqual(by_chapter[1]["source_start"], source.index("Chapter II"))

    def test_reopens_original_when_notes_have_too_few_ends(self):
        source = "".join("Passage number %02d is recorded.\n" % i for i in range(1, 13))
        reopened = []
        def ask(template, validate, **values):
            lines = values["source"].splitlines()
            ends = [int(line.split()[0]) for line in lines]
            if template == "story_read":
                return validate([dict(end=ends[-1], summary="Recorded.")])
            if "Passage number" in values["source"]:
                reopened.append(values["source"])
            count = values["count"]
            return validate([dict(end=ends[i * len(ends) // count - 1], title="Episode", summary="Recorded.")
                             for i in range(1, count+1)])
        with patch("core.story_episodes.WINDOW", 105):
            rows = plan_story(source, 7, {}, ask)
        self.assertTrue(reopened)
        self.assertEqual(len(rows), 7)
        self.assertEqual("".join(source[r["source_start"]:r["source_end"]] for r in rows), source)

    def test_count_override_and_invalid_coverage(self):
        text = "Chapter I\nAn arrival.\nChapter II\nA departure."
        def ask(template, validate, **values):
            return validate([dict(end=4, title="Journey", summary="Arrival and departure")])
        self.assertEqual(len(plan_story(text, 1, {}, ask)), 1)
        for ends in ([1], [2,2], [3,4], []):
            with self.assertRaises(ValueError):
                checked_ranges([dict(end=end,title="x",summary="x") for end in ends],1,3)
