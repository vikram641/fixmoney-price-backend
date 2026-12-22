"""Stop all writers before apply. Default is read-only; no deletes."""
import argparse
import json
from pathlib import Path
from pymongo import MongoClient
from api.config import settings
from db.master_catalog import master_record


def inspect(db, mappings, session=None):
    eligible=[]
    for m in mappings:
        old,new=m["old_master_id"],m["new_master_id"]
        alias=db.master_aliases.find_one({"_id":old},session=session)
        row=db.platform_listings.find_one({"_id":m["listing_id"]},session=session)
        if not alias or not row:
            raise RuntimeError("Missing alias or listing")
        if any(alias.get(k)!=v for k,v in {"target_master_id":new,"listing_id":m["listing_id"],"platform":m["platform"],"candidate_id":m["candidate_id"]}.items()):
            raise RuntimeError("Alias mismatch")
        record,_=master_record(m["listing_id"],row)
        if not record or record["_id"]!=old:
            raise RuntimeError("Identity changed; manual review required")
        if not db.master_products.find_one({"_id":old},session=session) or not db.master_products.find_one({"_id":new},session=session):
            raise RuntimeError("Missing master")
        if alias["status"]=="ROLLED_BACK" and row.get("master_id")==old:
            continue
        if alias["status"]!="APPROVED" or row.get("master_id")!=new:
            raise RuntimeError("Unexpected alias state")
        eligible.append(m)
    return eligible


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--projection",default="data/live-master-merge-projection.json")
    p.add_argument("--apply",action="store_true")
    a=p.parse_args()
    if settings.production_mode or not settings.mongodb_uri:
        p.error("Non-production configuration required")
    projection=json.loads(Path(a.projection).read_text(encoding="utf-8"))
    mappings=projection["mappings"]
    if projection["status"]!="PROJECTION_VERIFIED" or not mappings or len({m["listing_id"] for m in mappings})!=len(mappings):
        raise ValueError("Invalid projection")
    with MongoClient(settings.mongodb_uri,serverSelectionTimeoutMS=10000) as c:
        db=c[settings.mongodb_database]
        eligible=inspect(db,mappings)
        def rollback(session):
            rows=inspect(db,mappings,session)
            for m in rows:
                r=db.platform_listings.update_one({"_id":m["listing_id"],"master_id":m["new_master_id"]},
                    {"$set":{"master_id":m["old_master_id"],"master_identity_status":"PROVISIONAL"}},session=session)
                t=db.master_aliases.update_one({"_id":m["old_master_id"],"status":"APPROVED"},
                    {"$set":{"status":"ROLLED_BACK"}},session=session)
                if r.modified_count!=1 or t.modified_count!=1:
                    raise RuntimeError("Concurrent change")
            return len(rows)
        changed=0
        if a.apply:
            with c.start_session() as session:
                changed=session.with_transaction(rollback)
        print(json.dumps({"status":"ROLLBACK_COMPLETE" if a.apply else "ROLLBACK_DRY_RUN_COMPLETE",
            "eligible":len(eligible),"restored":changed,"database_writes":a.apply,"source_deletion":False}))


if __name__=="__main__":
    main()
