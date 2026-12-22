"""Read-only live catalog deduplication planning. No merge or deletion."""
import argparse
import hashlib
import json
from collections import defaultdict, Counter
from pathlib import Path
from pymongo import MongoClient
from api.config import settings
from api.product_identity import identity
from db.master_catalog import master_record


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    default=str).encode()).hexdigest()


def plan(db, limit):
    rows = list(db.platform_listings.find({}, {"name":1,"quantity":1,"brand":1,
        "platform":1,"listing_id":1,"master_id":1,"image_url":1,"product_url":1})
        .sort("_id",1).limit(limit+1))
    if len(rows)>limit:
        raise RuntimeError("Incomplete catalog scan; increase limit")
    ids = list({r["master_id"] for r in rows if isinstance(r.get("master_id"),str)})
    masters = {}
    for i in range(0,len(ids),500):
        masters.update({r["_id"]:r for r in db.master_products.find({"_id":{"$in":ids[i:i+500]}})})
    buckets = defaultdict(list)
    refs = Counter(r.get("master_id") for r in rows if isinstance(r.get("master_id"),str))
    counts = Counter(total_listings=len(rows), linked_listings=sum(refs.values()))
    for row in rows:
        mid = row.get("master_id")
        if not isinstance(mid,str):
            counts["unlinked"] += 1
            continue
        if mid not in masters:
            counts["dangling_links"] += 1
            continue
        if row.get("listing_id") != row["_id"] or not row.get("platform"):
            counts["invalid_listing"] += 1
            continue
        expected, _ = master_record(row["_id"],row)
        if not expected or expected["_id"] != mid or refs[mid]!=1:
            counts["changed_or_shared_identity"] += 1
            continue
        ident, _ = identity(row)
        key = (ident["brand"],ident["quantity"],ident["title"],ident["attributes"])
        buckets[key].append(row)
    groups = []
    for key, members in buckets.items():
        if len(members)<2:
            continue
        if len({m["platform"] for m in members})!=len(members):
            counts["ambiguous_rows"] += len(members)
            continue
        members.sort(key=lambda m:m["_id"])
        groups.append({"candidate_id":digest([m["_id"] for m in members]),
            "fingerprint":digest(members),"brand":key[0],"quantity":key[1],
            "title":key[2],"members":members,"decision":"PENDING_REVIEW",
            "evidence":"","tier":"KNOWN_BRAND_EXACT" if key[0] else "UNKNOWN_BRAND_EXACT"})
    groups.sort(key=lambda g:g["candidate_id"])
    counts["review_groups"]=len(groups)
    counts["potential_redundant_masters"]=sum(len(g["members"])-1 for g in groups)
    return {"schema_version":1,"summary":dict(counts),"groups":groups,
            "database_writes":False,"source_deletion":False}


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--limit",type=int,default=20000)
    p.add_argument("--output",default="data/live-master-review.json")
    a=p.parse_args()
    if not 1<=a.limit<=100000 or not settings.mongodb_uri:
        p.error("Invalid limit or MongoDB configuration")
    with MongoClient(settings.mongodb_uri,serverSelectionTimeoutMS=10000) as c:
        result=plan(c[settings.mongodb_database],a.limit)
    path=Path(a.output)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("x",encoding="utf-8") as f:
        json.dump(result,f,ensure_ascii=False,indent=2,default=str)
    print(json.dumps({"status":"REVIEW_PLAN_COMPLETE",**result["summary"],
                      "output":str(path),"database_writes":False,"source_deletion":False}))


if __name__=="__main__":
    main()
