import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from longvideoharness import Harness
from longvideoharness.diagnostics import pipeline
from longvideoharness.diagnostics.detection.native import filehash, read_episode
from longvideoharness.diagnostics.detection.registry import register_findings
from longvideoharness.diagnostics.detection.scanner import jobs, run_job
from longvideoharness.diagnostics.repair.candidate import assemble
from longvideoharness.diagnostics.repair.video_choices import prepare_text
from longvideoharness.diagnostics.verification.redetect import compare


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg")
class ClosedRepairLoop(unittest.TestCase):
    def test_native_finding_to_verified_private_episode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Harness(root/"session")
            def movie(color):
                path = root/(color+".mp4")
                subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=c="+color+":s=64x64:r=12",
                                "-f","lavfi","-i","sine=frequency=600","-t","1","-pix_fmt","yuv420p",
                                "-c:v","libx264","-c:a","aac",str(path)],check=True)
                return path
            before, after = movie("red"), movie("blue")
            sid = "one"
            script = store.record("script","one",dict(episodes=[dict(episode_number=1,content="Give the letter.")]))
            board = store.record("storyboard_input",sid,dict(segment_id=sid,generation_mode="multiref2v",
                shots=[dict(unit_id="u",content="Hide the letter.",source_text="Give the letter.")]),inputs=[script])
            req = store.record("submitted_request",sid,dict(prompt="Hide the letter.",params={}),inputs=[board])
            clip = store.record("video_result",sid,dict(media=str(before)),inputs=[req])
            episode = store.record("episode_video","1",dict(media=str(before)),inputs=[clip])
            def judge(prompt,paths):
                if "You diagnose one" in prompt:
                    self.assertIn("Generation record", prompt)
                    return dict(status="proposed",origin="Shot 1",hypothesis="The storyboard reverses the action.",
                                facts=[dict(label="Shot 1",fact="It says hide."),dict(label="Script passage 1",
                                      fact="The script requires delivery.")],alternative="Later render error.",reason="Board contradicts script.")
                if "smallest executable change" in prompt:
                    self.assertNotIn("events.sqlite",prompt)
                    return dict(status="proposed",edits=[dict(target="Field 1",evidence=["Shot 1"],
                                before="Hide",after="Give",change="Restore delivery.",necessary_because="Hiding conflicts with delivery.")],
                                test=dict(fixed="Same letter and cast",prediction="Letter delivered",falsifier="Letter hidden"))
                headings = re.findall(r"^## (.+)$",prompt.split("# Detection Rules")[0],re.M)
                self.assertTrue(headings)
                results = [dict(dimension=h,status="not_detected",findings=[]) for h in headings]
                evidence = prompt.rsplit("# Evidence",1)[-1]
                if "Script Event Coverage" in headings and "Hide the letter." in evidence:
                    results[0].update(status="detected",findings=[dict(subject="letter",expected="Give",observation="Hide",
                                      severity="major",attribution_tags=["key event omitted"],
                                      evidence=[dict(id="Passage 1",observed="Give"),dict(id="Shot 1",observed="Hide",quote="Hide the letter.")])])
                return dict(results=results)
            segments = read_episode(store,episode,root)
            task = next(j for j in jobs([segments]) if j["group"]=="S1")
            finding, = register_findings(store,run_job(store,task,judge))
            def render(store,ep,trace,label,data,*,candidate_only):
                self.assertTrue(candidate_only)
                strategy = store.get(trace)["data"]["result"]["strategy"]
                revised,prompt = prepare_text(dict(segment_id=sid,shots=segments[0]["board"]["text"]),
                                               dict(submitted_prompt="Hide the letter."),strategy)
                saved = store.record("best3_round_request","mock",dict(board=revised,prompt=prompt,params={}),inputs=[trace])
                return assemble(store,ep,trace,segments,{sid:dict(media=str(after),sha256=filehash(after),request=saved)},root)
            result = pipeline.close_loop(store,episode,finding,judge,render_candidate=render)["data"]
            self.assertEqual(result["status"],"verified",result)
            from longvideoharness.dreaming.worker import _worker
            _worker.submit(lambda: None).result(timeout=8)
            learned = store.latest("repair_note", f"episode/{episode}/{finding}")
            self.assertEqual("supported", store.get(learned)["data"]["experience"]["outcome"])
            self.assertEqual(result["verification"]["target"],"resolved")
            self.assertEqual(result["diagnosis"]["source_stage"],"storyboard")
            self.assertEqual(store.latest("episode_video","1"),episode)
            self.assertEqual(store.latest("submitted_request",sid),req)
            candidate = read_episode(store,result["candidate"]["episode_version"],root)
            self.assertEqual(candidate[0]["request"]["text"],"Give the letter.")
            self.assertEqual(candidate[0]["board"]["text"][0]["content"],"Give the letter.")
            self.assertEqual(candidate[0]["clip_timeline"]["sha256"],filehash(after))


class VerificationGate(unittest.TestCase):
    def test_regressions_inconclusive_and_persistence(self):
        def scan(seq, status, findings):
            return {("V2","a"):dict(seq=seq,data=dict(items=[dict(id="c",role="output_video",segment="a")],
                    results=[dict(dimension="V-B1",status=status,findings=findings)]))}
        target = dict(subject="letter", attribution_tags=["subject missing"],observation="Absent",
                      problem_id="p1",evidence=[dict(id="c",observed="absent",start_s=0,end_s=1)])
        old = scan(1,"detected",[target])
        for new,expected in [(scan(2,"uncertain",[]),"inconclusive"),(scan(2,"detected",[target]),"failed"),
                             (scan(2,"detected",[dict(target,problem_id="p2",attribution_tags=["extra subject"])]),"failed"),
                             (scan(2,"detected",[dict(target,observation="Not visible")]),"inconclusive"),
                             ({}, "inconclusive"),(scan(2,"not_detected",[]),"verified")]:
            with self.subTest(expected=expected):
                self.assertEqual(compare(old,new,"p1")["status"],expected)
