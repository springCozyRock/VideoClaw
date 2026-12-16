"""Offline production planning with raw model proposals and actual shot contracts."""
import wave
from unittest.mock import patch

import pytest

from core.agents.storyboard_agent import StoryboardAgent
from core.production import capabilities, design_episode, plan_episode


def run(lines, sizes=None, durations=None, resets=None, evidence=None, **options):
    data = dict(video_model="wan3.0-video", llm_model="offline", **options)
    units = [f"U{i+1:03d}" for i in range(len(lines))]
    episode = dict(episode_number=1, scenes=[dict(scene_id="one", content="\n".join(lines))])
    sizes = sizes or [1] * len(lines)
    proposals = []
    start = 0
    for i, size in enumerate(sizes):
        proposals.append(dict(scene_id="one", unit_ids=units[start:start+size],
                              target_duration_s=durations[i] if durations else 4,
                              timing_evidence=(evidence or {}).get(i),
                              break_before=(resets or {}).get(i)))
        start += size
    answer = dict(episode_target_duration_s=data.get("episode_target_duration_s"), segments=proposals)
    with patch("core.production.ask", return_value=answer):
        return plan_episode(StoryboardAgent(), data, episode, dict(characters=[], settings=[]), capabilities(data))


def act(line):
    return f"<action>{line}</action>"


def test_multishot_exchange_and_reaction_under_one_request():
    lines = [act("She knocks."), "A: Open up!", "B: Come in.", act("He unlatches the door.")]
    scenes, plans, target = run(lines)
    assert target is None
    assert [p["unit_ids"] for p in plans] == [["U001", "U002", "U003", "U004"]]
    assert [s["text"] for u in scenes["one"][1].values() for s in u["speech"]] == ["Open up!", "Come in."]
    assert plans[0]["target_duration_s"] == 14


def test_tie_prefers_not_to_split_a_reply():
    # The first and the last shot are equally far from the middle.
    _, plans, _ = run([act("A flash."), "A: Ready?", "B: Yes!", act("They leap.")],
                      durations=[8] * 4, episode_target_duration_s=32, video_references=[dict(duration=6)])
    assert any({"U002", "U003"} <= set(p["unit_ids"]) for p in plans)
    assert sum(p["target_duration_s"] for p in plans) == 32
    assert all(p["target_duration_s"] <= 24 for p in plans)


def test_keep_complete_beats_and_exact_episode_target():
    lines = [act(f"Beat {i}.") for i in range(8)]
    _, plans, target = run(lines, [2, 3, 3], [8, 9, 10], episode_target_duration_s=27)
    assert sum(p["target_duration_s"] for p in plans) == target
    assert [u for p in plans for u in p["unit_ids"]] == [f"U{i:03}" for i in range(1, 9)]
    assert all(p["unit_ids"][0] in {"U001", "U003", "U006"} for p in plans)
    assert len(plans) > 1


@pytest.mark.parametrize("kind", ["new_interaction", "incompatible_setup", "time_jump"])
def test_keep_evidenced_boundaries_and_reject_invented_ones(kind):
    lines = [act("Gather the crew."), act("Later a new team takes over."), act("The pilot arrives.")]
    reset = {1: dict(kind=kind, source_quote="a new team takes over")}
    _, plans, _ = run(lines, resets=reset)
    assert [len(p["unit_ids"]) for p in plans] == [1, 2]
    assert plans[1]["break_before"] == reset[1]
    reset[1]["source_quote"] = "invented"
    with pytest.raises(ValueError, match="verbatim"):
        run(lines, resets=reset)


def test_voice_references_deduplicate_and_stop_before_audio_capacity(tmp_path):
    def sample(name):
        path = tmp_path / name
        with wave.open(str(path), "wb") as file:
            file.setparams((1, 1, 8000, 0, "NONE", "NONE"))
            file.writeframes(bytes(8 * 8000))
        return str(path)

    first, second = sample("a.wav"), sample("b.wav")
    lines = ["A: Night.", "B: Goodnight."]
    _, together, _ = run(lines, voice_references={"A": first, "B": first})
    _, apart, _ = run(lines, sizes=[2], durations=[8], voice_references={"A": first, "B": second})
    assert len(together) == 1
    assert len(apart) == 2


