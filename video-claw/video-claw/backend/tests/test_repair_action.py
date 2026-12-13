import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

from longvideoharness import Harness
from core import film_repairs as film
from longvideoharness.diagnostics.repair.action import inspect_boundary, next_action


class RepairAction(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Harness(self.tmp.name)
        self.memory = SimpleNamespace(store=self.store, media=str)
        self.target = dict(id="line", requirement="The dialogue must complete over the cut")
        self.decision = dict(action="inspect", boundary="next", reason="Last line seems cut off",
                             question="Does the line continue?", possible_change="Complete the line",
                             abandon_if="The next clip continues the same line")
        self.issue = dict(id="line", status="unclear", decision=self.decision, observation="Last word unclear", frame_ids=[])
        self.clips = []
        for i in range(2):
            path = self.root / f"{i}.mp4"
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=size=64x64:rate=4",
                            "-f","lavfi","-i",f"sine=frequency={400+i*100}","-t","5","-pix_fmt","yuv420p",str(path)],check=True)
            native = dict(submitted_prompt="read", params=dict(model="wan-test"))
            version = self.store.record("clip_version",str(path),dict(media=str(path)))
            clip = dict(id=f"seg{i}",index=i+1,episode=1,selected=str(path),duration=5,records={str(path):native})
            if i==0:
                self.review = self.store.record("cue_output_review","r",dict(targets=[self.target],results=[self.issue]),inputs=[version])
                clip["film_review"] = self.store.record("film_review",str(version),
                    dict(review=self.review,segment=dict(segment_id=clip["id"]),baseline=str(path),version=version))
            self.clips.append(clip)

    def answer(self, status, both=True):
        def judge(prompt, paths):
            spec=json.loads(prompt.splitlines()[-1])
            self.assertEqual(spec["target_segment"],"seg0")
            self.assertEqual(len(paths),2)
            self.assertTrue(all(w["audio"] and w["seconds"]==4 for w in spec["windows"]))
            evidence=[dict(id=w["id"],second=1,fact="audible line") for w in spec["windows"]]
            return dict(status=status,reason="boundary inspected",evidence=evidence if both else evidence[:1])
        return judge

    def test_withdraw_cache_and_version_change(self):
        with mock.patch.object(film.choices,"judge",side_effect=self.answer("withdraw")) as judge, mock.patch.object(film.choices,"live_strategy") as diagnose, mock.patch.object(film.choices,"schedule_video_choices") as generate:
            for _ in range(2):
                film.dispatch_films(self.memory,self.clips,{})
            self.assertEqual(judge.call_count,1)
            path=self.clips[1]["selected"]
            self.store.record("clip_version",path,dict(media=path,revision=2))
            film.dispatch_films(self.memory,self.clips,{})
            self.assertEqual(judge.call_count,2)
            diagnose.assert_not_called()
            generate.assert_not_called()

    def test_incomplete_citation_and_nonadjacent(self):
        result,_ = inspect_boundary(self.store,self.review,self.target,self.decision,*self.clips,self.answer("supported",False))
        self.assertEqual(result["status"],"unknown")
        self.clips[1]["index"]+=1
        judge=mock.Mock()
        result,_ = inspect_boundary(self.store,self.review,self.target,self.decision,*self.clips,judge)
        self.assertEqual(result["status"],"unknown")
        judge.assert_not_called()

    def test_supported_boundary_flows_to_single_candidate_and_comparison(self):
        def judge(prompt,media):
            if media:
                return self.answer("supported")(prompt,media)
            return dict(rows=[dict(key=c["key"],consequence="essential",risk="bounded",reason="missing dialogue")
                              for c in json.loads(prompt.splitlines()[-1])])
        def strategy(memory,seg,native,review,observed,target,*,boundary_rows):
            self.assertEqual(["seg0","seg1"],[r["segment"] for r in boundary_rows])
            return review,dict(action="repair",impact="high",change="complete line",fixed="speaker",
                prediction="complete",falsifier="still cut",abandon_if=self.decision["abandon_if"],
                edits=[dict(target=dict(field="prompt"),before="read",after="read the complete line")])
        def generate(**kw):
            Path(kw["save_path"]).write_bytes(b"candidate")
        rank=dict(best="B",resolved=True,presentation_order=[0,1],versions=dict(A=dict(R1=dict(verdict="conflict"))))
        with mock.patch.object(film.choices,"live_strategy",side_effect=strategy),mock.patch.object(film.choices,"judge",side_effect=judge),mock.patch.object(film.choices,"rank_videos",return_value=rank) as compare,mock.patch("models.video_client.VideoClient.generate_video",side_effect=generate) as gen,mock.patch("core.production_media.usable_video",side_effect=lambda p:Path(p).is_file()):
            film.dispatch_films(self.memory,self.clips,{})
            film.dispatch_films(self.memory,self.clips,{})
            gen.assert_called_once()
            self.assertEqual(compare.call_args.kwargs["boundary"]["neighbor"]["segment"],"seg1")
            self.assertNotEqual(film.choices.assembly_choice(self.store,self.clips[0])[0],self.clips[0]["selected"])

    def test_legacy_and_malformed(self):
        self.assertEqual("attribute",next_action(dict(status="conflict",frame_ids=["f"]))["action"])
        for invalid in (dict(action="inspect",reason="inspect"),{},dict(action="attribute",reason="no frame")):
            self.assertEqual("keep",next_action(dict(self.issue,decision=invalid))["action"])

    def test_comparison_requires_shared_neighbor_evidence(self):
        _,rows=inspect_boundary(self.store,self.review,self.target,self.decision,*self.clips,self.answer("supported"))
        def judge(prompt,media):
            self.assertEqual(len(media),3)
            self.assertIn("shared_evidence",prompt)
            spec=json.loads(next(s for s in prompt.splitlines() if s.startswith('{"') and '"attachments"' in s))
            versions={}
            comparisons={}
            facts={}
            for row in spec["attachments"]:
                label=row["version"]
                facts[label]=dict(id=row["id"],start_s=0,end_s=1,observed="speech audible")
                versions[label]=dict(R1=dict(verdict="match",reason="complete",evidence=[facts[label]]))
            for key,pair in spec["ordered_pairs"].items():
                comparisons[key]=dict(pair,regression="none",reason="preserved",evidence=[facts[label] for label in pair.values()])
            return dict(best="tie",reason="sounds alike",versions=versions,comparisons=comparisons)
        with mock.patch.object(film.choices,"judge",side_effect=judge) as checked:
            result=film.choices.rank_videos([c["selected"] for c in self.clips],[self.target],self.store,
                                            boundary=dict(side="next",neighbor=rows[1]))
        self.assertEqual(checked.call_count,2)
        self.assertTrue(all("versions" in a for a in result["assessments"]))
        self.assertEqual(result["comparison_status"],"unverified")
        self.assertEqual(result["best"],"A")
