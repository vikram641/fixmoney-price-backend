"""Metadata-only merge projection; never modifies MongoDB."""
import argparse
import json
from pathlib import Path
from pymongo import MongoClient
from api.config import settings
from scripts.live_master_dedup import plan


def project(current, approvals):
    groups = {g["candidate_id"]:g for g in current["groups"]}
    seen = set()
    mappings = []
    for approval in approvals:
        cid = approval["candidate_id"]
        if cid in seen or cid not in groups:
            raise ValueError("Duplicate or stale candidate: "+cid)
        seen.add(cid)
        group = groups[cid]
        if (approval["decision"] != "APPROVE_LOCAL_PROJECTION"
                or approval["fingerprint"] != group["fingerprint"]
                or not approval.get("evidence")):
            raise ValueError("Invalid or stale approval: "+cid)
        target = min(m["master_id"] for m in group["members"])
        for m in group["members"]:
            if m["master_id"] != target:
                mappings.append({"listing_id":m["_id"],"platform":m["platform"],
                    "old_master_id":m["master_id"],"new_master_id":target,
                    "candidate_id":cid,"fingerprint":group["fingerprint"]})
    if len({m["listing_id"] for m in mappings}) != len(mappings):
        raise ValueError("Overlapping listing mappings")
    return mappings


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--approvals",default="data/live-master-approvals.json")
    p.add_argument("--output",default="data/live-master-merge-projection.json")
    p.add_argument("--limit",type=int,default=20000)
    a=p.parse_args()
    if not 1<=a.limit<=100000 or not settings.mongodb_uri:
        p.error("Invalid configuration")
    approvals=json.loads(Path(a.approvals).read_text(encoding="utf-8"))
    with MongoClient(settings.mongodb_uri,serverSelectionTimeoutMS=10000) as c:
        current=plan(c[settings.mongodb_database],a.limit)
    if current["summary"].get("dangling_links"):
        raise RuntimeError("Dangling master references")
    mappings=project(current,approvals)
    result={"status":"PROJECTION_VERIFIED","approved_groups":len(approvals),
            "references_to_change":len(mappings),"database_writes":False,
            "source_deletion":False,"mappings":mappings,
            "rollback_mappings":[{**m,"old_master_id":m["new_master_id"],
                "new_master_id":m["old_master_id"]} for m in mappings]}
    with Path(a.output).open("x",encoding="utf-8") as f:
        json.dump(result,f,indent=2)
    print(json.dumps({k:v for k,v in result.items() if k not in ("mappings","rollback_mappings")}))


if __name__=="__main__":
    main()
