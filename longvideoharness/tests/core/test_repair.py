import tempfile
import unittest

from longvideoharness import Harness
from longvideoharness.repair import MissingReferenceRepair


class Services:
    def __init__(self, h):
        self.h = h
        self.edits = 0
        self.submissions = 0
        self.ready = True
        self.interrupt = False
        self.recovered = False

    def generate_reference(self, job, edit, resume):
        if resume:
            return None
        self.edits += 1
        return "leaf.png"

    def reselect(self, job, event):
        seq = self.h.record("injected_context","segment",dict(ready=self.ready),inputs=[event["seq"]])
        return dict(ready=self.ready,seq=seq)

    def render_segment(self, job, event, resume):
        if not resume:
            self.submissions += 1
            if self.interrupt:
                raise InterruptedError()
        else:
            self.recovered = True
        return self.h.record("video_result","segment",dict(media="finished"),inputs=[event["seq"]])


class RepairTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.h = Harness(root.name)
        base = self.h.record("reference_version","room",dict(path="cloth.png"))
        self.view = self.h.record("representation","segment/room",dict(look="room",candidates=[base]))
        self.blocked = dict(ready=False,missing=[dict(look="room",requirement="leaf bed")])
        decision = self.h.record("injected_context","segment",self.blocked,inputs=[self.view])
        self.services = Services(self.h)
        self.loop = MissingReferenceRepair(self.h,self.services)
        self.snap = dict(segment=dict(segment_id="segment"))
        self.request = self.loop.enqueue(decision,self.snap)

    def test_restart_after_accepted_and_after_result(self):
        self.services.interrupt = True
        with self.assertRaises(InterruptedError):
            self.loop.run(self.request)
        reopened = MissingReferenceRepair(Harness(self.h.path.parent),self.services)
        # The re-evaluated original board now has a newer decision sequence.
        again = self.h.record("injected_context","segment",self.blocked,inputs=[self.view])
        self.assertEqual(reopened.enqueue(again,self.snap),self.request)
        self.assertEqual(reopened.run(self.request)["data"]["status"],"done")
        reopened.run(self.request)
        self.assertTrue(self.services.recovered)
        self.assertEqual((self.services.edits,self.services.submissions),(1,1))

    def test_rejected_repair_stays_waiting(self):
        self.services.ready = False
        result = self.loop.run(self.request)
        self.assertEqual(result["data"]["status"],"waiting")
        self.assertEqual(self.loop.run(self.request)["seq"],result["seq"])
        self.assertEqual((self.services.edits,self.services.submissions),(1,0))

    def test_uncertain_image_is_not_resubmitted(self):
        key = self.h.get(self.request)["key"]
        self.h.record("reference_edit",key,dict(look="room"),inputs=[self.request])
        result = self.loop.run(self.request)
        self.assertEqual(result["data"]["status"],"waiting")
        self.assertEqual(self.services.edits,0)
