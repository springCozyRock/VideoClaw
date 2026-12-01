import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from core.agents.character_agent import CharacterDesignerAgent
from core.asset_plan import plan_assets
from core.entity_intake import check_mentions, msv_props, story_evidence
from core.story_episodes import sync_screenplay


class IntakeTests(TestCase):
    def test_incremental_catalog_reuses_established_ids_and_skips_repeat(self):
        def episode(n, place):
            pid = f"p_{n:02d}_01"
            content = "He arrives at the " + place + "."
            return dict(episode_number=n, content=content, paragraphs=[dict(paragraph_id=pid,content=content,
                       entities=[dict(kind="location",name=place)])])
        first, second = episode(1,"hangar"), episode(2,"park")
        data = dict(llm_model="offline",vlm_model="offline")
        def respond(agent,data,category,template,**values):
            evidence, = values["evidence"]["entities"]
            place = evidence["name"]
            if place == "park":
                self.assertEqual(values["catalog"]["settings"][0]["setting_id"], "hangar")
            return dict(visual_style="ink",characters=[],settings=[dict(setting_id=place,name=place,description=place)],
                        props=[],bindings=[])
        with TemporaryDirectory() as tmp, mock.patch("core.production.ask",side_effect=respond) as ask:
            folder = Path(tmp)
            plan_assets(CharacterDesignerAgent(),data,dict(episodes=[first]),folder)
            script = dict(episodes=[first,second])
            plan = plan_assets(CharacterDesignerAgent(),data,script,folder)
            self.assertEqual(set(plan["asset_catalog"]),{"hangar_00","park_00"})
            self.assertEqual(plan_assets(CharacterDesignerAgent(),data,script,folder),plan)
            self.assertEqual(ask.call_count,2)

    def test_manual_edit_exposes_only_changed_text(self):
        p = dict(paragraph_id="p_01_01",content="Fox walks.",entities=[dict(kind="character",name="Fox")])
        ep = dict(episode_number=1,content="[p_01_01]\nBear walks.",paragraphs=[p])
        sync_screenplay(ep)
        self.assertEqual(story_evidence([ep]),dict(entities=[],unindexed_paragraphs={"p_01_01":"Bear walks."}))
        with self.assertRaises(ValueError):
            check_mentions([dict(kind="character",name="Fox",evidence="blue coat")],"Fox walks.")

    def test_msv_prop_evidence_stays_with_shot(self):
        script = dict(entity_clues=dict(actions={"shot_001":"She hands him a brass key."}))
        def answer(agent,data,template,validate,**kwargs):
            self.assertNotIn("characters",kwargs)
            with self.assertRaises(ValueError):
                validate([dict(shot="shot_002",name="key",evidence="brass key")])
            return validate([dict(shot="shot_001",name="key",evidence="brass key")])
        with mock.patch("core.production.validated_ask",side_effect=answer) as model:
            msv_props(None,{},script)
            msv_props(None,{},script)
            model.assert_called_once()
        self.assertNotIn("actions", script["entity_clues"])
        self.assertEqual(script["entity_clues"]["props"][0]["shot"],"shot_001")
