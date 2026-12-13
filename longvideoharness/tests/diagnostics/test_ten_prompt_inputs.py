import unittest
from longvideoharness.diagnostics.detection.protocol import GROUPS
from longvideoharness.diagnostics.detection.scanner import jobs
from .test_evidence_loop import fixture


class TenPromptInputs(unittest.TestCase):
    def test_every_template_uses_its_own_evidence(self):
        segments = []
        for n in range(2):
            seg = fixture()
            sid = f"shot{n}"
            key = dict(id=sid+"-key",role="keyframe",seq=1,image="key.jpg",segment=sid)
            reference = dict(id=sid+"-ref",role="material_source",seq=2,image="ref.jpg",segment=sid)
            prompt = dict(id=sid+"-prompt",role="image_prompt",seq=1,text="Blue coat")
            seg.update(id=sid,start=n*4,end=n*4+4,images=[key],cuts=[],origins={key["id"]:[reference]},
                       image_prompts={key["id"]:prompt})
            seg["timeline"]["has_audio"] = True
            segments.append(seg)
        tasks=list(jobs([segments]))
        self.assertEqual(set(GROUPS),{j["group"] for j in tasks})
        self.assertEqual(10,len(GROUPS))
        self.assertEqual(51,sum(map(len,GROUPS.values())))
        def roles(group):
            return {r["role"] for j in tasks if j["group"]==group for r in j["items"]}
        self.assertEqual({"keyframe"}, roles("I1"))
        self.assertEqual({"keyframe","image_prompt"},roles("I2"))
        self.assertEqual({"material_source","keyframe"},roles("I3"))
        self.assertEqual({"keyframe","storyboard"},roles("MI1"))
        self.assertEqual({"output_video"},roles("V1"))
        self.assertEqual({"output_video","submitted_prompt","keyframe"},roles("V2"))
        self.assertIn("output_av",roles("V3"))
        self.assertEqual({"output_video","storyboard"},roles("MV1"))
        self.assertEqual({"output_av","storyboard"},roles("MV2"))
        segments[0]["image_prompts"].clear()
        task=next(j for j in jobs([segments]) if j["group"]=="I2")
        self.assertIn("unavailable",task)
        self.assertNotIn("submitted_prompt",{r["role"] for r in task["items"]})
