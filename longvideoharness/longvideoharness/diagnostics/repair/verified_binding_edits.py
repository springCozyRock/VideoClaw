"""Consume independently verified storyboard binding edits for one finding."""
from pathlib import Path


def verified_binding_repair(store,finding,decision,rows):
    """Consume the native editor's independently verified, literal source edits for this finding."""
    from longvideoharness.diagnostics.repair.plan import strategy_from
    from longvideoharness.diagnostics.detection.native import digest
    from longvideoharness.adapters.videoclaw import VideoClaw
    try:
        from longvideoharness.diagnostics.repair.cues import text_ticket
    except ImportError:
        return decision
    board=next((r for r in rows if r["role"]=="storyboard"),None)
    if not board: return decision
    seg=store.get(board["seq"])["data"]
    if not isinstance(seg,dict) or seg.get("generation_mode")!="multiref2v": return decision
    assets=[r for r in rows if r["role"]=="bound_design"]
    listed=[store.get(r["seq"])["data"] for r in assets]
    art=dict(character_design=dict(characters=[a["native"] for a in listed if a.get("group")=="characters"]))
    memory=VideoClaw(store,Path.cwd())
    ticket=text_ticket(memory,seg,art)
    if not ticket: return decision
    result=store.get(ticket[1].result())
    binding={r.get("binding"):r for r in assets}
    cited={v["id"] for v in finding["evidence"]}
    edits=[]
    requirements=[]
    for e in result["data"].get("edits",[]):
        asset=binding.get(e["look"])
        planned=next((r for r in rows if r["role"]=="planned_binding" and r["text"].get("look_id")==e["look"]),None)
        if not asset or not planned or not {asset["id"],planned["id"]}.intersection(cited): continue
        unit=next((u for u in seg["shots"] if u["unit_id"]==e["unit"]),None)
        if not unit or unit["content"].count(e["before"])!=1: continue
        edits.append(dict(target=dict(id=board["id"],seq=board["seq"],segment=seg["segment_id"],
            field=f'shots[unit_id={e["unit"]}].content',variable="other"),before=e["before"],after=e["after"],
            evidence=[board["id"],planned["id"],asset["id"]],necessary_because=e["reason"],
            change=e["before"]+" → "+e["after"]))
        requirements.append(e["evidence"])
    if not edits: return decision
    test=dict(fixed="保留绑定参考图、其他镜头及生成参数",prediction="；".join(requirements),
        falsifier="成片中被修改的属性仍不满足上述绑定要求")
    strategy=strategy_from(edits,test)
    return dict(decision,status="proposed",strategy=strategy,test=dict(test,variable=strategy["variable"],change=strategy["change"]),
        earliest=dict(id=board["id"],observation=finding["observation"]),hypothesis="分镜文案与已选造型不相容，冲突沿实际请求传到视频",
        strategy_origin="independently_verified_native_editor",native_verification=result["seq"])
