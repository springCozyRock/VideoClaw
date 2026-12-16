"""Exercise planning, conditioning, group review and reuse without model requests."""
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from PIL import Image

from core.agents.character_agent import CharacterDesignerAgent
from core.asset_plan import plan_assets
from core.media.ownership import bind_shared_details, coordinate_props
from core.media.references import slots
from core.media.video_request import video_request
from core.production import catalog
from core.production_media import assets


def link(use="match", ref="dial_00"):
    return dict(look_id=ref, use=use, placement="At shoulder height beside the hatch.")


def fixture(links):
    plan = dict(
        settings=[dict(setting_id="hull", name="Hull", description="Round hatch.", prop_links=links)],
        props=[dict(prop_id="dial", name="Dial", description="Single bronze dial.")],
        characters=[dict(character_id="pilot", name="Pilot", description="Blue uniform.")],
        scenes=[dict(scene_id="cabin", setting_id="hull", appearance="Bright",
                     time="Day", assets=["hull_00", "pilot_00", "dial_00"])],
        bindings=[],
    )
    script = dict(episodes=[dict(scenes=[dict(scene_id="cabin", content="Inspect the dial.")])],
                  asset_planning_pending=True, visual_style="Pen and ink")
    data = dict(session_id="test", llm_model="offline", vlm_model="offline",
                image_t2i_model="t2i", image_it2i_model="i2i",
                _session_artifacts={"script_generation": script})
    return data, plan


def draw_client():
    client = Mock()
    def draw(**kw):
        n = client.generate_image.call_count
        f = Path(kw["save_dir"]) / f"{n}.png"
        Image.new("RGB",(16,16),(n, 50, 80)).save(f)
        return [str(f)]
    client.generate_image.side_effect = draw
    return client


def ok(prompt, images, data):
    if "Numbered thumbnails" in prompt:
        return {"issues":[]}
    return {"is_acceptable":True, "blocking":False,
            "observed_views":["portrait", "front", "profile", "back"], "body_plans":["biped","biped"]}


@pytest.mark.parametrize("managed", [False, True])
def test_prop_precedes_owner_and_role_survives_reuse(tmp_path, monkeypatch, managed):
    monkeypatch.chdir(tmp_path)
    if managed:
        monkeypatch.setenv("LONGVIDEOHARNESS_ROOT", str(tmp_path/"memory"))
        monkeypatch.setenv("LONGVIDEOHARNESS_REPAIR", "on")
    data, plan = fixture([link()])
    client = draw_client()
    with patch("core.production.ask", return_value=plan), patch("core.production_media.review_json", side_effect=ok) as review:
        result = assets(CharacterDesignerAgent(), data, client, {})
        assert result["stage_completed"]
        rows = result["payload"]
        prop, setting = rows["props"][0], rows["settings"][0]
        path = prop["selected"]
        record = setting["records"][setting["selected"]]
        assert record["sources"] == [path]
        assert record["source_hashes"][path] == hashlib.sha256(Path(path).read_bytes()).hexdigest()
        assert record["model"] == "i2i"
        assert "shoulder height" in record["prompt"]
        assert "labels, captions" in prop["visual_prompt"]
        assert any("prop_links" in call.args[0] and "dial_00" in call.args[0] for call in review.call_args_list)
        data["_session_artifacts"]["character_design"] = rows
        assert assets(CharacterDesignerAgent(), data, client, {})["stage_completed"]
        assert client.generate_image.call_count == 3


