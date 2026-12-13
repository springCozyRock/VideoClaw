"""Validate a staged host fix against the previous checkout and a held normal suite.

Run with the backend interpreter and the project longvideoharness on PYTHONPATH.
The fixed regression fixture lives in the candidate tests directory and runs
unchanged against both checkouts. Writes a content-addressed validation record.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def run_validation(old, new, fixture, report):
    fixture = fixture.resolve()
    stages = {}
    for label, checkout, tests, pattern in (
        ("baseline",old,fixture.parent,fixture.name),
        ("candidate",new,fixture.parent,fixture.name),
        ("regression",new,new/"tests","test*.py"),
    ):
        env = dict(os.environ,PYTHONPATH=os.pathsep.join([str(checkout),os.environ.get("PYTHONPATH","")]),
                   PYTHONDONTWRITEBYTECODE="1")
        cmd = [sys.executable,"-m","unittest","discover","-s",str(tests),"-p",pattern]
        result = subprocess.run(cmd,cwd=checkout,env=env,capture_output=True,text=True)
        output = result.stdout+result.stderr
        stages[label] = dict(code=result.returncode,output=output)
    oldlog=stages["baseline"]["output"]
    accepted=(stages["baseline"]["code"]!=0 and "AssertionError" in oldlog and "FAILED (failures=1)" in oldlog
              and all(stages[k]["code"]==0 and "Ran 0 tests" not in stages[k]["output"] for k in ("candidate","regression")))
    source_hashes={}
    for p in sorted((new/"core").rglob("*.py")):
        rel=p.relative_to(new)
        if not (old/rel).is_file() or (old/rel).read_bytes()!=p.read_bytes():
            source_hashes[str(rel)]=hashlib.sha256(p.read_bytes()).hexdigest()
    payload=dict(accepted=accepted,fixture=fixture.name,fixture_sha256=hashlib.sha256(fixture.read_bytes()).hexdigest(),
                 candidate_source_sha256=source_hashes,stages=stages)
    report.mkdir(exist_ok=True,parents=True)
    blob=json.dumps(payload,sort_keys=True,indent=2)
    path=report/(hashlib.sha256(blob.encode()).hexdigest()+".json")
    path.write_text(blob)
    print(path)
    return accepted


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ("old","candidate","fixture","report"):
        parser.add_argument(arg,type=Path)
    args=parser.parse_args()
    sys.exit(0 if run_validation(*(p.resolve() for p in vars(args).values())) else 1)
