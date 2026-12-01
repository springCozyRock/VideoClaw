import json
import tempfile
from pathlib import Path
from unittest import TestCase

from core.production import MODES, bind_character_sources, bind_msv_shot_cast
from core.production_media import frame_sources, slots, video_request


class MSVShotCastTest(TestCase):
    def setUp(self):
        self.characters = [dict(character_id="char_3", name="Queen"), dict(character_id="char_2", name="Snow White")]
        self.assets = {"set_3_00": dict(group="settings", entity_id="set_3"),
                       "char_3_00": dict(group="characters", entity_id="char_3"),
                       "char_2_00": dict(group="characters", entity_id="char_2")}

    def units(self, records):
        units = [dict(unit_id=f"U{i:03}", text=f"[MSVBench shot {i:03}] " + json.dumps({"script": record}))
                 for i, record in enumerate(records, 1)]
        scene = dict(scene_id="chamber", shot_ids=[f"shot_{i:03}" for i in range(1, len(records)+1)])
        bind_msv_shot_cast(scene, units, self.characters)
        return units

    def test_absent_annotation_and_empty_cast_differ(self):
        units = self.units([{}, {"characters": []}])
        self.assertNotIn("visible_cast", units[0])
        self.assertEqual(units[1]["visible_cast"], [])

    def test_four_modes_keep_shot_cast_in_materials_and_native_prompt(self):
        units = self.units([dict(characters=["3"]), dict(characters=["3", "2"]), dict(characters=[])])
        shots = [dict(unit_id=u["unit_id"], visible_cast=u["visible_cast"], content="Camera holds.",
                      shot_number=i, duration=2, speech=[], spoken_line="") for i,u in enumerate(units, 1)]
        with tempfile.TemporaryDirectory() as temp:
            media = Path(temp) / "source.png"
            media.touch()
            for mode in MODES:
                with self.subTest(mode=mode):
                    plan = dict(sources=[dict(look_id=k, purpose=k) for k in self.assets],
                                first_frame="opening", last_frame="closing", reading_order="left to right",
                                keyframes=[dict(unit_id="U002", moment="reflection", visible_state="Two faces")],
                                panels=[dict(unit_id="U001", visual_beat="queen"), dict(unit_id="U003", visual_beat="room")])
                    seg = dict(generation_mode=mode, total_duration=6, shots=shots, visual_plan=plan)
                    bind_character_sources(seg, self.assets)
                    rows = [dict(role=role, brief=brief, mode=mode, selected=str(media)) for role, brief in slots(seg)]
                    indexed = [[s["look_id"] for s in frame_sources(r["brief"], plan["sources"])] for r in rows]
                    if mode == "fflf2v":
                        self.assertEqual(indexed, [["set_3_00", "char_3_00"], ["set_3_00"]])
                    elif mode == "keyframe2v":
                        self.assertEqual(indexed, [list(self.assets)])
                    elif mode == "grid2v":
                        self.assertEqual(indexed, [["set_3_00", "char_3_00"]])
                    text, _ = video_request(seg, rows, dict(video_model="wan3.0-video"), edit="Custom camera move")
                    self.assertIn("Custom camera move", text)
                    self.assertIn("Shot 3: no named characters", text)
                    if mode == "multiref2v":
                        self.assertIn("Shot 1: Queen (Image 2)\n", text)
                        self.assertIn("Shot 2: Queen (Image 2), Snow White (Image 3)", text)
                    else:
                        self.assertIn("Shot 1: Queen\n", text)
                        self.assertIn("Shot 2: Queen, Snow White", text)
