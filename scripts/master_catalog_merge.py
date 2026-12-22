"""Build an approved merge projection; never mutate source collections."""
import argparse
import json
from pathlib import Path
from pymongo import MongoClient
from scripts.master_catalog_local_integration import URI, DB, validate, import_plan, estimate
from scripts.master_catalog_migration import digest


def project(plan, approvals):
    collections=validate(plan)
    groups={g["_id"]:g for g in collections["master_review_groups"]}
    masters={m["_id"]:dict(m) for m in collections["master_products"]}
    mappings={m["_id"]:dict(m) for m in collections["master_platform_mappings"]}
    approved=set()
    redirects=[]
    for approval in approvals:
        gid=approval["candidate_id"]
        if gid in approved or gid not in groups:
            raise ValueError("Duplicate or unknown approval")
        group=groups[gid]
        if approval.get("group_fingerprint")!=digest(group):
            raise ValueError("Approval fingerprint mismatch")
        if not isinstance(approval.get("evidence"),str) or not approval["evidence"].strip():
            raise ValueError("Identity evidence required")
        if approval.get("decision")!="APPROVE":
            raise ValueError("Explicit approval required")
        approved.add(gid)
        members=group["members"]
        canonical=min(m["master_id"] for m in members)
        masters[canonical]["identity_status"]="REVIEW_APPROVED"
        for m in members:
            old=m["master_id"]
            mappings[m["listing_id"]]["master_id"]=canonical
            if old!=canonical:
                redirects.append({"_id":old,"master_id":canonical,"candidate_id":gid})
                del masters[old]
    if len(mappings)!=len(collections["master_platform_mappings"]):
        raise ValueError("Lost listing")
    if {m["master_id"] for m in mappings.values()}!=set(masters):
        raise ValueError("Broken master references")
    review=[{**g,"status":"REVIEW_APPROVED" if gid in approved else "PENDING_REVIEW"} for gid,g in groups.items()]
    return {"merged_master_products":list(masters.values()),"merged_platform_mappings":list(mappings.values()),
            "merged_review_groups":review,"master_redirects":redirects}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--plan",type=Path,default=Path("data/master-catalog-plan.json"))
    p.add_argument("--approvals",type=Path)
    p.add_argument("--export-review",type=Path)
    p.add_argument("--apply-local",action="store_true")
    a=p.parse_args()
    plan=json.loads(a.plan.read_text(encoding="utf-8"))
    groups=validate(plan)["master_review_groups"]
    if a.export_review:
        by_id={m["_id"]:m for m in plan["master_products"]}
        rows=[{"candidate_id":g["_id"],"group_fingerprint":digest(g),"decision":"PENDING",
               "evidence":"","members":[{**m,"product":by_id[m["master_id"]]} for m in g["members"]]} for g in groups]
        a.export_review.parent.mkdir(parents=True,exist_ok=True)
        with a.export_review.open("x",encoding="utf-8") as f:
            json.dump(rows,f,indent=2,ensure_ascii=False)
    approvals=json.loads(a.approvals.read_text(encoding="utf-8")) if a.approvals else []
    collections=project(plan,approvals)
    report={"approved_groups":len(approvals),"master_products":len(collections["merged_master_products"]),
            "platform_mappings":len(collections["merged_platform_mappings"]),
            "redirects":len(collections["master_redirects"]),"production_writes":False,
            "source_deletion_performed":False,**estimate(collections)}
    if a.apply_local:
        if not approvals:
            raise SystemExit("BLOCKED: no explicit approvals")
        # Separate immutable projection per approval set, never replace source data.
        suffix=digest([plan,sorted(approvals,key=lambda x:x["candidate_id"])])[:24]
        with MongoClient(URI,serverSelectionTimeoutMS=5000) as client:
            db=client["fixmoney_merge_"+suffix]
            report["local_database"]=db.name
            report["first_import"]=import_plan(db,collections)
            report["repeat_import"]=import_plan(db,collections)
            if any(x["inserted"] for x in report["repeat_import"].values()):
                raise ValueError("Idempotency failure")
        report["status"]="LOCAL_PROJECTION_VERIFIED"
    else:
        report["status"]="DRY_RUN_COMPLETE"
    print(json.dumps(report,indent=2))


if __name__=="__main__":
    main()
