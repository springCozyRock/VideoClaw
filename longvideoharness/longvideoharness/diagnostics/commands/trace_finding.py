"""Trace, audit, or validate findings already recorded in a session."""
import argparse
import json
from pathlib import Path

from longvideoharness import Harness
from longvideoharness.diagnostics.detection.native import read_episode
from longvideoharness.diagnostics.detection.registry import register_findings
from longvideoharness.diagnostics.detection.scanner import VERSION
from longvideoharness.diagnostics.diagnosis.audit import audit_trace
from longvideoharness.diagnostics.diagnosis.investigation import historical_alternative, inspect_finding
from longvideoharness.diagnostics.diagnosis.provider import judge
from longvideoharness.diagnostics.verification.trials import validate


def diagnosis_main():
    from longvideoharness.diagnostics.diagnosis.provider import judge
    p = argparse.ArgumentParser()
    p.add_argument("session",type=Path)
    p.add_argument("--trace",type=int,nargs="+")
    p.add_argument("--audit",type=int)
    p.add_argument("--validation-spec",type=Path)
    p.add_argument("--manifest",type=Path)
    args=p.parse_args()
    store=Harness(args.session)
    if args.audit:
        print(json.dumps(audit_trace(store,args.audit,judge),ensure_ascii=False))
    elif args.trace:
        with store.connect() as db:
            ids=[r[0] for r in db.execute("SELECT max(seq) FROM events WHERE kind='episode_video' GROUP BY key")]
        if args.manifest:
            from longvideoharness.diagnostics.detection.manifest import load_manifest
            episodes=load_manifest(store,args.manifest)
        else:
            episodes=[read_episode(store,i,Path.cwd()) for i in ids]
        for fid in args.trace:
            r=inspect_finding(store,fid,episodes,judge)
            print(json.dumps(dict(seq=r["seq"],result=r["data"]["result"]),ensure_ascii=False),flush=True)
    elif args.validation_spec:
        d=json.loads(args.validation_spec.read_text())
        trialstore=Harness(d["trial_session"])
        hypothesis=d["hypothesis"]
        if "historical_alternative" in d:
            hypothesis=historical_alternative(store,hypothesis,trialstore,d["historical_alternative"])
        r=validate(store,hypothesis,trialstore,d["pairs"],d["variable"],d["criterion"],judge)
        print(json.dumps(r,ensure_ascii=False))
    else:
        # Materialize findings from completed reports, including already cached scan events.
        with store.connect() as db:
            ids=[r[0] for r in db.execute("SELECT seq FROM events WHERE kind='diagnostic_scan' AND json_extract(data,'$.protocol')=?",(VERSION,))]
        for seq in ids:
            register_findings(store,store.get(seq))
