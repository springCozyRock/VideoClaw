import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from core import repair_experience as ex
from longvideoharness import Harness
from longvideoharness.diagnostics.diagnosis.review import decide


class RepairExperienceTest(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        env=mock.patch.dict(os.environ, LONGVIDEOHARNESS_ROOT=tmp.name, VIDEOCLAW_REPAIR_EXPERIENCE="on")
        env.start()
        self.addCleanup(env.stop)
        self.store=Harness(self.root/"story2")
        self.seg=dict(generation_mode="multiref2v")
        self.native=dict(params=dict(model="wan3.0-video"))
        self.target=dict(requirement="A green garment and an intentional turn", dimension="V-C1")
        self.rows=[dict(id="submitted",seq=1,role="submitted_prompt",text="red garment"),
                   dict(id="source",seq=2,role="source",text="green garment and turn")]
        self.test=dict(fixed="turn",prediction="green robe",falsifier="red robe")
        self.edit=dict(target="T1",change="fix garment color",necessary_because="text conflicts",
                       evidence=["submitted","source"],before="red",after="green")
        self.d=dict(status="proposed",earliest=dict(id="submitted",observation="red request"),
                hypothesis="wrong garment in prompt",alternative="generator error",edits=[self.edit],test=self.test,
                facts=[dict(id="submitted",fact="red garment"),dict(id="source",fact="green garment")],
                abandon_if="the original authorizes a change")
        self.sig=ex.signature(self.seg,self.native,self.target,self.d,self.rows)

    def test_verified_pair_survives_across_sessions_and_wrong_stage_is_excluded(self):
        first=Harness(self.root/"story1")
        rank=dict(comparison_status="verified",presentation_order=[1,0],
                  versions={"A":{"R1":{"verdict":"match"},"R2":{"verdict":"conflict"}},
                            "B":{"R1":{"verdict":"conflict"}}},
                  comparisons={"B>A":{"regression":"major","reason":"turn lost"}})
        item=ex.trial(self.sig,self.d,dict(change="fix color",fixed="turn"),rank,"R1",1)
        self.assertEqual(('match','counterexample'),(item['target_verdict'],item['outcome']))
        first.record('best3_video_rank','B',dict(experience=item))
        self.assertEqual([item['method']],[v['method'] for v in ex.lookup(self.store,self.sig)])
        self.assertFalse(ex.lookup(self.store,dict(self.sig,stage="reference_image")))
        self.assertIsNone(ex.trial(self.sig,self.d,{},dict(rank,comparison_status="unverified"),"R1",1))
        rank['versions']['A']['R2']['verdict']='match'
        rank['comparisons']['B>A']['regression']='none'
        self.assertEqual('supported',ex.trial(self.sig,self.d,dict(change='color plus turn',fixed='setting'),rank,'R1',1)['outcome'])

    def run_decision(self, decision, invalid=False):
        review=dict(verdict="confirmed",reason="red",facts=self.d["facts"],impact="high")
        idx=self.store.record("cue_output_review","s",{})
        prompts=[]
        def judge(prompt, paths):
            prompts.append(prompt)
            if 'Choose the intervention AFTER' in prompt:
                reply=dict(decision=decision,used=['harness_opt_20261208/blind-review'],
                           current_facts=['source'],reason='preserve source action when changing color')
                if decision=='revise':
                    reply.update(test=self.test,edits=[dict(self.edit,before='blue' if invalid else 'red',
                                    after='green and turn')],abandon_if=self.d['abandon_if'])
                return reply
            if 'Predict the resulting state' in prompt:
                return dict(satisfies=True,reason="both supported")
            if 'Establish the applicable' in prompt:
                return dict(state='grounded',requirement='green and turn',reason='original task',
                            quotes=[dict(id='source',quote='green garment')])
            return self.d.copy()
        def select(d,options,valid):
            return ex.consult(self.store,idx,self.seg,self.native,self.target,d,self.rows,options,valid,judge)
        result=decide(judge,dict(dimension='V-C1',pre_repair_decision=True),review,self.rows,
                      retry_eligible=False,select_strategy=select)
        self.assertTrue(all('historical_trials' not in p for p in prompts if 'Choose the intervention AFTER' not in p))
        return result

    def test_revise_defer_and_invalid_literal(self):
        self.assertEqual('green and turn',self.run_decision('revise')['strategy']['edits'][0]['after'])
        self.assertEqual('collect_evidence',self.run_decision('collect_evidence')['strategy']['action'])
        self.assertEqual('green',self.run_decision('revise',invalid=True)['strategy']['edits'][0]['after'])

    def test_disabled_retains_original_plan(self):
        with mock.patch.dict(os.environ,VIDEOCLAW_REPAIR_EXPERIENCE='off'):
            r=self.run_decision('revise')
        self.assertEqual([],r['experience']['retrieved'])
        self.assertEqual('green',r['strategy']['edits'][0]['after'])
