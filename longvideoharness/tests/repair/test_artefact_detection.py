"""Production prompts have explicit inputs and can be selected without a renderer."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from longvideoharness import Harness
from longvideoharness.diagnostics.commands.scan_episode import scan_main
from longvideoharness.prompts import read_prompt
from longvideoharness.repair.detection.manifest import script_episodes
from longvideoharness.repair.detection.native import item
from longvideoharness.repair.detection.protocol import GROUPS, TAGS, CHECK_CARDS, dimension_name
from longvideoharness.repair.detection.protocol.catalog import (
    ALIASES,
    ARTEFACTS,
    TARGETS,
    describe,
    prompt_path,
)
from longvideoharness.repair.detection.registry import register_findings
from longvideoharness.repair.detection.scanner import run_job
from longvideoharness.repair.detection.scheduler import selection, jobs, job


def clean(task):
    return {
        "results": [
            dict(dimension=dimension_name(c), status="not_detected", reason="ok", findings=[])
            for c in task["cards"]
            if c not in task["na"] and c not in task.get("missing", {})
        ]
    }


class ArtefactTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Harness(self.root)
        self.manifest = self.root / "episode.json"
        self.original = "The key stays with Li."
        self.script = "Li enters.\nLi gives the key to May."
        self.manifest.write_text(
            json.dumps({"episodes": [dict(episode=1, script=self.script, source_text=self.original)]})
        )

    def test_inventory_and_defaults(self):
        self.assertEqual(7, len(ARTEFACTS))
        self.assertEqual(16, sum(map(len, ARTEFACTS.values())))
        self.assertEqual(16, len(TARGETS))
        self.assertEqual(set(TARGETS), set(GROUPS) | set(CHECK_CARDS))
        self.assertEqual(set(GROUPS), selection())
        self.assertEqual((10, 51, 216), (len(GROUPS), len(TAGS), sum(map(len, TAGS.values()))))
        for code in TARGETS:
            path = prompt_path(code)
            self.assertEqual(describe(code)["artefact"], path.parent.name)
            self.assertTrue(path.read_text().strip())
        self.assertEqual(read_prompt("detection", "S1_storyboard"), prompt_path("S1").read_text())
        self.assertEqual(selection(["A2", "REF_USE"]), {"A2"})
        self.assertEqual(selection(artefacts=["intermediate_artefacts"]), {"A1", "A2", "A3"})
        with self.assertRaises(ValueError):
            selection(["bad"])

    def test_old_names_share_one_scan_with_new_codes(self):
        seq = self.store.record("material", "one", {})
        for old, code in ALIASES.items():
            task = job(old, "one", [item("one", "storyboard", seq, text="shot")])
            judge = Mock(return_value=clean(task))
            scan = run_job(self.store, task, judge)
            self.assertEqual(old, scan["data"]["group"])
            self.assertEqual(code, scan["data"]["prompt_id"])
            self.assertEqual(scan["seq"], run_job(self.store, dict(task, group=old), judge)["seq"])
            judge.assert_called_once()

    def test_script_only_and_source_comparison_have_distinct_evidence(self):
        eps = script_episodes(self.store, self.manifest)
        a, b = jobs(eps, groups=["T1", "T2"])
        self.assertEqual(["T1", "T2"], [a["group"], b["group"]])
        judge = Mock(return_value=clean(a))
        run_job(self.store, a, judge)
        prompt, media = judge.call_args.args
        self.assertNotIn(self.original, prompt)
        self.assertNotIn("matched_segments", prompt)
        self.assertEqual([], media)
        evidence = [dict(id=row["id"], observed=row["text"], quote=row["text"]) for row in b["items"][1:]]
        finding = dict(
            subject="Li",
            expected=self.original,
            observation="Li gives away the key",
            severity="major",
            attribution_tags=["source contradiction"],
            evidence=evidence,
        )
        answer = dict(
            results=[
                dict(dimension="Script Fidelity", status="detected", reason="conflict", findings=[finding])
            ]
        )
        scan = run_job(self.store, b, Mock(return_value=answer))
        (problem,) = scan["data"]["problem_instances"]
        self.assertEqual("script", problem["artifact_type"])
        self.assertEqual("script_fidelity", problem["check_id"])
        self.assertIsNone(problem["dimension_id"])
        self.assertEqual(1, len(register_findings(self.store, scan)))
        self.assertEqual(11, problem["localization"][0]["text_span"]["start"])
        self.assertEqual({"script_span", "original_source"}, {r["role"] for r in problem["evidence"]})

    def test_native_script_without_independent_source_skips_judge(self):
        self.store.record("script", "script", dict(episodes=[dict(episode_number=1, content=self.script)]))
        (task,) = jobs(script_episodes(self.store), groups=["T2"])
        judge = Mock()
        scan = run_job(self.store, task, judge)
        judge.assert_not_called()
        self.assertEqual("uncertain", scan["data"]["results"][0]["status"])
        self.assertEqual([], scan["data"]["problem_instances"])

    def test_cli_no_media_or_provider_required(self):
        def invoke(*args):
            out = StringIO()
            with patch("sys.argv", ["scan", *map(str, args)]), redirect_stdout(out):
                scan_main()
            return json.loads(out.getvalue())

        self.assertEqual(16, len(invoke("--list-prompts")))
        args = (self.root, "--manifest", self.manifest, "--plan")
        result = invoke(*args, "--artefacts", "script")
        self.assertEqual({"T1": 1, "T2": 1}, result["counts"])
        self.assertEqual(0, result["frames"])
        self.assertEqual({"T1": 1}, invoke(*args, "--groups", "T1")["counts"])

    def test_preflight_with_no_movie_or_frame_extraction(self):
        from longvideoharness.repair.detection.manifest import load_manifest

        (self.root / "look.png").write_bytes(b"reference")
        (self.root / "key.png").write_bytes(b"shot")
        self.manifest.write_text(
            json.dumps(
                dict(
                    episodes=[
                        dict(
                            episode=1,
                            script=self.script,
                            source_text=self.original,
                            selected_assets=[dict(id="look", media="look.png", brief="Li")],
                            segments=[
                                dict(
                                    id=s,
                                    scene="room",
                                    source=self.script,
                                    storyboard="Li enters",
                                    submitted_prompt="Image 1 shows Li",
                                    attachments=[
                                        dict(
                                            media="key.png",
                                            role="keyframe",
                                            source_asset_ids=["look"],
                                            image_prompt="Li",
                                        )
                                    ],
                                )
                                for s in ("a", "b")
                            ],
                        )
                    ]
                )
            )
        )
        with patch("longvideoharness.repair.detection.manifest.timeline") as timeline:
            episodes = load_manifest(self.store, self.manifest, require_video=False)
            tasks = list(
                jobs(
                    episodes,
                    groups=selection(
                        artefacts=[
                            "script",
                            "storyboard",
                            "intermediate_artefacts",
                            "keyframe",
                            "multiple_keyframes",
                        ]
                    ),
                )
            )
            timeline.assert_not_called()
        self.assertEqual(
            {t["group"] for t in tasks}, {"T1", "T2", "S1", "S2", "A1", "A2", "A3", "I1", "I2", "I3", "MI1"}
        )
        self.assertEqual(1, sum(t["group"] == "A1" for t in tasks))
        for task in tasks:
            scan = run_job(self.store, task, Mock(return_value=clean(task)))
            self.assertEqual(task["group"], scan["data"]["prompt_id"])
            roles = {r["role"] for r in task["items"]}
            if task["group"] == "A2":
                self.assertTrue({"keyframe", "selected_asset"} <= roles)
            if task["group"] == "A3":
                self.assertTrue({"keyframe", "submitted_prompt", "storyboard"} <= roles)
            if task["group"] == "I1":
                self.assertEqual({"keyframe"}, roles)
        self.assertEqual({"A2"}, selection(["REF_USE"], ["intermediate_artefacts"]))
        with self.assertRaises(ValueError):
            selection(["T1"], ["keyframe"])

    def test_fidelity_does_not_accept_a_script_as_its_own_source(self):
        (task,) = jobs(script_episodes(self.store, self.manifest), groups=["T2"])
        row = task["items"][0]
        f = dict(
            subject="Li",
            expected="leaves",
            observation="enters",
            severity="major",
            attribution_tags=["source contradiction"],
            evidence=[dict(id=row["id"], observed="enters", quote="enters")],
        )
        reply = dict(results=[dict(dimension="Script Fidelity", status="detected", findings=[f])])
        with self.assertRaisesRegex(ValueError, "independent source"):
            run_job(self.store, task, Mock(return_value=reply))
