"""Local-only merge rehearsal; never connects to configured Atlas."""
import argparse
import json
from pathlib import Path
from pymongo import MongoClient
from scripts.live_master_dedup import digest


def run(db, projection):
    mappings=projection["mappings"]
    if projection["status"]!="PROJECTION_VERIFIED" or not mappings:
        raise ValueError("Verified nonempty projection required")
    if len({m["listing_id"] for m in mappings})!=len(mappings):
        raise ValueError("Duplicate listing")
    for m in mappings:
        if m["old_master_id"]==m["new_master_id"]:
            raise ValueError("Invalid self mapping")
        for mid in (m["old_master_id"],m["new_master_id"]):
            db.master_products.update_one({"_id":mid},{"$setOnInsert":{"synthetic":True}},upsert=True)
        db.platform_listings.update_one({"_id":m["listing_id"]},
            {"$setOnInsert":{"master_id":m["old_master_id"],"platform":m["platform"]}},upsert=True)
    def move(reverse=False):
        changed=0
        for m in mappings:
            old,new=m["old_master_id"],m["new_master_id"]
            if reverse: old,new=new,old
            row=db.platform_listings.find_one({"_id":m["listing_id"]})
            if row["master_id"]==new: continue
            if row["master_id"]!=old: raise RuntimeError("Unexpected reference")
            result=db.platform_listings.update_one({"_id":m["listing_id"],"master_id":old},
                                                  {"$set":{"master_id":new}})
            if result.modified_count!=1: raise RuntimeError("Concurrent modification")
            changed+=1
        return changed
    first=move()
    repeat=move()
    rollback=move(True)
    if repeat or rollback!=len(mappings): raise RuntimeError("Rehearsal failed")
    for m in mappings:
        if db.platform_listings.find_one({"_id":m["listing_id"]})["master_id"]!=m["old_master_id"]:
            raise RuntimeError("Rollback verification failed")
    return {"status":"LOCAL_REHEARSAL_VERIFIED","references":len(mappings),
            "first_merge":first,"repeat_merge":repeat,"rollback":rollback,
            "production_writes":False,"source_deletion":False}


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--projection",default="data/live-master-merge-projection.json")
    a=p.parse_args()
    projection=json.loads(Path(a.projection).read_text(encoding="utf-8"))
    with MongoClient("mongodb://127.0.0.1:27018/?directConnection=true",serverSelectionTimeoutMS=5000) as c:
        db=c["fixmoney_merge_rehearsal_"+digest(projection)[:16]]
        print(json.dumps(run(db,projection)))


if __name__=="__main__":
    main()