def test_time_jump_resets_staging_before_segment_design(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data = dict(video_model="wan3.0-video", llm_model="offline", session_id="jump")
    text = act("The door opens.") + "\n" + act("Years later, the glass is broken.")
    episode = dict(episode_number=1, act_title="Factory", content=text,
                   scenes=[dict(scene_id="s", assets=["set"], content=text)])
    script = dict(characters=[], settings=[], asset_catalog={"set": dict(group="settings", name="Factory")})
    plans = [dict(scene_id="s", unit_ids=[uid], target_duration_s=4) for uid in ("U001","U002")]
    plans[1]["break_before"] = dict(kind="time_jump", source_quote="Years later")

    def respond(agent, data, cat, template, **kw):
        if template == "segment_plan":
            return dict(episode_target_duration_s=None, segments=plans)
        if template == "segment_design":
            assert kw["scene"]["direction"]["previous_plan"] is None
            assert kw["scene"]["direction"]["next_unit"] is None
            unit, = kw["units"]
            return dict(shot_slots={unit["unit_id"]: dict(content="Hold the frame.", duration=4)},
                        visual_plan=dict(sources=[dict(look_id="set", purpose="layout")]),
                        exit_state={"set": "Open"})
        return dict(issues=[], patches=[])

    with patch("core.production.ask", side_effect=respond):
        board = design_episode(StoryboardAgent(), data, episode, script, None)
    assert board["segments"][1]["time_jump"] is True


def test_keep_explicit_duration_and_unvoiced_action_but_trim_unexplained_padding():
    lines = ["A: Wait.", act("Hold for ten seconds.")]
    _, explicit, _ = run(lines, [2], [13], evidence={0: "Hold for ten seconds."})
    assert explicit[0]["target_duration_s"] == 13
    _, locked, _ = run(lines, [2], [13], episode_target_duration_s=13)
    assert locked[0]["target_duration_s"] == 13
    _, visual, _ = run(lines[1:], [1], [10])
    assert visual[0]["target_duration_s"] == 10
    _, exchange, _ = run(["A: Wait.", "B: Why?"], [2], [20])
    assert exchange[0]["target_duration_s"] == 5
    with pytest.raises(ValueError, match="Quote"):
        run(lines, [2], [13], evidence={0: "a fabricated hold"})


@pytest.mark.parametrize("instruction", ["Hold for ten seconds.", "Hold for 10s.", "保持十秒。"])
def test_preserve_timed_action_without_planner_annotation(instruction):
    _, plans, _ = run(["A: Wait.", act(instruction)], [2], [13])
    assert plans[0]["target_duration_s"] == 13


def test_episode_number_is_not_duration():
    from core.segment_planning import has_duration_evidence
    assert not has_duration_evidence("Project 67")
    assert has_duration_evidence("时长 67 秒")
    assert has_duration_evidence("two minutes")
    assert has_duration_evidence('"duration_sec": 67')


def test_tight_budget_can_move_unprotected_boundary():
    # Two 1.5s beats rounded independently would consume four seconds.
    from core.segment_planning import pack_segments
    ids = [f"U{i}" for i in range(6)]
    scenes = {"s": ({}, {k: {} for k in ids})}
    caps = dict(min_seconds=1, max_seconds=2, max_images=8)
    floors = {("s", k): 500 for k in ids}
    plans = [dict(scene_id="s", unit_ids=ids[i:i+3], target_duration_s=2) for i in (0, 3)]
    result = pack_segments(plans, scenes, floors, caps, 3, {k: [] for k in floors})
    assert [k for p in result for k in p["unit_ids"]] == ids
    assert sum(p["target_duration_s"] for p in result) == 3
    assert all(len(p["unit_ids"]) <= 2 * p["target_duration_s"] for p in result)


def test_long_spoken_turn_preserves_words_and_speaker():
    from core.production_speech import split_long_turns
    words = "We need a little more time. " * 18
    text = "Ada: " + words.strip()
    unit = dict(unit_id="U001", line_number=1, text=text, is_dialogue=True)
    parts = split_long_turns(StoryboardAgent(), [unit], [text], 30)
    assert len(parts) > 1
    assert " ".join(p["text"].removeprefix("Ada: ") for p in parts) == words.strip()
    assert all(p["text"].startswith("Ada: ") and p["source_unit_id"] == "U001" for p in parts)


def test_spoken_checklist_keeps_short_narration_and_repeated_turns():
    from core.production_speech import requested_speech
    brief = 'Film this.\n{"script":[{"narration":"Dawn","dialogue":"Wait!"},{"dialogue":"Wait!"}]}'
    assert requested_speech(brief) == [{"narration": "Dawn"}, {"dialogue": "Wait!"}, {"dialogue": "Wait!"}]
    assert requested_speech('a title with {brackets}') == []
    assert requested_speech('{"script":[{"dialogue":false}]}') == []
