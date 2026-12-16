"""Offline regression cases for director planning, never requiring a render."""

import json
from unittest.mock import patch

import pytest

from core.agents.storyboard_agent import StoryboardAgent
from core.director import route
from core.production import capabilities, design_episode, plan_episode, read_json
from core.storyboard_contract import bind_shots


def direction(uid, fact="Lid stays open"):
    return dict(
        shot_slots={uid: dict(content="Hold on the latch.", duration=4)},
        exit_state={"desk": fact},
        generation_mode="multiref2v",
        visual_plan=dict(sources=[dict(look_id="desk", purpose="desk layout")]),
    )


def episode_fixture():
    scenes = [
        dict(
            scene_id="a",
            assets=["desk"],
            content="<action>Open the lid.</action>\n<action>Look inside.</action>",
        ),
        dict(scene_id="b", assets=["desk"], content="<action>Wait.</action>"),
    ]
    episode = dict(episode_number=1, act_title="Letter", content="A letter", scenes=scenes)
    script = dict(
        characters=[], settings=[], asset_catalog={"desk": dict(name="Desk", group="settings")}
    )
    data = dict(session_id="case", llm_model="mock", video_model="wan3.0-video")
    plan = dict(
        episode_target_duration_s=None,
        segments=[
            # Keep two same-scene segments for checkpoint tests by exceeding one request.
            dict(scene_id=s, unit_ids=[u], target_duration_s=16 if s == "a" else 4)
            for s, u in (("a", "U001"), ("a", "U002"), ("b", "U001"))
        ],
    )
    return data, episode, script, plan


def test_fixed_slots_and_duplicate_json_keys():
    with pytest.raises(ValueError, match="Duplicate"):
        read_json('{"shot_slots":{"U001":{},"U001":{}}}', unique=True)
    answer = direction("U002")
    answer["shot_slots"]["U001"] = dict(content="First", duration=2, speech=["invented"])
    shots = bind_shots(answer, ["U001", "U002"])["shots"]
    assert [s["unit_id"] for s in shots] == ["U001", "U002"]
    assert "speech" not in shots[0]
    with pytest.raises(ValueError):
        bind_shots(direction("U001"), ["U001", "U002"])


def test_story08_duplicate_unit_recovers_without_dropping_panels(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data, ep, script, plan = episode_fixture()
    ep["scenes"] = ep["scenes"][1:]
    plan["segments"] = plan["segments"][2:]
    bad = dict(
        shots=[dict(unit_id="U001", content="Wait.", duration=1)] * 4, visual_plan=dict(sources=[])
    )
    good = direction("U001")
    good.update(generation_mode="grid2v", route_evidence=proof("loose_sequence", "Wait"))
    good["visual_plan"].update(
        reading_order="left to right",
        panels=[dict(unit_id="U001", visual_beat=f"view {n}") for n in range(4)],
    )
    data["production_gate"] = str(tmp_path)
    with (
        patch("core.production_gate.storyboard", return_value=[]),
        patch(
            "core.production.ask", side_effect=[plan, bad, good, dict(issues=[], patches=[])]
        ) as ask,
    ):
        board = design_episode(StoryboardAgent(), data, ep, script, "")
    repaired = ask.call_args_list[2].kwargs["scene"]
    assert "shot_slots" in repaired["validation_error"]
    assert list(repaired["shot_slots"]) == ["U001"]
    (seg,) = board["segments"]
    assert [s["unit_id"] for s in seg["shots"]] == ["U001"]
    assert len(seg["visual_plan"]["panels"]) == 4
    assert board["planning"]["seg_01_01"]["attempts"] == 2


def test_interruption_resumes_at_failed_segment_and_resets_on_scene_cut(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data, ep, script, plan = episode_fixture()
    with patch("core.production.ask", side_effect=[plan, direction("U001"), RuntimeError("stop")]):
        with pytest.raises(RuntimeError, match="stop"):
            design_episode(StoryboardAgent(), data, ep, script, "")
    with patch(
        "core.production.ask",
        side_effect=[direction("U002"), direction("U001"), dict(issues=[], patches=[])],
    ) as ask:
        board = design_episode(StoryboardAgent(), data, ep, script, "")
    assert [c.args[3] for c in ask.call_args_list] == [
        "segment_design",
        "segment_design",
        "staging_continuity",
    ]
    same, change, _ = ask.call_args_list
    assert (
        same.kwargs["scene"]["direction"]["previous_plan"]["exit_state"]["desk"] == "Lid stays open"
    )
    assert change.kwargs["scene"]["direction"]["previous_plan"] is None
    assert board["planning"]["seg_01_01"] == {"attempts": 0, "cache_hit": True}
    assert board["planning"]["seg_01_02"] == {"attempts": 1, "cache_hit": False}
    with patch("core.production.ask", side_effect=AssertionError("cache miss")):
        replay = design_episode(StoryboardAgent(), data, ep, script, "")
    assert replay["segments"] == board["segments"]


def proof(constraint, quote="letter"):
    return dict(
        constraint=constraint,
        unit_id="U001",
        source_quote=quote,
        reference_gap="The seal aligns with the notch only at contact.",
        tradeoff="One anchor limits motion but keeps the reveal legible.",
    )


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        (None, "missing_evidence"),
        (proof("both_endpoints"), "constraint_mismatch"),
        (proof("precise_moment", "unrelated"), "unverified_source"),
        (proof("precise_moment"), "supported_constraint"),
    ],
)
def test_routing_requires_source_and_specific_visual_constraint(evidence, expected):
    seg = direction("U001")
    seg.update(generation_mode="keyframe2v", route_evidence=evidence)
    seg["visual_plan"]["keyframes"] = [
        dict(unit_id="U001", moment="Turn", visible_state="Seal aligned")
    ]
    route(seg, [dict(unit_id="U001", text="Read the letter.")], {})
    assert seg["routing"]["reason"] == expected
    chosen = expected == "supported_constraint"
    assert seg["generation_mode"] == ("keyframe2v" if chosen else "multiref2v")
    assert ("keyframes" in seg["visual_plan"]) == chosen
    assert seg["visual_plan"]["sources"][0]["look_id"] == "desk"


