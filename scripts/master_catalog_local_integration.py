"""Import provisional master plan into isolated local Mongo only."""
import argparse
import json
from pathlib import Path
from bson import BSON
from pymongo import MongoClient
from scripts.master_catalog_migration import digest

URI = "mongodb://127.0.0.1:27018/?directConnection=true"
DB = "fixmoney_master_catalog_poc"


def validate(plan):
    if plan.get("schema_version") != 1:
        raise ValueError("Unsupported schema")
    masters=plan["master_products"]
    mappings=plan["platform_mappings"]
    reviews=plan["review_groups"]
    ids={m["_id"] for m in masters}
    listings={m["_id"] for m in mappings}
    if len(ids)!=len(masters) or len(listings)!=len(mappings) or len(ids)!=len(listings):
        raise ValueError("Duplicate or missing IDs")
    if {m["master_id"] for m in mappings}!=ids:
        raise ValueError("Invalid mapping references")
    if any(m["_id"]!=digest(["master-v1",m["source_listing_id"]]) or m["identity_status"]!="PROVISIONAL" for m in masters):
        raise ValueError("Invalid provisional master")
    if any(m["master_id"]!=digest(["master-v1",m["_id"]]) for m in mappings):
        raise ValueError("Unexpected merged mapping")
    used=set()
    by_listing={m["_id"]:m for m in mappings}
    for group in reviews:
        members=group["members"]
        if group["status"]!="PENDING_REVIEW" or len(members)<2 or len({m["platform"] for m in members})!=len(members):
            raise ValueError("Invalid review group")
        for m in members:
            listing=m["listing_id"]
            if listing in used or listing not in by_listing:
                raise ValueError("Overlapping or missing review member")
            source=by_listing[listing]
            if m["master_id"]!=source["master_id"] or m["platform"]!=source["platform"]:
                raise ValueError("Review mapping mismatch")
            used.add(listing)
    return {"master_products":masters,"master_platform_mappings":mappings,
            "master_review_groups":[{"_id":g["candidate_id"],**g} for g in reviews]}


def estimate(collections):
    sizes={k:sum(len(BSON.encode(d)) for d in docs) for k,docs in collections.items()}
    return {"raw_bson_bytes_by_collection":sizes,"raw_bson_total_bytes":sum(sizes.values()),
            "raw_bson_total_mib":round(sum(sizes.values())/1048576,3),
            "note":"Raw BSON only; actual disk usage and indexes differ. No production storage authorization."}


def import_plan(db, collections):
    # Preflight all collections before any insert; never overwrite existing records.
    for name,docs in collections.items():
        expected={d["_id"]:d for d in docs}
        for old in db[name].find({}):
            if old["_id"] not in expected or old!=expected[old["_id"]]:
                raise ValueError("Existing local data differs; use a fresh isolated database")
    result={}
    for name,docs in collections.items():
        inserted=0
        for doc in docs:
            r=db[name].update_one({"_id":doc["_id"]},{"$setOnInsert":{k:v for k,v in doc.items() if k!="_id"}},upsert=True)
            inserted+=int(r.upserted_id is not None)
        actual={d["_id"]:d for d in db[name].find({})}
        if actual!={d["_id"]:d for d in docs}:
            raise ValueError("Post-import verification failed")
        result[name]={"inserted":inserted,"verified":len(actual)}
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--plan",type=Path,default=Path("data/master-catalog-plan.json"))
    p.add_argument("--apply-local",action="store_true")
    a=p.parse_args()
    collections=validate(json.loads(a.plan.read_text(encoding="utf-8")))
    report=estimate(collections)
    if a.apply_local:
        with MongoClient(URI,serverSelectionTimeoutMS=5000) as client:
            db=client[DB]
            report["first_import"]=import_plan(db,collections)
            report["repeat_import"]=import_plan(db,collections)
            if any(x["inserted"] for x in report["repeat_import"].values()):
                raise ValueError("Idempotency failure")
            stats=db.command("dbStats")
            report["local_storage_plus_indexes_bytes"]=stats.get("storageSize",0)+stats.get("indexSize",0)
        report["status"]="LOCAL_IMPORT_VERIFIED"
    else:
        report["status"]="ESTIMATE_COMPLETE"
    report["production_writes"]=False
    report["source_deletion_performed"]=False
    print(json.dumps(report,indent=2))


if __name__=="__main__":
    main()