def test_unlinked_movable_prop_is_not_placed_in_setting(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data, plan = fixture([])
    with patch("core.production.ask", return_value=plan), patch("core.production_media.review_json", side_effect=ok):
        rows = assets(CharacterDesignerAgent(), data, draw_client(), {})["payload"]
    setting = rows["settings"][0]
    assert '"use": "reserve"' in setting["visual_prompt"]
    assert setting["records"][setting["selected"]]["sources"] == []
    assert "dial_00" not in rows["characters"][0]["visual_prompt"]
    assert "dial_00" not in setting["visual_prompt"]
    from core.production_media import review_requirements
    check = review_requirements(data, setting, "setting", "Hull", setting["visual_prompt"], "Ink", [])
    assert "dial_00" in check


@pytest.mark.parametrize("links", [[link(ref="pilot_00")], [link(),link()], [link("invalid")]])
def test_invalid_links_fail_before_drawing(tmp_path, links):
    data, plan = fixture(links)
    with patch("core.production.ask", return_value=plan), pytest.raises(ValueError):
        plan_assets(CharacterDesignerAgent(), data, data["_session_artifacts"]["script_generation"], tmp_path)


def test_conflicting_owners_replan_instead_of_duplicate_prop():
    _, plan = fixture([link()])
    plan["characters"][0]["prop_links"] = [link()]
    with pytest.raises(ValueError, match="cannot be fixed"):
        coordinate_props(catalog(plan),plan["scenes"])


def test_missing_prop_does_not_render_dependent_setting(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data, plan = fixture([link()])
    def judge(prompt, images, data):
        if "on its own" in prompt:
            return dict(is_acceptable=False, blocking=True, suggested_fix="Missing dial",
                        issues=["missing"], candidate=1, usable=False)
        return ok(prompt, images, data)
    with patch("core.production.ask", return_value=plan), patch("core.production_media.review_json", side_effect=judge):
        result = assets(CharacterDesignerAgent(), data, draw_client(), {})
    assert not result["stage_completed"]
    assert result["payload"]["settings"][0]["selection_reason"] == "missing_design_dependency"
    assert result["payload"]["characters"][0]["selected"]


def test_group_correction_only_redraws_offending_wide_view(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data, plan = fixture([link()])
    client = draw_client()
    groups = []
    def judge(prompt, images, data):
        if "Numbered thumbnails" in prompt:
            groups.append(json.loads(prompt.split("current version): ",1)[1].splitlines()[0]))
            if len(groups)==1:
                index=next(x["number"] for x in groups[0] if x["id"] == "hull_00")
                return dict(issues=[dict(id="hull_00",best=index,blocking=True,fix="Remove the duplicate dial")])
        return ok(prompt, images, data)
    with patch("core.production.ask", return_value=plan), patch("core.production_media.review_json", side_effect=judge):
        result = assets(CharacterDesignerAgent(), data, client, {})
    assert result["stage_completed"] and len(groups)==2
    rows = result["payload"]
    assert [len(rows[g][0]["versions"]) for g in ("characters","settings","props")] == [1,2,1]
    assert "Remove the duplicate dial" in rows["settings"][0]["visual_prompt"]


def test_shared_item_uses_final_reference_order(tmp_path):
    _, plan = fixture([link()])
    sources = [dict(look_id=key,purpose=key) for key in ("pilot_00","dial_00","hull_00")]
    bind_shared_details(sources,catalog(plan))
    segment = dict(generation_mode="multiref2v", visual_plan=dict(sources=sources), total_duration=4,
                   shots=[dict(shot_number=1, duration=4, content="She looks up.", speech=[])])
    rows = []
    for role, brief in slots(segment):
        file = tmp_path/brief["look_id"]
        file.touch()
        rows.append(dict(selected=str(file), mode="multiref2v", role=role, brief=brief))
    prompt, _ = video_request(segment, rows, dict(video_model="wan3.0-video"))
    assert "Image 2 details the same object in Image 3" in prompt


@pytest.mark.parametrize("managed", [False, True])
def test_local_correction_keeps_existing_layout_but_never_uses_it_as_ground_truth(tmp_path, monkeypatch, managed):
    from core.production_media import make_image
    monkeypatch.chdir(tmp_path)
    if managed:
        monkeypatch.setenv("LONGVIDEOHARNESS_ROOT", str(tmp_path/"events"))
        monkeypatch.setenv("LONGVIDEOHARNESS_REPAIR", "on")
    data, _ = fixture([])
    row = dict(id="station", name="Station")
    client = draw_client()
    fail = dict(is_acceptable=False, blocking=True, suggested_fix="Clear the platform.")
    with patch("core.production_media.review_json", side_effect=[fail, dict(is_acceptable=True)]) as judge:
        make_image(CharacterDesignerAgent(), data, client, row, "setting", "production_base", "eval_asset", "Empty station", [])
    first, second = row["versions"]
    assert row["selected"] == second
    assert row["records"][second]["sources"] == [first]
    assert row["records"][second]["model"] == "i2i"
    assert client.generate_image.call_args.kwargs["image_paths"] == [first]
    assert "Clear the platform." in client.generate_image.call_args.kwargs["prompt"]
    assert judge.call_args.args[1] == [second]


def test_explicit_base_look_preserves_link_and_rejects_competing_detail(tmp_path):
    data, plan = fixture([])
    hull = plan["settings"][0]
    hull["looks"] = [dict(look_id="hull_00", description=hull["description"], prop_links=[link()])]
    hull.pop("prop_links")
    with patch("core.production.ask", return_value=plan):
        saved = plan_assets(CharacterDesignerAgent(), data, data["_session_artifacts"]["script_generation"], tmp_path)
    owner = saved["asset_catalog"]["hull_00"]
    assert owner["prop_links"] == [link()]
    assert owner["description"] == hull["description"]
    catalog = saved["asset_catalog"]
    catalog["dial_01"] = dict(catalog["dial_00"], id="dial_01", base="dial_00")
    scene = dict(setting_id="hull", assets=["hull_00", "dial_01"])
    with pytest.raises(ValueError, match="matching detail"):
        coordinate_props(catalog, [scene])


def test_replacing_matched_detail_invalidates_only_the_affected_setting(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data, plan = fixture([link()])
    client = draw_client()
    with patch("core.production.ask", return_value=plan), patch("core.production_media.review_json", side_effect=ok):
        first = assets(CharacterDesignerAgent(), data, client, {})["payload"]
        data["_session_artifacts"]["character_design"] = first
        new = assets(CharacterDesignerAgent(), data, client, {"regenerate_props":["dial_00"]})["payload"]
    setting = new["settings"][0]
    assert setting["selected"] != first["settings"][0]["selected"]
    assert new["characters"][0]["selected"] == first["characters"][0]["selected"]
    assert setting["records"][setting["selected"]]["sources"] == [new["props"][0]["selected"]]
    assert client.generate_image.call_count == 5


def test_keyframe_uses_filtered_reference_order_without_changing_shot_contract(tmp_path, monkeypatch):
    from core.production_media import materials
    monkeypatch.chdir(tmp_path)
    data, plan = fixture([link()])
    client = draw_client()
    sources = [dict(look_id=k, purpose=k) for k in ("pilot_00","dial_00","hull_00")]
    sources[0]["character_id"] = "pilot"
    bind_shared_details(sources, catalog(plan))
    segment = dict(segment_id="segment", generation_mode="keyframe2v",
                   visual_plan=dict(sources=sources, keyframes=[dict(unit_id="u", moment="start", visible_state="dial")]),
                   shots=[dict(unit_id="u", shot_number=1, duration=4, content="Empty cabin.", visible_cast=[])])
    art = data["_session_artifacts"]
    with patch("core.production.ask", return_value=plan), patch("core.production_media.review_json", side_effect=ok):
        art["character_design"] = assets(CharacterDesignerAgent(), data, client, {})["payload"]
        art["storyboard"] = dict(episodes=[dict(segments=[segment])])
        result = materials(CharacterDesignerAgent(), data, client, {})
    row, = result["payload"]["scenes"]
    assert row["brief"] == slots(segment)[0][1]
    assert len(client.generate_image.call_args.kwargs["image_paths"]) == 2
    assert "Image 1 details the same object in Image 2" in client.generate_image.call_args.kwargs["prompt"]


def test_candidate_only_review_receives_layout_but_no_reference_pixels():
    from core.media.assets import generated_review_prompt
    prompt = generated_review_prompt("setting", "eval_asset", "Round wall", "Ink", links=[link("reserve")])
    assert "physical_layout" in prompt and "reserve" in prompt and "shoulder height" in prompt


def test_invented_location_ids_and_base_alias(tmp_path):
    data, plan = fixture([])
    plan["settings"][0]["source_ids"] = ["invented"]
    plan["scenes"][0]["assets"][1] = "pilot_base"
    with patch("core.production.ask", return_value=plan):
        saved = plan_assets(CharacterDesignerAgent(), data, data["_session_artifacts"]["script_generation"], tmp_path)
    assert "pilot_00" in saved["asset_catalog"]


@pytest.mark.parametrize("variant, sources", [(False, []), (False, ["official"]), (True, ["base"])])
def test_every_character_look_uses_the_same_sheet(variant, sources):
    from core.media.assets import asset_drawing_prompt
    from core.production_media import review_requirements
    row = {"description": "Short curly hair."}
    brief = dict(name="Alex", description=row["description"])
    spec = asset_drawing_prompt("character", "production_base", "Ink", brief, sources, variant)
    assert "Alex" not in spec and "Short curly hair." in spec
    assert "exactly four" in spec and "90-degree" in spec
    assert review_requirements({}, row, "character", brief, spec, "Ink", []) == spec


@pytest.mark.parametrize("managed, gate", [(False, False), (False, True), (True, False), (True, True)])
def test_wrong_angle_blocks_fallback_and_pin(tmp_path, monkeypatch, managed, gate):
    monkeypatch.chdir(tmp_path)
    if managed:
        if not gate:
            monkeypatch.setenv("LONGVIDEOHARNESS_ROOT", str(tmp_path/"events"))
        monkeypatch.setenv("LONGVIDEOHARNESS_REPAIR", "on")
    data, plan = fixture([])
    data["video_ratio"] = "9:16"
    if gate:
        data["production_gate"] = str(tmp_path/"gate")
    client = draw_client()
    def judge(prompt, images, data):
        if "observed_views" in prompt:
            return dict(is_acceptable=True, blocking=False,
                        observed_views=["portrait", "front", "back", "back"])
        return ok(prompt, images, data)
    with patch("core.production.ask", return_value=plan), patch("core.production_media.review_json", side_effect=judge):
        result = assets(CharacterDesignerAgent(), data, client, {})
        row = result["payload"]["characters"][0]
        assert not result["stage_completed"] and not row["selected"]
        paths = row["versions"]
        assert any(call.kwargs["video_ratio"] == "16:9" for call in client.generate_image.call_args_list)
        assert any(call.kwargs["video_ratio"] == "9:16" for call in client.generate_image.call_args_list)
        assert 2 <= len(paths) <= (2 if gate else 3)
        assert row["records"][paths[0]]["review"]["blocking"]
        assert "back, back" in row["records"][paths[1]]["prompt"]
        assert result["payload"]["asset_checks"][0]["complete"] is False
        data["_session_artifacts"]["character_design"] = result["payload"]
        with pytest.raises(ValueError, match="四视图"):
            assets(CharacterDesignerAgent(), data, client, {"select_characters":{"pilot_00":paths[0]}})


def test_missing_character_evidence_does_not_spend_more_draws(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data, plan = fixture([])
    def judge(prompt, images, data):
        return dict(is_acceptable=True) if "observed_views" in prompt else ok(prompt, images, data)
    with patch("core.production.ask", return_value=plan), patch("core.production_media.review_json", side_effect=judge):
        result = assets(CharacterDesignerAgent(), data, draw_client(), {})
    row = result["payload"]["characters"][0]
    assert not row["selected"] and len(row["versions"]) == 1
    assert row["records"][row["versions"][0]]["review"]["review_error"]


def test_reserved_items_are_excluded_only_from_generated_drawing_brief(tmp_path):
    from core.asset_plan import separate_drawing_briefs
    from core.media.ownership import ownership_candidates, reservation_request
    data, plan = fixture([link("reserve")])
    data["video_generation_mode"] = "segment"
    plan["settings"][0]["description"] = "A tall arch with a bronze dial. Blue walls. No handles."
    designs = catalog(plan)
    request = reservation_request(ownership_candidates(designs, {}))
    n = next(r["number"] for r in request if r["owner"] == "hull_00")
    proposal = dict(confirmed=[dict(number=n), dict(number=999)])
    result = dict(confirmed=[dict(number=n, quote=" with a bronze dial"), dict(number=n,quote="Blue walls.")])
    with patch("core.production_media.review_json", side_effect=[proposal, result]) as ask:
        for _ in range(2):
            edits = separate_drawing_briefs(CharacterDesignerAgent(), data, designs, tmp_path)
        assert ask.call_count == 2
    assert edits == {"hull_00": "A tall arch. Blue walls. No handles."}
    assert "bronze dial" in designs["hull_00"]["description"]


def test_staged_details_follow_actual_attachment_order_and_never_repeat_fixed_items():
    from core.media.ownership import shared_views
    _, plan = fixture([link("reserve")])
    plan["characters"][0]["prop_links"] = [link("reserve")]
    sources = [dict(look_id=k) for k in ("pilot_00", "hull_00", "dial_00")]
    bind_shared_details(sources, catalog(plan))
    assert len(shared_views(sources)) == 1
    assert "Image 2" in shared_views(sources[1:])[0]
    assert shared_views(sources[:2]) == []
    plan["characters"][0]["prop_links"] = [link("match")]
    bind_shared_details(sources, catalog(plan))
    notes = shared_views(sources)
    assert len(notes) == 1 and "Image 3 details the same object in Image 1" in notes[0]


def test_character_and_setting_conflicts_preserve_source_and_repeats():
    from core.media.ownership import ownership_candidates, reservation_request, apply_reservations
    _, plan = fixture([])
    plan["characters"][0]["description"] = "Pilot in navy uniform. Holds a dial. Leather boots. Holds a dial."
    plan["settings"][0]["description"] = "A wide hatch. No bronze dial. Two fixed windows."
    designs = catalog(plan)
    coordinate_props(designs, plan["scenes"])
    entries = ownership_candidates(designs, {"s":plan["scenes"][0]})
    checks = reservation_request(entries)
    answer = dict(confirmed=[dict(number=r["number"], quote=r["excerpt"]) for r in checks])
    edits = apply_reservations(designs, entries, checks, answer)
    assert edits == {"pilot_00": "Pilot in navy uniform. Leather boots."}
    assert designs["pilot_00"]["description"].count("dial") == 2
    assert [r["use"] for r in designs["pilot_00"]["prop_links"]] == ["reserve"]
    assert len(designs["hull_00"]["prop_links"]) == 1


def test_match_and_non_participants_cannot_become_implicit_reservations():
    from core.media.ownership import ownership_candidates
    _, plan = fixture([link("match")])
    plan["scenes"][0]["assets"].remove("pilot_00")
    catalog_rows = catalog(plan)
    assert ownership_candidates(catalog_rows, {"cabin":plan["scenes"][0]}) == {}


def test_evaluation_separates_source_from_candidate(tmp_path):
    from core.production_media import review_drawing
    paths = [str(tmp_path / name) for name in ("source.png", "candidate.png")]
    for p, color in zip(paths, ("red", "blue")):
        Image.new("RGB", (100, 100), color).save(p)

    def inspect(prompt, files, data):
        assert "BOTTOM B" in prompt and len(files) == 1
        with Image.open(files[0]) as sheet:
            assert sheet.getpixel((800, 255))[0] > 230
            assert sheet.getpixel((800, 957))[2] > 230
        return {"is_acceptable": True}

    with patch("core.production_media.review_json", side_effect=inspect):
        assert review_drawing("Check identity.", paths, {}, "eval_asset")["is_acceptable"]
    with patch("core.production_media.review_json") as normal:
        review_drawing("Check frame.", paths, {}, "eval_frame")
        normal.assert_called_once_with("Check frame.", paths, {})


def test_legacy_character_fallback_cannot_promote_unverified_history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    agent = CharacterDesignerAgent()
    def produce(review):
        with patch.object(agent, "_evaluate_with_vlm", return_value=review):
            return agent._generate_one(draw_client(), "pilot", "Pilot", "Blue uniform", "characters",
                                       "anime", "", "t2i", "vlm", "legacy", max_iterations=1)[1]
    def status():
        return agent._build_payload("legacy", {"pilot":dict(name="Pilot", description="Blue uniform")}, {})
    assert not produce(dict(is_acceptable=True, observed_views=["front"]))
    assert not status()["stage_completed"]
    path = produce(ok("", [], {}))
    assert status()["stage_completed"]
    Path(path).write_bytes(b"replaced")
    assert not status()["stage_completed"]


def test_body_plan_and_retry_use_only_evidence_from_the_reviewed_image(tmp_path):
    from core.production_media import review_drawing
    candidate = str(tmp_path/"b.png")
    Image.new("RGB", (128, 72), "white").save(candidate)
    bad = dict(ok("", [], {}), body_plans=["biped", "quadruped"])
    with patch("core.production_media._review_drawing", side_effect=[{}, bad]) as query:
        outcome = review_drawing("Review", ["a", candidate], {}, "eval_asset", "character")
    assert query.call_count == 2 and query.call_args_list[0].args[1] == query.call_args_list[1].args[1]
    assert outcome["blocking"] and outcome["sheet_conflict"] and not outcome["is_acceptable"]
    assert "biped" in outcome["suggested_fix"]


@pytest.mark.parametrize("grid", [True, False])
def test_clear_pixel_conflict_overrides_claimed_angles(tmp_path, grid):
    from PIL import ImageDraw
    from core.media.turnaround import check_views
    file = tmp_path/"sheet.png"
    sheet = Image.new("RGB", (400, 220), "white")
    draw = ImageDraw.Draw(sheet)
    if grid:
        for x in (60, 260):
            for y in (10, 120):
                draw.rectangle((x, y, x+50, y+80), fill="black")
    else:
        for x in (30, 130, 230, 330):
            draw.ellipse((x, 20, x+40, 190), fill="black")
    sheet.save(file)
    result = check_views(ok("", [], {}), candidate=file)
    assert result["sheet_conflict"] and not result["is_acceptable"]
    assert ("stacked" if grid else "silhouettes") in result["suggested_fix"]


def test_incomplete_bank_repairs_visible_conflict_without_restarting_missing_asset(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data, plan = fixture([link()])
    client = draw_client()
    checks = []
    def inspect(prompt, images, data):
        if "observed_views" in prompt:
            return dict(is_acceptable=True, observed_views=["front"])
        if "Numbered thumbnails" in prompt:
            items = json.loads(prompt.split("current version): ", 1)[1].splitlines()[0])
            assert all(x["id"] != "pilot_00" for x in items)
            checks.append(items)
            if len(checks) == 1:
                best = next(x["number"] for x in items if x["id"] == "hull_00")
                return dict(issues=[dict(id="hull_00", best=best, blocking=True, fix="Remove duplicate")])
        return ok(prompt, images, data)
    with patch("core.production.ask", return_value=plan), patch("core.production_media.review_json", side_effect=inspect):
        result = assets(CharacterDesignerAgent(), data, client, {})
    rows = result["payload"]
    assert not result["stage_completed"] and len(checks) == 2
    assert [x["complete"] for x in rows["asset_checks"]] == [False, False]
    assert [len(rows[g][0]["versions"]) for g in ("characters", "settings", "props")] == [3, 2, 1]
    assert not rows["characters"][0]["selected"]
    assert rows["asset_checks"][-1]["selected"]["hull_00"] == rows["settings"][0]["selected"]


def test_right_views_with_blocked_identity_is_not_a_layout_failure(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data, plan = fixture([])
    def inspect(prompt, images, data):
        if "observed_views" in prompt:
            return dict(ok(prompt, images, data), blocking=True, suggested_fix="Restore the original body.")
        return ok(prompt, images, data)
    with patch("core.production.ask", return_value=plan), patch("core.production_media.review_json", side_effect=inspect):
        result = assets(CharacterDesignerAgent(), data, draw_client(), {})
    row = result["payload"]["characters"][0]
    assert not row["selected"] and row["selection_reason"] == "blocked_character_design"


def test_reservation_preserves_nearby_furniture_and_explicit_absence():
    from core.media.ownership import apply_reservations
    _, plan = fixture([])
    clause = "Old cabinet beside a bronze dial on the floor."
    original = clause + " No bronze dial. Two recessed windows face the garden."
    entries = {"hull_00": dict(description=original)}
    proposals = [dict(number=n, owner="hull_00", item="dial_00", task="design", excerpt=text)
                 for n, text in enumerate([clause, "No bronze dial."], 1)]
    first = dict(confirmed=[dict(number=1, quote="a bronze dial")])
    final = dict(confirmed=[dict(number=1, quote=clause), dict(number=2, quote="bronze dial")])
    edits = apply_reservations(catalog(plan), entries, proposals, final, first)
    assert edits["hull_00"] == "Old cabinet on the floor. No bronze dial. Two recessed windows face the garden."


def test_preplanned_ownership_reaches_frames_without_changing_scenes(tmp_path, monkeypatch):
    from core.asset_plan import planned_script
    monkeypatch.chdir(tmp_path)
    data, source = fixture([])
    script = data["_session_artifacts"]["script_generation"]
    script.update(asset_catalog=catalog(source), asset_planning_pending=False,
                  episodes=[dict(scenes=source["scenes"])])
    with patch("core.production_media.review_json", side_effect=ok):
        result = assets(CharacterDesignerAgent(), data, draw_client(), {})
    resolved = planned_script(script, result["payload"]["asset_plan"])
    assert resolved["episodes"] == script["episodes"]
    assert not script["asset_catalog"]["hull_00"].get("prop_links")
    assert resolved["asset_catalog"]["hull_00"]["prop_links"][0]["use"] == "reserve"
