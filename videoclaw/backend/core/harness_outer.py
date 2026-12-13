"""Replay deterministic host contracts against immutable event pairs (no model calls)."""
import argparse
import hashlib
import json
from pathlib import Path
from longvideoharness.adaptive import fingerprint


def check_case(case):
    if case["contract"] == "preserve_review_criteria":
        expected = case["expected"]
        actual = case["actual"]
        if actual is None:
            return case["actual_count"] < len(expected)
        return sorted(actual) != sorted(expected)
    if case["contract"] == "film_allowance":
        return case["used"] > case["limit"]
    raise ValueError("Unknown host contract")


def audit(store):
    cursor = store.latest("host_audit_cursor","v1")
    start = store.get(cursor)["data"]["through"] if cursor else 0
    with store.connect() as db:
        rows = db.execute("SELECT seq,key,kind,data,inputs FROM events WHERE seq>? AND kind IN "
                          "('best3_video_rank','film_reservation') ORDER BY seq",(start,)).fetchall()
    found=[]
    for row in rows:
        data=json.loads(row["data"])
        parents=json.loads(row["inputs"])
        if row["kind"]=="best3_video_rank":
            if not parents:
                continue
            review=store.get(parents[0])
            if review["kind"]!="cue_output_review":
                continue
            versions=data.get("ranking",{}).get("versions",{})
            actual=data.get("criteria_ids")
            if actual is None and (not versions or data.get("ranking",{}).get("comparison_status")!="verified"):
                continue
            case=dict(contract="preserve_review_criteria",expected=[t["id"] for t in review["data"]["targets"]],
                      actual=actual,actual_count=min((len(v) for v in versions.values()),default=0))
        else:
            with store.connect() as db:
                used=db.execute("SELECT sum(json_extract(data,'$.units')) FROM events WHERE "
                                "kind='film_reservation' AND key=? AND seq<=?",(row["key"],row["seq"])).fetchone()[0]
            case=dict(contract="film_allowance",used=used,limit=data["limit"])
        if check_case(case):
            key=fingerprint([case["contract"],row["seq"]])
            incident=store.record("host_regression_case",key,dict(case=case,observed_event=row["seq"],
                status="reproduced",checker_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()),inputs=[row["seq"]])
            found.append(incident)
    if rows:
        store.record("host_audit_cursor","v1",{"through":rows[-1]["seq"]})
    return found


if __name__=="__main__":
    from longvideoharness import Harness
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory",type=Path)
    args=parser.parse_args()
    if not (args.run_directory/"events.sqlite").is_file():
        parser.error("missing existing events.sqlite")
    store=Harness(args.run_directory)
    audit(store)
    with store.connect() as db:
        for row in db.execute("SELECT seq,data FROM events WHERE kind='host_regression_case' ORDER BY seq"):
            value=json.loads(row["data"])
            print(json.dumps(dict(seq=row["seq"],reproduced=check_case(value["case"]),**value),ensure_ascii=False))
