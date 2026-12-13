import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from longvideoharness import Harness


class Subscriptions(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = root.name
        self.h = Harness(root.name)

    def test_scope_start_modes_and_reopen(self):
        first = self.h.record("asset","room",{"version":1})
        got = []
        sub = self.h.subscribe("images",got.append,kinds="asset")
        self.h.record("note","n",{})
        second = self.h.record("asset","room",{"version":2}, inputs=[first])
        self.assertEqual(1,sub.drain())
        self.assertEqual((second,[first]),(got[0]["seq"],got[0]["inputs"]))
        self.assertEqual(0,Harness(self.root).subscribe("images",got.append,kinds=["asset"],start="beginning").drain())
        other = self.h.subscribe("archive",got.append,kinds=["asset"],start="beginning")
        self.assertEqual(2,other.drain())
        with self.assertRaises(ValueError):
            self.h.subscribe("images",got.append,kinds=["note"])

    def test_retry_ack_and_callback_write(self):
        seqs = [self.h.record("asset",str(i),{}) for i in range(3)]
        got = []
        def flaky(event):
            got.append(event["seq"])
            self.h.record("note","seen/"+str(event["seq"]),{},inputs=[event["seq"]])
            if len(got)==2:
                raise RuntimeError("retry")
        with self.assertRaises(RuntimeError):
            self.h.subscribe("worker",flaky,kinds="asset",start="beginning").drain()
        sub = Harness(self.root).subscribe("worker",flaky,kinds="asset")
        self.assertEqual(2,sub.drain())
        self.assertEqual([seqs[0],seqs[1],seqs[1],seqs[2]],got)

    def test_parallel_consumers_and_live_writer(self):
        seqs = [self.h.record("video_result",str(i),{}) for i in range(10)]
        got = []
        def register():
            return self.h.subscribe("clips",lambda e:got.append(e["seq"]),start="beginning")
        a,b = register(),register()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(10,sum(pool.map(lambda sub:sub.drain(),[a,b])))
            self.assertEqual(seqs,got)
            stop = threading.Event()
            def handler(event):
                got.append(event["seq"])
                stop.set()
            live = self.h.subscribe("live",handler)
            worker = pool.submit(live.run,stop,0.01)
            try:
                seq = Harness(self.root).record("video_result","live",{})
                self.assertTrue(stop.wait(2))
                self.assertEqual(seq,got[-1])
            finally:
                stop.set()
            worker.result()
