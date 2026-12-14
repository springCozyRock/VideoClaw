"""Small local snapshots exercise the real adapters without private experiments or providers."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from research.harness_replay import history, production, repair_loop
from research.harness_replay.__main__ import evaluate, run_case


class ReplayTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.work = self.root / "work"
        self.saved = self.root / "saved"
        self.saved.mkdir()

    def fixture(self, swap=False):
        looks = ["a", "b"]
        images = [key + ".png" for key in looks]
        characters = [dict(id=k, entity_id=k, selected=p, description="actor " + k)
                      for k, p in zip(looks, images)]
        segment = dict(segment_id="s", episode_number=1, segment_number=1, scene_id="room",
                       generation_mode="multiref2v",
                       visual_plan={"sources": [dict(look_id=k, character_id=k) for k in looks]},
                       shots=[dict(unit_id=f"U{i}", content="action", visible_cast=[dict(entity_id="a")])
                              for i in [1, 2]])
        refs = [dict(id=k, role="entity", brief={"look_id": k}, segment_id="s", selected=p)
                for k, p in zip(looks, images)]
        request = dict(segment_id="s", materials=refs, submitted_prompt="saved",
                       params=dict(reference_image_paths=images[::-1] if swap else images))
        clip = dict(selected="s.mp4", records={"s.mp4": request})
        stages = [{"characters": characters}, {}, {"episodes": [dict(episode_number=1, segments=[segment])]},
                  {"scenes": refs}, {"clips": [clip]}]
        digest = sha256()
        for key, data in zip(history.STAGES, stages):
            blob = json.dumps(data).encode()
            (self.saved / f"{key}.json").write_bytes(blob)
            digest.update(blob)
        return dict(id="fixture", path="saved", sha256=digest.hexdigest(), shots=2, segments=1,
                    anchors={"s/U1": ["a"]}, known_cast=2, eligible_history=1)

    def test_isolated_replay_and_perturbations(self):
        case = self.fixture()
        before = {p.name: p.read_bytes() for p in self.saved.iterdir()}
        with patch("socket.socket.connect", side_effect=AssertionError("Offline only")):
            result = run_case(self.root, self.root, case, "productions", self.work)
        self.assertEqual([], [r["name"] for r in result["checks"] if not r["passed"]])
        self.assertEqual(1, result["coverage"]["nearest_history_hits"])
        self.assertEqual({"intact_request", "drop_image", "swap_images", "drop_text"},
                         {t["name"] for t in result["checks"] if t["source"] == "controlled"})
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.saved.iterdir()})

    def test_neither_a_plan_nor_a_saved_reference_proves_injection(self):
        case = self.fixture()
        case["shot_looks"] = {"s/U1": "a"}
        original = production.propose

        def missing_role(*args, **kwargs):
            seg, rows, ctx = original(*args, **kwargs)
            return seg, rows, dict(ctx, role_slots=[], constraints=[])

        with patch.object(production, "propose", side_effect=missing_role):
            result = run_case(self.root, self.root, case, "productions", self.work)
        self.assertEqual("missing", result["coverage"]["shot_look_channel"]["s/U1"])
        self.assertEqual([], result["coverage"]["legacy_missing_role_text"])
        self.assertEqual(2, len(result["coverage"]["missing_role_text"]))
        self.assertFalse(any(t["met"] for t in result["targets"]))

    def test_historical_request_is_independent_of_materials(self):
        case = self.fixture(swap=True)
        result = run_case(self.root, self.root, case, "productions", self.work)
        self.assertEqual(["submitted_slot_mismatches"], [r["name"] for r in result["checks"] if not r["passed"]])

    def test_unmet_goals_are_separate_from_regression_failures(self):
        case = self.fixture()
        case["shot_looks"] = {"s/U1": "b"}
        result = run_case(self.root, self.root, case, "productions", self.work)
        self.assertTrue(all(r["passed"] for r in result["checks"]))
        self.assertEqual(["look_at_shot/s/U1"], [t["name"] for t in result["targets"] if not t["met"]])

    def test_wrong_version_and_missing_cases_are_errors(self):
        case = self.fixture()
        (self.saved / "storyboard.json").write_text("{}")
        interruption = dict(id="blocked", path="missing", sha256="")
        manifest = dict(productions=[case], interruption=interruption, reviews=[])
        result = evaluate(self.root, self.root, manifest)
        self.assertEqual(["fixture", "blocked"], result["summary"]["errors"])
        self.assertEqual(0, result["summary"]["saved"]["total"])
        self.assertFalse((self.root / "missing").exists())

    def test_recheck_must_target_exact_finding(self):
        path = self.saved / "events.sqlite"
        rows = [(1, "diagnostic_finding", "f", "{}", "[]"),
                (2, "diagnostic_recheck", "r", "{}", "[10,1]")]
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE events(seq, kind, key, data, inputs)")
        db.executemany("INSERT INTO events VALUES(?,?,?,?,?)", rows)
        db.commit()
        db.close()
        case = dict(id="test", pairs=[[1, 2]], requests=[], path="saved/events.sqlite",
                    sha256=sha256(json.dumps(rows).encode()).hexdigest())
        first = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "not linked"):
            history.reviews(self.root, case)
        self.assertEqual(first, path.read_bytes())
        self.assertEqual([path], list(self.saved.iterdir()))

    def test_guard_must_interrupt_submission(self):
        class Host:
            def before_submit(self, context, params):
                return {"status": "blocked"}
        self.assertEqual("not_enforced", production.submission(Host(), 1, {})[0])

    def test_changed_wardrobe_controls(self):
        shot = dict(seq=1, kind="story_event", entities=["character"], data=dict(character_bindings=[dict(seq=7)], summary="unchanged"))
        outcomes = []
        production.costume_probe(shot, lambda name, got, wanted, **kw: outcomes.append(got == wanted))
        self.assertEqual([True, True], outcomes)
        self.assertEqual("unchanged", shot["data"]["summary"])

    def test_regression_and_revocation_in_isolation(self):
        original = dict(dimension="MV-C1", evidence=[dict(id="f", role="frame")],
                        finding=dict(subject="actor", tag="wardrobe", observation="different sleeves",
                                     evidence=[dict(id="f", observed="red")]))
        with patch.dict(os.environ, LONGVIDEOHARNESS_ROOT=str(self.saved)):
            result = repair_loop.run(self.work, original)
            self.assertEqual(str(self.saved), os.environ["LONGVIDEOHARNESS_ROOT"])
        self.assertEqual([], list(self.saved.iterdir()))
        self.assertEqual([True, True, True], [r["passed"] for r in result])
