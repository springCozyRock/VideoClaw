"""Real segment orchestration, fake providers, isolated stores."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from core import production_media
from core.harness_hooks import adapter_for
from integrations.longvideoharness import submission
from longvideoharness import Harness
from longvideoharness.repair.planning.attempt_budget import AdmissionDenied, snapshot
from longvideoharness.repair.planning import film


class Production(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.root)
        self.data = dict(
            session_id="run",
            llm_model="fake",
            vlm_model="fake",
            repair_policy="on",
            video_generation_mode="segment",
            video_model="wan-test",
            image_t2i_model="mock",
        )
        self.env = mock.patch.dict(
            os.environ,
            LONGVIDEOHARNESS_ROOT=str(self.root),
            LONGVIDEOHARNESS_MEMORY="",
            LONGVIDEOHARNESS_POLICY="",
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.store = adapter_for(self.data).store
        self.seg = dict(
            segment_id="s",
            scene_id="room",
            generation_mode="multiref2v",
            segment_number=1,
            total_duration=2,
            shots=[dict(unit_id="u", content="red", source_text="green", duration=2)],
        )
        self.art = {
            "storyboard": {"episodes": [{"episode_number": 1, "segments": [self.seg]}]},
            "reference_generation": {"scenes": []},
        }
        self.agent = mock.Mock()
        self.agent._get_style_prompt.return_value = "realistic"
        self.agent._video_base.return_value = str(self.root / "video")
        self.agent._session_artifacts.return_value = self.art
        for name, options in (
            (
                "core.production_media.video_request",
                dict(return_value=("red", dict(model="wan-test", duration=2))),
            ),
            ("core.production_media.timeline", dict(return_value="red")),
            (
                "core.production_media.usable_video",
                dict(side_effect=lambda path: bool(path and Path(path).is_file())),
            ),
            ("longvideoharness.adapters.videoclaw.schedule", {}),
            ("models.video_client.VideoClient.generate_video", dict(side_effect=self.render)),
        ):
            patch = mock.patch(name, **options)
            self.paid = patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def render(**kw):
        Path(kw["save_path"]).write_bytes(b"fake video")

    def submit(self, **iv):
        result = production_media.videos(self.agent, self.data, iv)
        self.art["video_generation"] = result["payload"]
        return result["payload"]["clips"][0]

    def test_manual_and_primary(self):
        a = self.submit()["selected"]
        self.submit()
        self.submit(regenerate_clips=["s"])
        self.submit(selected_clips={"s": a})
        self.submit(regenerate_clips=["s"])
        with self.assertRaises(AdmissionDenied):
            self.submit(regenerate_clips=["s"])
        self.assertEqual(3, self.paid.call_count)
        self.assertEqual(3, snapshot(self.store, "video", "s").used)
        self.agent._generate_video_with_doctor.assert_not_called()

    def test_replayed_manual_id_never_overwrites_a_later_selection(self):
        a = self.submit()["selected"]
        b = self.submit(regenerate_clips=["s"], operation_id="click")["selected"]
        self.assertNotEqual(a, b)
        self.submit(selected_clips={"s": a})
        replay = self.submit(regenerate_clips=["s"], operation_id="click")
        self.assertEqual(a, replay["selected"])
        self.assertEqual(2, self.paid.call_count)

    def test_recover_reference_already_written(self):
        from integrations.longvideoharness.executor import ProductionServices
        from longvideoharness.repair.planning.attempt_budget import reserve
        from PIL import Image

        services = ProductionServices(adapter_for(self.data))
        job = dict(key="job", data={"settings": self.data})
        folder = services.directory(job, "image")
        source = self.store.record("asset", "look", dict(sha256="abc"))
        reserve(self.store, "image", "look", "reference/job", origin="missing_reference", history=1, limit=3)
        path = folder / "result.png"
        Image.new("RGB", (8, 8)).save(path)
        for _ in range(2):
            self.assertEqual(
                str(path.resolve()), services.generate_reference(job, dict(look="look", source=source), True)
            )
        self.assertEqual((), snapshot(self.store, "image", "look").pending)
        self.assertEqual(2, snapshot(self.store, "image", "look").used)

    def test_gate_mode_cannot_be_switched_on_resume(self):
        os.environ.pop("LONGVIDEOHARNESS_ROOT")
        data = dict(self.data, production_gate=str(self.root / "gate"))
        submission.runtime(data)
        with self.assertRaisesRegex(ValueError, "policy changed"):
            submission.runtime(dict(data, repair_policy="off"))

    def test_pending_receipt_blocks_new_draw(self):
        self.paid.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.submit()
        with self.assertRaises(AdmissionDenied):
            self.submit(regenerate_clips=["s"])
        self.assertEqual(1, self.paid.call_count)

    def test_policy_pinned(self):
        submission.runtime(self.data)
        with self.assertRaisesRegex(ValueError, "policy changed"):
            submission.runtime(dict(self.data, repair_policy="off"))

    def test_images_recheck_and_dedup(self):
        client = mock.Mock()

        def draw(**kwargs):
            path = Path(kwargs["save_dir"]) / f"{client.generate_image.call_count}.png"
            path.write_bytes(b"mock")
            return [str(path)]

        client.generate_image.side_effect = draw

        def make(key):
            row = dict(id=key, name="frame")
            production_media.make_image(
                self.agent, self.data, client, row, "reference", "frame_visual", "eval_frame", "frame", []
            )
            return row

        with mock.patch.object(
            production_media, "render", side_effect=lambda *a, **kw: str(kw.get("feedback", ""))
        ):
            with mock.patch.object(production_media, "review_json", side_effect=TimeoutError()):
                for _ in range(2):
                    self.assertFalse(make("needs_review")["selected"])
            self.assertEqual(1, client.generate_image.call_count)
            with mock.patch.object(
                production_media,
                "review_json",
                return_value=dict(
                    is_acceptable=False, blocking=True, suggested_fix="correct face", candidate=1, usable=True
                ),
            ):
                self.assertFalse(make("face")["selected"])
            self.assertEqual(2, snapshot(self.store, "image", "face").used)
            with mock.patch.object(production_media, "review_json", return_value=dict(is_acceptable=True)):
                self.assertEqual(make("good")["selected"], make("good")["selected"])
            self.assertEqual(1, snapshot(self.store, "image", "good").used)

    def test_shadow_only_records_advice_and_leaves_native_generation_unchanged(self):
        os.environ.pop("LONGVIDEOHARNESS_ROOT")
        stats = []
        for policy in ("off", "shadow"):
            self.art.pop("video_generation", None)
            self.data.update(production_gate=str(self.root / policy), repair_policy=policy)
            self.agent._video_base.return_value = str(self.root / policy / "video")
            store = Harness(self.root / policy / "evidence")
            event = store.record("production_input", "s", {})
            issue = dict(
                problem_id="p",
                artifact_version_id="a",
                dimension_id="V-D4",
                attribution_tags=["action not performed"],
                subject="actor",
                severity="major",
                localization=[dict(segment_id="s")],
                evidence=[dict(event_seq=event)],
                expected="green",
                observed="red",
            )
            self.paid.reset_mock()
            with (
                mock.patch("core.production_gate.clip_checks", side_effect=[[issue], []]) as checks,
                mock.patch.object(film.choices, "judge") as judge,
            ):
                clip = self.submit()
                judge.assert_not_called()
            stats.append(
                (
                    [c.kwargs["prompt"] for c in self.paid.call_args_list],
                    clip["selected"] == clip["production_check"]["candidate"],
                    checks.call_count,
                )
            )
            self.assertEqual(policy == "shadow", bool(store.latest("repair_triage", "s")))
        self.assertEqual(stats[0], stats[1])

    def test_fifth_failed_keyframe_remains_blocked_after_spec_change(self):
        self.data["keyframe_limit"] = 5
        client = mock.Mock()

        def draw(**kwargs):
            path = Path(kwargs["save_dir"]) / f"{client.generate_image.call_count}.png"
            path.write_bytes(b"mock")
            return [str(path)]

        client.generate_image.side_effect = draw

        def verdict(prompt, attachments, data):
            return dict(
                is_acceptable=False,
                blocking=True,
                suggested_fix=str(client.generate_image.call_count),
                candidate=1,
                usable=True,
            )

        with (
            mock.patch.object(
                production_media, "render", side_effect=lambda *a, **kw: str(kw.get("feedback", ""))
            ),
            mock.patch.object(production_media, "review_json", side_effect=verdict),
        ):
            for brief in ("first", "changed"):
                row = dict(id="face", name="frame")
                production_media.make_image(
                    self.agent, self.data, client, row, "reference", "frame_visual", "eval_frame", brief, []
                )
                self.assertFalse(row["selected"])
        self.assertEqual(5, client.generate_image.call_count)
        self.assertEqual(5, snapshot(self.store, "image", "face").used)

    def test_native_target_and_redetection(self):
        os.environ.pop("LONGVIDEOHARNESS_ROOT")
        self.data["production_gate"] = str(self.root / "gate")
        store = Harness(self.root / "gate" / "evidence")
        evidence = store.record("production_input", "s", {})
        issue = dict(
            problem_id="p",
            artifact_version_id="a",
            dimension_id="V-D4",
            attribution_tags=["action not performed"],
            subject="actor",
            severity="major",
            localization=[dict(segment_id="s")],
            evidence=[dict(event_seq=evidence)],
            expected="green",
            observed="red",
        )

        def strategy(memory, seg, native, review, observed, target, **kw):
            req = next(e["seq"] for e in store.lineage(review) if e["kind"] == "video_attempt")
            edit = dict(target=dict(field="prompt", segment="s", seq=req), before="red", after="green")
            proposal = dict(
                action="repair",
                impact="high",
                change="change color",
                fixed="turn",
                prediction="green",
                falsifier="red",
                edits=[edit],
            )
            result = dict(
                hypothesis="incorrect color in request",
                review=dict(verdict="confirmed", impact="high"),
                earliest=dict(id="request"),
                strategy=proposal,
            )
            seq = store.record(
                "best3_strategy",
                "p",
                dict(
                    target=target,
                    decision=result,
                    items=[dict(id="request", role="submitted_prompt", seq=req)],
                ),
                inputs=[review],
            )
            return seq, proposal

        def assess(prompt, media):
            (card,) = json.loads(prompt.split("\n")[-1])
            return dict(
                rows=[dict(key=card["key"], risk="bounded", consequence="essential", reason="required")]
            )

        rank = dict(
            best="B",
            resolved=True,
            presentation_order=[0, 1],
            comparison_status="verified",
            versions={"A": {"R1": {"verdict": "conflict"}}, "B": {"R1": {"verdict": "match"}}},
            comparisons={"A>B": {"regression": "none"}},
        )
        with (
            mock.patch("core.production_gate.clip_checks", side_effect=[[issue], [issue]]),
            mock.patch("integrations.longvideoharness.quality.frames", side_effect=lambda p, _: [(0, p)]),
            mock.patch.object(film.choices, "live_strategy", side_effect=strategy),
            mock.patch.object(film.choices, "judge", side_effect=assess),
            mock.patch.object(film.choices, "rank_videos", return_value=rank),
        ):
            clip = self.submit()
            self.submit()
        self.assertEqual(2, self.paid.call_count)
        self.assertEqual(clip["production_check"]["original"], clip["selected"])
        self.assertEqual("CONTEXT_ERROR", store.get(store.latest("repair_decision", "s"))["data"]["cause"])
        self.assertEqual(2, snapshot(store, "video", "s").used)
        self.assertEqual("green", self.paid.call_args.kwargs["prompt"])

    def test_verified_patch_with_real_planner_and_dream(self):
        os.environ.pop("LONGVIDEOHARNESS_ROOT")
        self.data["production_gate"] = str(self.root / "native")
        store = Harness(self.root / "native" / "evidence")
        evidence = store.record("production_input", "s", {})
        problem = dict(
            problem_id="p",
            artifact_version_id="a",
            dimension_id="V-B1",
            attribution_tags=["wrong subject colour"],
            subject="shirt",
            severity="major",
            localization=[dict(segment_id="s")],
            evidence=[dict(event_seq=evidence)],
            expected="green",
            observed="red",
        )

        def judge(prompt, media):
            if "证据：" not in prompt:
                (card,) = json.loads(prompt.split("\n")[-1])
                return dict(
                    rows=[dict(key=card["key"], risk="bounded", consequence="essential", reason="required")]
                )
            source = "source-" + str(store.latest("source", "s/u"))
            if "Subject:" in prompt:
                return dict(
                    state="grounded",
                    requirement="green",
                    reason="in source",
                    quotes=[dict(id=source, quote="green")],
                )
            if "核查问题" in prompt:
                return dict(
                    observation_status="observed",
                    requirement_status="violated",
                    impact="high",
                    impact_reason="identity",
                    reason="red not green",
                    facts=[dict(id="0.000s", fact="shirt red"), dict(id=source, fact="green")],
                )
            if '"targets"' in prompt:
                return dict(
                    status="proposed",
                    earliest=dict(id="submitted"),
                    hypothesis="wrong request",
                    alternative="sampling error",
                    abandon_if="shirt is green",
                    test=dict(fixed="motion", prediction="green", falsifier="red"),
                    edits=[
                        dict(
                            target="T3",
                            before="red",
                            after="green",
                            change="color",
                            necessary_because="specified",
                            evidence=["submitted", source],
                        )
                    ],
                    facts=[dict(id="submitted", fact="red"), dict(id=source, fact="green")],
                )
            return dict(satisfies=True, reason="preserves action")

        rank = dict(
            best="B",
            resolved=True,
            presentation_order=[0, 1],
            comparison_status="verified",
            versions={"A": {"R1": {"verdict": "conflict"}}, "B": {"R1": {"verdict": "match"}}},
            comparisons={"A>B": {"regression": "none"}},
        )
        with (
            mock.patch("core.production_gate.clip_checks", side_effect=[[problem], []]),
            mock.patch("integrations.longvideoharness.quality.frames", side_effect=lambda p, _: [(0, p)]),
            mock.patch.object(film.choices, "judge", side_effect=judge),
            mock.patch.object(film.choices, "rank_videos", return_value=rank),
            mock.patch.object(Harness, "schedule_dream"),
        ):
            clip = self.submit()
        with store.connect() as db:
            log = db.execute(
                "SELECT kind,data FROM events WHERE kind IN ('film_review_error','repair_stop','repair_decision','film_action')"
            ).fetchall()
        self.assertEqual(2, self.paid.call_count, [tuple(x) for x in log])
        self.assertEqual(clip["production_check"]["candidate"], clip["selected"])
        while store.dream()["processed"]:
            pass
        with store.connect() as db:
            note = db.execute("SELECT data FROM events WHERE kind='repair_note'").fetchone()
        self.assertEqual("supported", json.loads(note[0])["experience"]["outcome"])
        usage = self.art["video_generation"]["draw_usage"]
        self.assertEqual(4, usage["requested_video_seconds"]["rendered"])
        self.assertEqual(1, usage["comparisons"]["target_improved"])
