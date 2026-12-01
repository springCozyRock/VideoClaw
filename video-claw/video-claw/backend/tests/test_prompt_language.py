from pathlib import Path
from string import Formatter
import unittest

from core.agents.script_agent import ScriptWriterAgent
from core.agents.storyboard_agent import StoryboardAgent
from core.production import render
from core.production_media import timeline
from core.production_speech import speech_item
from core.story_episodes import adapt_story, plan_story
from prompts.loader import PROMPTS_DIR, load_prompt, load_prompt_with_fallback


class PromptLanguageTests(unittest.TestCase):
    def test_single_english_template_per_task_and_legacy_locale_calls(self):
        for path in Path(PROMPTS_DIR).glob("*/*.txt"):
            with self.subTest(path=path):
                self.assertFalse(path.stem.endswith(("_zh", "_en")))
                text = load_prompt(path.parent.name, path.stem)
                self.assertNotRegex(text, r"[\u3400-\u9fff]")
                fields = {k:"sample" for _,k,_,_ in Formatter().parse(text) if k}
                self.assertTrue(text.format(**fields))
                self.assertEqual(text, load_prompt_with_fallback(path.parent.name, path.stem, "zh"))

    def test_mixed_language_input_preserves_verbatim_data(self):
        request = "中文旁白；英文对白。狐狸的音色参考 @狐狸（原版）.wav"
        quote = "Fox: We  still have Ａ！"
        source = "1 " + quote
        prompt = render("script", "story_adapt", source=source, request={"instructions": request}, context={}, validation_feedback="")
        self.assertIn(source, prompt)
        self.assertIn(request, prompt)
        self.assertNotIn("分集与前后文", prompt)
        rows = [speech_item("狐狸", "We  still have Ａ！"), speech_item("旁白", "他停下了。", kind="narration")]
        track = timeline({"shots":[{"shot_number":1, "duration":4, "content":"Cen steps back.", "speech":rows}]})
        self.assertIn("狐狸: “We  still have Ａ！”", track)
        self.assertIn("Narrator (off-screen): “他停下了。”", track)

    def test_story_scene_headers_do_not_become_spoken_words_or_actions(self):
        source = "Chapter I\nThe fox waits."
        def ask(name, validate, **values):
            self.assertEqual(name, "story_adapt")
            return validate([dict(end=2, entities=[dict(kind="character",name="Fox")],
                                  content="<action>Fox turns.\nFox: Wait  for me!")])
        plan = plan_story(source, None, {}, ask)
        ep, = adapt_story(source, plan, {}, ask, lambda *_:None)
        self.assertTrue(ep["content"].startswith("[p_01_01]\n<action>Fox"))
        for header in ("1-1 · Garden\n[Fox]", "**1-1 Day Ext Garden**\nCharacters: Fox",
                       "第1集-第1场 花园\n人物：Fox"):
            with self.subTest(header=header):
                _, units = StoryboardAgent._annotate_episode_script(header+"\n<action>Fox turns.\nFox: Wait  for me!", [{"name":"Fox"}], [])
                self.assertEqual([u["text"] for u in units], ["Fox turns.", "Fox: Wait  for me!"])
                self.assertEqual([u["is_dialogue"] for u in units], [False,True])

    def test_episode_numbering_and_user_edited_timeline(self):
        for title in ("## {}", "## Episode {}", "## 第{}集"):
            script = "\n".join(title.format(n)+"\n<action>Enter." for n in [1,2])
            self.assertEqual(ScriptWriterAgent._episode_numbers_from_script(script), [1,2])
        shot = dict(shot_number=1, duration=2, content="Look up.", speech=[speech_item("Fox","Wait!")])
        old = "镜头1 [0–2s] Look up. Fox说：“Wait!”"
        self.assertEqual(timeline({"shots":[shot]}, old), "Shot 1 [0–2s] Look up. Fox: “Wait!”")
        self.assertEqual(timeline({"shots":[shot]}, old+" 用户修改"), old+" 用户修改")
