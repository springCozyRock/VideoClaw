from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest

from longvideoharness import Harness
from longvideoharness.cue_ahead import cue, consume


class CueAheadTest(unittest.TestCase):
    def test_duplicate_and_reopened_dependencies(self):
        with TemporaryDirectory() as folder:
            store = Harness(Path(folder))
            started, release = Event(), Event()
            calls = []
            def check(key):
                calls.append(key)
                started.set()
                self.assertTrue(release.wait(5))
                return {"version":1}
            first = cue(store,"check",["version1"],check)
            self.assertTrue(started.wait(5))
            same = cue(store,"check",["version1"],check)
            release.set()
            self.assertEqual(consume(store,first,"s1"),consume(store,same,"s2"))
            again = cue(Harness(folder),"check",["version1"],check)
            self.assertEqual(consume(store,again,"s3"),{"version":1})
            self.assertEqual(len(calls),1)
            other = cue(store,"check",["version2"],lambda _:{"version":2})
            self.assertEqual(consume(store,other,"s4"),{"version":2})

    def test_consumer_can_claim_queued_dependency(self):
        with TemporaryDirectory() as folder:
            store = Harness(folder)
            release = Event()
            jobs = [cue(store,"busy",[i],lambda _:{"ok":release.wait(5)}) for i in range(3)]
            try:
                target = cue(store,"urgent",[1],lambda _:{"early":not release.is_set()})
                self.assertEqual(consume(store,target,"s1"),{"early":True})
            finally:
                release.set()
                for job in jobs:
                    consume(store,job,"finish")

    def test_later_artifact_can_finish_during_provider_wait(self):
        with TemporaryDirectory() as folder:
            store = Harness(folder)
            accepted, finished = Event(), Event()
            def provider():
                accepted.set()
                finished.wait(5)
            generation = Thread(target=provider)
            generation.start()
            try:
                self.assertTrue(accepted.wait(5))
                check = cue(store,"check",["late artifact"],lambda _:{"ok":True})
                self.assertTrue(check[1].result(2))
                self.assertTrue(generation.is_alive())
                self.assertEqual(consume(store,check,"next segment"),{"ok":True})
            finally:
                finished.set()
                generation.join(5)
