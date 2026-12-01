"""Verify or submit one frozen upstream case. Default action is offline verification."""
import argparse
import collections
import json
import shutil
from pathlib import Path
from urllib.parse import urlparse

from core.benchmark_inputs import verified_case, import_msv, digest, load, episode_timing

BACKEND=Path(__file__).resolve().parent
ROOT=BACKEND.parents[2]
DEFAULT=ROOT/"benchmarks/upstream_inputs"


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch",type=Path,default=DEFAULT)
    parser.add_argument("--case")
    parser.add_argument("--execute",action="store_true")
    parser.add_argument("--api",help="URL of this checkout's backend; upstream port 18000 is reserved")
    parser.add_argument("--llm-model", help="Override the project text LLM for this experiment")
    parser.add_argument("--segment-model",help="Explicit experimental override of model and mode only")
    args=parser.parse_args()
    entries=load(args.batch/"manifest.json")["cases"]
    keys=[args.case] if args.case else [c["key"] for c in entries]
    if args.execute and (not args.case or not args.api or urlparse(args.api).hostname not in ("127.0.0.1","localhost")
                         or urlparse(args.api).port==18000):
        parser.error("--execute requires one case and an explicit local VideoClaw API distinct from upstream")
    counts=collections.Counter()
    for key in keys:
        entry,canonical,request,intervention=verified_case(args.batch,key)
        counts[entry["benchmark"]]+=1
        if intervention:
            from copy import deepcopy
            derived=import_msv(deepcopy(intervention["modifications"]["modified_script"]),canonical)
        if not args.execute:
            continue
        import requests
        api=args.api.rstrip("/")
        from config import settings
        original=dict(request)
        request = request | settings.request_model_defaults()
        request["llm_model"] = args.llm_model or settings.LLM_MODEL
        if args.segment_model:
            from core.production import MODELS
            if args.segment_model not in MODELS:
                parser.error("Unsupported segment model")
            request=dict(request,video_generation_mode="segment",video_model=args.segment_model,**episode_timing(canonical))
            if intervention:
                intervention=dict(intervention,modifications=dict(modified_script=derived))
        response=requests.post(api+"/api/project/start",json=request,timeout=60)
        response.raise_for_status()
        sid=response.json()["session_id"]
        if not sid.isalnum() and not all(c.isalnum() or c in "-_" for c in sid):
            raise ValueError("Invalid session ID")
        output=ROOT/"experiments/benchmark_input_receipts"/sid
        output.mkdir(parents=True,exist_ok=False)
        evidence=dict(case=key,session_id=sid,source_request=original,submitted_request=request,
                      input_hashes={k:v for k,v in load(args.batch/"input_hashes.json").items() if k.startswith("inputs/"+key+"/")})
        (output/"inputs.json").write_text(json.dumps(evidence,ensure_ascii=False,indent=2))
        for ref in canonical["references"]:
            source=Path(ref["path"])
            target=BACKEND/"code/result/image"/sid/"Assets/characters"/(ref["character_id"]+source.suffix)
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(source,target)
            if digest(target)!=ref["sha256"]:
                raise ValueError("Copied reference differs")
        if intervention:
            with requests.post(f"{api}/api/project/{sid}/intervene",json=intervention,stream=True,timeout=(20,600)) as response:
                response.raise_for_status()
                for _ in response.iter_lines():
                    pass
            status=requests.get(f"{api}/api/project/{sid}/status",timeout=30)
            status.raise_for_status()
            actual=status.json()["artifacts"]["script_generation"]
            expected=intervention["modifications"]["modified_script"]
            if any(actual.get(k)!=expected[k] for k in ("characters","settings","episodes")):
                raise ValueError("Imported script differs in saved session")
        print(json.dumps(dict(session_id=sid,receipt=str(output/"inputs.json"))))
    print(json.dumps(dict(verified=counts),ensure_ascii=False))


if __name__=="__main__":
    main()
