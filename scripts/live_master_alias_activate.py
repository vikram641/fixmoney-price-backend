"""Activate reviewed metadata mappings only with explicit acceptance.
Stop all API and collection workers before apply. Requires Mongo transactions.
No master or listing deletion.
"""
import argparse
import json
from pathlib import Path
from pymongo import MongoClient
from api.config import settings
from scripts.live_master_dedup import plan
from scripts.live_master_merge_projection import project


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--approvals",default="data/live-master-approvals.json")
    p.add_argument("--apply",action="store_true")
    p.add_argument("--accept-metadata-only",action="store_true")
    a=p.parse_args()
    if settings.production_mode or not settings.mongodb_uri:
        p.error("Non-production configuration required")
    if a.apply and not a.accept_metadata_only:
        p.error("Explicit acceptance of metadata-only matching required")
    approvals=json.loads(Path(a.approvals).read_text(encoding="utf-8"))
    with MongoClient(settings.mongodb_uri,serverSelectionTimeoutMS=10000) as c:
        db=c[settings.mongodb_database]
        current=plan(db,20000)
        if current["summary"].get("dangling_links"):
            raise RuntimeError("Dangling links")
        mappings=project(current,approvals)
        if not mappings:
            raise RuntimeError("Empty projection")
        if a.apply:
            groups={g["candidate_id"]:g for g in current["groups"]}
            def activate(session):
                for cid in {m["candidate_id"] for m in mappings}:
                    for member in groups[cid]["members"]:
                        row=db.platform_listings.find_one({"_id":member["_id"]},session=session)
                        if not row or any(row.get(k)!=v for k,v in member.items()):
                            raise RuntimeError("Listing changed since review")
                        if db.master_products.count_documents({"_id":member["master_id"]},session=session)!=1:
                            raise RuntimeError("Missing master")
                        if db.platform_listings.count_documents({"master_id":member["master_id"]},session=session)!=1:
                            raise RuntimeError("Master references changed")
                for m in mappings:
                    alias={"_id":m["old_master_id"],"target_master_id":m["new_master_id"],
                           "listing_id":m["listing_id"],"platform":m["platform"],
                           "candidate_id":m["candidate_id"],"status":"APPROVED",
                           "evidence_type":"METADATA_ONLY"}
                    db.master_aliases.insert_one(alias,session=session)
                    r=db.platform_listings.update_one({"_id":m["listing_id"],"master_id":m["old_master_id"]},
                        {"$set":{"master_id":m["new_master_id"],"master_identity_status":"REVIEW_APPROVED"}},session=session)
                    if r.modified_count!=1:
                        raise RuntimeError("Reference update failed")
            with c.start_session() as session:
                session.with_transaction(activate)
        print(json.dumps({"status":"ACTIVATED" if a.apply else "DRY_RUN_COMPLETE",
            "approved_groups":len(approvals),"aliases":len(mappings),
            "database_writes":a.apply,"source_deletion":False,
            "metadata_only":True}))


if __name__=="__main__":
    main()
