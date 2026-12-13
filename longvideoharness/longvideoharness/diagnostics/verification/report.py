"""Render each finding with observed locations, attribution evidence and unresolved causes."""
import argparse
import json
from collections import Counter
from pathlib import Path


def read(path):
    return json.loads(path.read_text())


def short(t):
    minutes,seconds=divmod(float(t),60)
    return f"{int(minutes):02d}:{seconds:04.1f}"


def render(root):
    overview=["# VideoClaw Adaptive 成片诊断","",
        "按适用维度读取抽帧、连续画面或语音。下表统计模型报告的候选发现及其归因状态；同一现象可能出现在不同窗口。",
        "", "| Story | 阶段 | 检查窗口 | 候选发现 | 已归因处理 | 有待验证的原因 | 原因未决 |","|---|---|---:|---:|---:|---:|---:|"]
    for case in sorted(root.glob("msvbench_*")):
        p=case/"progress.json"
        if not p.exists():continue
        d=read(p)
        case_id=d["case"]
        outcomes=d.get("outcomes",{})
        complete=(case/"attribution.json").exists()
        label=f"[Story {case_id}]({case.name}/REPORT.md)" if complete else f"Story {case_id}"
        overview.append(f'| {label} | {d["phase"]} | {d["scans_done"]}/{d.get("windows",0)} | {d.get("findings",0)} | {d.get("traces_done",0)} | {outcomes.get("proposed","—")} | {outcomes.get("unresolved","—")} |')
        if not complete:continue
        traces=read(case/"attribution.json")
        counts=Counter(r["dimension"] for r in traces)
        lines=[f"# Story {case_id} 发现与归因","",f'成片 SHA-256 为 `{d["sha256"]}`。共抽取 {d["frame_count"]} 帧。', "",
               "上游原因均为模型提出的假设。每条记录保留原始观察、核查证据及竞争解释。", "",
               "## 候选发现分布","",", ".join(f"{k} × {v}" for k,v in counts.most_common()),""]
        def order(r):
            return min((x["seconds"] for x in r["locations"] if "seconds" in x),default=1e12),r["finding"]
        for r in sorted(traces,key=order):
            observation=r["observation"]
            places=", ".join(short(x["seconds"])+" "+x.get("segment","") if "seconds" in x else x["id"] for x in r["locations"])
            lines.extend([f'## #{r["finding"]} · {r["dimension"]} · {observation["subject"]}',"",
                          f'**观察**　{observation["observation"]}',"",f'**定位**　{places}',""])
            if r.get("review"):
                v=r["review"]
                lines.extend([f'**独立复核**　{v["verdict"]} · {v["reason"]}',"",
                              '**处理策略**　'+json.dumps(r["strategy"],ensure_ascii=False),""])
            if r["facts"]:
                lines.extend(["**上游证据**","",*[f'- `{x["id"]}`　{x["fact"]}' for x in r["facts"]],""])
            term="候选原因" if r["status"]=="proposed" else "暂未归因"
            lines.extend([f'**{term}**　{r["hypothesis"]}',""])
            if r.get("alternative"):lines.extend([f'**竞争解释或限制**　{r["alternative"]}',""])
            if r.get("test"):lines.extend([f'**可验证的改动**　{r["test"]}',""])
            if r.get("reason"):lines.extend([f'**未决原因**　{r["reason"]}',""])
        (case/"REPORT.md").write_text("\n".join(lines)+"\n")
    (root/"REPORT.md").write_text("\n".join(overview)+"\n")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("root",type=Path)
    render(parser.parse_args().root)