def test_wan_reference_video_precludes_strict_endpoint_binding():
    seg = direction("U001")
    seg.update(generation_mode="fflf2v", route_evidence=proof("both_endpoints"))
    seg["visual_plan"].update(first_frame="envelope", last_frame="letter")
    route(seg, [dict(unit_id="U001", text="Open the letter.")], dict(video_references=[{}]))
    assert seg["routing"]["reason"] == "endpoint_binding_unavailable"
    assert seg["generation_mode"] == "multiref2v"


def test_overloaded_cast_splits_only_on_unit_boundary():
    data, ep, script, _ = episode_fixture()
    data["episode_target_duration_s"] = 8
    ep["scenes"] = ep["scenes"][:1]
    ep["scenes"][0].update(source_setting_id="room", shot_ids=["shot_001", "shot_002"])
    plan = dict(
        episode_target_duration_s=8,
        segments=[dict(scene_id="a", unit_ids=["U001", "U002"], target_duration_s=8)],
    )

    def cast(scene, units, characters):
        for i, unit in enumerate(units):
            unit["visible_cast"] = [dict(entity_id=str(i), name=f"Person {i}")]

    caps = capabilities(data)
    caps["max_images"] = 1
    with (
        patch("core.production.bind_msv_shot_cast", side_effect=cast),
        patch("core.production.ask", return_value=plan) as ask,
    ):
        _, plans, seconds = plan_episode(StoryboardAgent(), data, ep, script, caps)
    assert ask.call_args.kwargs["scenes"][0]["units"][0]["visible_cast"][0]["name"] == "Person 0"
    assert [p["unit_ids"] for p in plans] == [["U001"], ["U002"]]
    assert sum(p["target_duration_s"] for p in plans) == seconds


