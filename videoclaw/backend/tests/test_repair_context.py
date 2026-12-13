import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from longvideoharness import Harness
from longvideoharness.diagnostics.repair.plan import intent_rows
from longvideoharness.diagnostics.diagnosis.review import decide
from longvideoharness.diagnostics.repair.film import assess_consequences
from longvideoharness.diagnostics.repair.video_choices import live_strategy
from longvideoharness.diagnostics.diagnosis.repair_context import previous_attempts, source_context
from longvideoharness.diagnostics.diagnosis.context_inputs import ContextOverflow, measured_judge


class RepairContextTest(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Harness(tmp.name)

    def test_requirements_do_not_become_originals(self):
        text='[MSVBench shot 2] {"script":{"description":"She waits"},"camera":"Look back slowly"}'
        segment=dict(segment_id="s",shots=[dict(unit_id="u",source_text=text)])
        events=[dict(seq=2,kind="source",key="other/u",data=dict(text=text)),
                dict(seq=3,kind="source",key="s/u",data=dict(text="stale")),
                dict(seq=4,kind="source",key="s/u",data=dict(text=text))]
        rows,missing=source_context(events,segment)
        self.assertEqual([],missing)
        authoritative=intent_rows([dict(id="claim",role="review_requirement",text="new",seq=9),*rows])
        self.assertEqual([(4,text)],[(r["seq"],r["text"]) for r in authoritative])
        self.assertTrue(source_context(events[:2],segment)[1])

    def test_missing_bound_clip_or_frame_stops_before_provider(self):
        memory=mock.Mock(store=self.store)
        review=self.store.record("cue_output_review","s",{})
        with mock.patch("longvideoharness.diagnostics.repair.video_choices.judge",side_effect=AssertionError("unexpected call")):
            _,decision=live_strategy(memory,dict(segment_id="s",shots=[]),dict(submitted_prompt="p",params={}),review,
                    dict(frames=[],results=[dict(id="t",frame_ids=["lost"],observation="red")]),
                    dict(id="t",requirement="green"))
        self.assertEqual("collect_evidence",decision["action"])
        self.assertIn("output_frame/lost",decision["missing"])
        self.assertIn("selected_clip_version",decision["missing"])

    def test_invalid_intent_cannot_fall_through_to_root_cause_guess(self):
        judge=mock.Mock(return_value={})
        result=decide(judge,dict(dimension="V-B1"),dict(verdict="confirmed",facts=[],reason="visible",impact="high"),
                [dict(id="src",seq=1,role="source",text="green")],retry_eligible=True)
        self.assertEqual("collect_evidence",result["strategy"]["action"])
        self.assertEqual(2,judge.call_count)

    def test_same_clip_and_scoped_requirement_only(self):
        st=self.store
        v=st.record("clip_version","clip",{})
        review=st.record("cue_output_review","r",{},inputs=[v])
        for version,scope,change in [(v,"queen","correct robe"),(v,"maid","irrelevant"),(st.record("clip_version","other",{}),"queen","stale")]:
            target=dict(requirement="green",scope=scope)
            plan=st.record("best3_strategy",change,dict(target=target))
            cmd=st.record("best3_video_render",change,{},inputs=[version,review,plan])
            st.record("best3_round_request",change,dict(strategy=dict(change=change)),inputs=[cmd])
            c=st.record("best3_video_candidate",change,{})
            st.record("best3_video_rank",change,dict(ranking=dict(best="A",reason="lost turn")),inputs=[review,c])
        prior=previous_attempts(st,review,"s",dict(requirement="green",scope="queen"))
        self.assertEqual(["correct robe"],[p["attempt"] for p in prior])

    def test_input_receipt_and_budget(self):
        review=self.store.record("cue_output_review","r",{})
        judge=mock.Mock(return_value={})
        send=measured_judge(self.store,review,"intent",judge)
        send("complete",[])
        with self.assertRaises(ContextOverflow):
            send("x"*32001,[])
        self.assertEqual(1,judge.call_count)
        with self.store.connect() as db:
            rows=[json.loads(v[0]) for v in db.execute("select data from events where kind='repair_model_input' order by seq")]
        self.assertEqual("complete",rows[0]["prompt"])
        self.assertNotIn("prompt",rows[1])

    def test_film_batches_remain_complete_and_isolate_oversize(self):
        cards={}
        for i in range(15):
            k=str(i)
            review=self.store.record("cue_output_review",k,dict(results=[dict(id=k,observation="visible",frame_ids=["f"])]))
            cards[k]=(dict(plan=review,review=review,target=dict(id=k,requirement="green"),
                    strategy=dict(change="x"*9500 if i==0 else "fix",fixed="turn",prediction="green",falsifier="red"),
                    duration=10),dict(id=k))
        calls=[]
        def judge(prompt,paths):
            rows=json.loads(prompt.splitlines()[-1]);calls.append(len(rows))
            self.assertTrue(all(r["falsifier"]=="red" and r["evidence"]["frames"]==["f"] for r in rows))
            return dict(rows=[dict(key=r["key"],consequence="visible",risk="bounded",reason="visible") for r in rows])
        with mock.patch("longvideoharness.diagnostics.repair.video_choices.judge",side_effect=judge):
            priority,rows=assess_consequences(self.store,cards)
        self.assertEqual([6,6,2],calls)
        self.assertEqual(15,len(rows))
        self.assertEqual(set(cards)-{"0"},set(priority))

    def test_oversize_named_memory_item_is_an_explicit_gap(self):
        seq=self.store.record("asset","a",dict(summary="x"*10000),entities=["actor"])
        q=self.store.retrieve(task="continuity_review",evidence=[seq],entities=["actor"],budget=500)
        self.assertEqual([],q["items"])
        self.assertEqual([dict(seq=seq,reason="budget")],q["gaps"])

    def test_source_pointer_only_replaces_exact_duplicate(self):
        from longvideoharness.diagnostics.diagnosis.review import ask
        rows=[dict(id="source",role="source",text="verbatim-source"),
              dict(id="board",role="storyboard",text=[dict(source_text="verbatim-source",content="turn"),
                                                       dict(source_text="other-source",content="hold")])]
        send=mock.Mock(return_value={})
        ask(send,"task",rows,lambda _:True)
        prompt=send.call_args.args[0]
        self.assertEqual(1,prompt.count("verbatim-source"))
        self.assertIn("other-source",prompt)
        self.assertIn("source_evidence_id",prompt)
        self.assertIn("verbatim-source",rows[1]["text"][0]["source_text"])
