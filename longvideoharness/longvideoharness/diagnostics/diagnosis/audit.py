from longvideoharness.diagnostics import read_prompt
import json
import secrets
from pathlib import Path
from longvideoharness import Harness
from longvideoharness.diagnostics.detection.native import digest, frames, read_episode, filehash
from longvideoharness.diagnostics.detection.protocol import MODEL, require_episode_finding
from longvideoharness.diagnostics.detection.scanner import VERSION, present, unique

import re

def audit_trace(store,seq,judge):
    trace = store.get(seq)
    if trace["kind"]!="diagnostic_hypothesis":
        raise ValueError("Expected diagnostic hypothesis")
    require_episode_finding(store.get(trace["inputs"][0])["data"])
    items = trace["data"]["items"]
    prompt = read_prompt("diagnosis", "audit_audit_trace_prompt")
    quotes={}
    for r in items:
        if r["role"]=="source":
            for i,m in enumerate(re.finditer(r'[^.,，。;；"{}\n]{5,220}',r["text"])):
                quotes[f'{r["id"]}@{i}']=dict(id=r["id"],quote=m.group().strip())
    prompt+="\n逐字引文由程序附上，返回quote_ids数组引用下面的条目编号。upstream_ids必须是证据包中的原始ID。"
    key=digest([seq,prompt,MODEL,quotes])
    cached=store.latest("diagnostic_trace_audit",key)
    if cached:
        return store.get(cached)
    meta,paths=present([r for r in items if "image" not in r and "window" not in r])
    ids={r["id"]:r for r in items}
    for attempt in range(2):
        try:
            d=judge(read_prompt("diagnosis", "audit_audit_trace_request", context=prompt, context_2=json.dumps(trace["data"]["result"],ensure_ascii=False), context_3=meta, context_4=json.dumps(quotes,ensure_ascii=False)),paths)
        except json.JSONDecodeError:
            d={}
        if (isinstance(d.get("quote_ids"),list) and all(q in quotes for q in d["quote_ids"])):
            d["source_quotes"]=[quotes[q] for q in d["quote_ids"]]
        if (d.get("verdict") in ("upheld","revised","unresolved") and d.get("conclusion")
            and isinstance(d.get("source_quotes"),list) and isinstance(d.get("upstream_ids"),list)
            and all(x in ids for x in d["upstream_ids"]) and all(q.get("id") in ids and
                ids[q["id"]]["role"]=="source" and q.get("quote") and q["quote"] in ids[q["id"]]["text"]
                for q in d["source_quotes"])):
            break
        if attempt:
            d=dict(verdict="unresolved",conclusion="复核输出包含未能校验的证据引用；原归因保留为未验证假设。",
                   source_quotes=[],upstream_ids=[],test_variable="unknown")
            break
        prompt+="\n原文引语必须是source的连续原样字符串，其他材料只列upstream_ids。"
    index=store.record("diagnostic_trace_audit",key,d,inputs=[seq])
    return store.get(index)