def test_bad_cache_recomputes_only_affected_slot_and_model_change_invalidates(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    data, ep, script, plan = episode_fixture()
    answers = [
        plan,
        direction("U001"),
        direction("U002"),
        direction("U001"),
        dict(issues=[], patches=[]),
    ]
    with patch("core.production.ask", side_effect=answers):
        board = design_episode(StoryboardAgent(), data, ep, script, "")
    entries = (tmp_path / "code/result/production_steps/case/storyboard").glob("*.json")
    (target,) = [p for p in entries if "U002" in json.loads(p.read_text()).get("shot_slots", {})]
    target.write_text("{")
    with patch("core.production.ask", side_effect=[direction("U002")]) as ask:
        replay = design_episode(StoryboardAgent(), data, ep, script, "")
    assert ask.call_count == 1
    assert replay["planning"]["seg_01_02"]["invalid_cache"]
    assert replay["segments"] == board["segments"]
    with patch("core.production.ask", side_effect=answers) as ask:
        design_episode(StoryboardAgent(), dict(data, llm_model="updated"), ep, script, "")
    assert ask.call_count == 5


def test_usage_counts_versions_once_and_marks_incomplete_history():
    from core.production_report import video_usage

    initial = dict(params=dict(model="wan3.0-video", duration=8))
    clip = dict(
        records={"a": initial, "b": initial},
        versions=["a", "b", "unknown"],
        production_check=dict(candidate="b", selected="a"),
    )
    report = video_usage([clip, clip])
    assert report["gate_retries"] == 1 and report["gate_accepted"] == 0
    assert report["gate_rejected_seconds"] == 8
    assert report["requested_seconds"] == 16 and report["unknown_duration_versions"] == 1
    assert report["estimated_video_cost"] is None
    assert video_usage([clip], rate=0.5)["estimated_video_cost"] == 8
    with pytest.raises(ValueError):
        video_usage([clip], rate=-1)


@pytest.mark.parametrize(
    ("model", "label"), [("wan3.0-video", "Image 2"), ("doubao-seedance-2-5-260628", "@图片2")]
)
def test_actor_binding_uses_actual_reference_order_and_preserves_edits(tmp_path, model, label):
    from core.director import bind_performers
    from core.media.references import slots
    from core.media.video_request import video_request

    assets = {
        uid: dict(group="characters", name=name, entity_id=uid)
        for uid, name in (("kid", "Little Rabbit"), ("parent", "Big Rabbit"))
    }
    beat = dict(
        phase="opening",
        actor="Big Rabbit",
        action="Lift both paws",
        visible_result="Paws above ears",
    )
    shot = dict(
        unit_id="U002",
        shot_number=2,
        content="Cut to the parent.",
        duration=4,
        speech=[],
        visible_cast=[dict(name="Big Rabbit", entity_id="parent")],
        performance_beats=[beat],
    )
    seg = dict(
        generation_mode="multiref2v",
        total_duration=4,
        shots=[shot],
        visual_plan=dict(sources=[dict(look_id=k, purpose=a["name"]) for k, a in assets.items()]),
    )
    bind_performers(seg, assets)
    media = tmp_path / "source.png"
    media.touch()
    rows = [
        dict(mode="multiref2v", brief=brief, role=role, selected=str(media))
        for role, brief in slots(seg)
    ]
    prompt, _ = video_request(seg, rows, dict(video_model=model))
    assert f"Big Rabbit ({label})" in prompt and "Lift both paws" in prompt
    assert beat["actor"] == "Big Rabbit"
    custom, _ = video_request(seg, rows, dict(video_model=model), edit="Custom camera direction")
    assert "Custom camera direction" in custom and "Lift both paws" not in custom
    beat.pop("actor_look_id")
    beat["actor"] = "Little Rabbit"
    with pytest.raises(ValueError, match="visible actor"):
        bind_performers(seg, assets)


def test_cutaway_recalls_only_the_latest_supported_look():
    from core.director import advance_scene, direction_context

    catalog = {
        "coat": {"entity_id": "Mira"},
        "dress": {"entity_id": "Mira"},
        "cabinet": {"entity_id": "Cabinet"},
    }

    def segment(key, look, facts):
        return dict(
            scene_id="room",
            segment_id=key,
            shots=[dict(content="Hold")],
            visual_plan=dict(sources=[dict(look_id=look)]),
            exit_state=facts,
        )

    first = segment("a", "coat", {"coat": "Sleeve rolled up"})
    insert = segment("b", "cabinet", {"cabinet": "Door ajar"})
    state = {}
    advance_scene(state, first, catalog)
    advance_scene(state, insert, catalog)
    ctx = direction_context(
        [first, insert], [dict(scene_id="room")] * 3, {}, catalog, "wan3.0-video", state
    )
    assert ctx["earlier_in_scene"] == [
        dict(look_id="coat", planned="Sleeve rolled up", segment="a")
    ]
    assert ctx["previous_plan"]["exit_state"] == {"cabinet": "Door ajar"}
    advance_scene(state, segment("c", "dress", {"dress": "Blue"}), catalog)
    assert state["Mira"]["look_id"] == "dress"
    advance_scene(state, segment("d", "dress", {}), catalog)
    assert "Mira" not in state


def test_invalid_episode_review_retries_review_only(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data, ep, script, plan = episode_fixture()
    with patch(
        "core.production.ask",
        side_effect=[
            plan,
            direction("U001"),
            direction("U002"),
            direction("U001"),
            dict(issues=[], patches=[{}]),
            dict(issues=[], patches=[]),
        ],
    ) as ask:
        board = design_episode(StoryboardAgent(), data, ep, script, "")
    assert [c.args[3] for c in ask.call_args_list].count("segment_design") == 3
    assert "validation_error" in ask.call_args.kwargs["validation_feedback"]
    assert board["planned_duration_s"] == 36
