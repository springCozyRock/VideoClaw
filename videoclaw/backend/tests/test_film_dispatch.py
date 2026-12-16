import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

from longvideoharness import Harness
from longvideoharness.cue_ahead import cue
from core import film_repairs as film
from core.harness_outer import audit,check_case


class FilmDispatch(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.store=Harness(tmp.name)
        self.memory=SimpleNamespace(store=self.store,media=lambda path:str(path))

    def test_concurrent_reservations_duplicate_and_restart(self):
        def reserve(i):
            key=str(i)
            return film.choices.reserve_round(self.store,key,key+"-B","p","prompt",[],segment=key,film="episode-1")
        with ThreadPoolExecutor(max_workers=12) as pool:
            results=list(pool.map(reserve,list(range(12))*2))
        self.assertEqual(5,sum(fresh for seq,fresh in results))
        self.store=Harness(self.root)
        self.assertEqual((None,False),reserve(20))
        self.assertEqual((None,False),film.choices.reserve_round(self.store,"x","x-B","p","prompt",[],segment="x",film="episode-2",limit=0))

    def test_audit_incident_replay(self):
        review=self.store.record("cue_output_review","r",dict(targets=[dict(id="a"),dict(id="b")]))
        self.store.record("best3_video_rank","s",dict(criteria_ids=["a"],ranking={}),inputs=[review])
        case,=audit(self.store)
        self.assertTrue(check_case(self.store.get(case)["data"]["case"]))
        self.assertEqual([],audit(self.store))

    def test_episode_select_and_assemble(self):
        clips=[]
        for i in range(7):
            sid=str(i)
            p=self.root/(sid+".mp4")
            p.write_bytes(b"orig")
            native=dict(submitted_prompt="red",params={"model":"wan-test"})
            version=self.store.record("clip_version",sid,dict(media=str(p)))
            t=dict(id="color",requirement="green")
            review=self.store.record("cue_output_review",sid,dict(targets=[t,dict(id="motion",requirement="turns")],
                results=[dict(id="color",status="conflict",frame_ids=["f"],observation="red")]))
            clip=dict(id=sid,episode=1,selected=str(p),duration=7-i,records={str(p):native})
            ticket=cue(self.store,"test",[review],lambda _,v=review:dict(review=v))
            film.register_review(self.store,dict(segment_id=sid),clip,version,ticket)
            clips.append(clip)
        def strategy(memory,seg,native,review,observed,target):
            return review,dict(action="repair",impact="high",change="correct color",fixed="turn",prediction="green",
                   falsifier="red",edits=[dict(target=dict(field="prompt"),before="red",after="green")])
        def judge(prompt,media):
            cards=json.loads(prompt.split("\n")[-1])
            return dict(rows=[dict(key=c["key"],consequence="marginal" if c["segment"]=="6" else "essential",
                           risk="bounded",reason="story requirement") for c in cards])
        def render(**kw):
            Path(kw["save_path"]).write_bytes(b"candidate")
        rank=dict(best="B",resolved=True,reason="ok",presentation_order=[0,1],versions={"A":{"R1":{"verdict":"conflict"}}})
        with mock.patch.object(film.choices,"live_strategy",side_effect=strategy),mock.patch.object(film.choices,"judge",side_effect=judge),mock.patch.object(film.choices,"rank_videos",return_value=rank),mock.patch("models.video_client.VideoClient.generate_video",side_effect=render) as gen,mock.patch("core.production_media.usable_video",side_effect=lambda p:Path(p).is_file()):
            film.dispatch_films(self.memory,clips,{})
            self.assertEqual(5,gen.call_count)
            film.dispatch_films(self.memory,clips,{})
            self.assertEqual(5,gen.call_count)
            chosen=[film.choices.assembly_choice(self.store,c)[0]!=c["selected"] for c in clips]
            self.assertEqual([False,True,True,True,True,True,False],chosen)
