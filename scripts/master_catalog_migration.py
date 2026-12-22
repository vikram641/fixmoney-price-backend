"""Local dry-run only. No Mongo writes or automatic candidate merges."""
import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from pymongo import MongoClient
from api.config import settings
from api.product_identity import identity


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()


def build_plan(rows):
    masters, mappings = [], []
    candidates = defaultdict(list)
    seen = set()
    rejected = Counter()
    for row in rows:
        listing = row.get("listing_id")
        platform = row.get("platform")
        if not isinstance(listing,str) or not listing or not isinstance(platform,str) or not platform:
            raise ValueError("Missing listing ID or platform; migration blocked")
        if listing in seen:
            raise ValueError("Duplicate listing ID; migration blocked")
        seen.add(listing)
        ident, reason = identity(row)
        master_id = digest(["master-v1",listing])
        masters.append({"_id":master_id,"name":row.get("name"),"image_url":row.get("image_url"),
                        "brand":ident["brand"] if ident else row.get("brand"),
                        "quantity":ident["quantity"] if ident else row.get("quantity"),
                        "identity_status":"PROVISIONAL","source_listing_id":listing})
        mappings.append({"_id":listing,"master_id":master_id,"platform":platform,
                         "product_url":row.get("product_url"),"source_fingerprint":digest(row)})
        if reason:
            rejected[reason]+=1
        else:
            key=(ident["brand"],ident["quantity"],ident["canonical"],ident["attributes"])
            candidates[key].append((listing,platform,master_id))
    review=[]
    ambiguous=0
    for key, members in candidates.items():
        if len(members)<2:
            continue
        if len({m[1] for m in members})!=len(members):
            ambiguous+=len(members)
            continue
        review.append({"candidate_id":digest(["review-v1",key]),"status":"PENDING_REVIEW",
                       "brand":key[0],"quantity":key[1],"canonical_title":key[2],
                       "members":[{"listing_id":m[0],"platform":m[1],"master_id":m[2]} for m in members]})
    if len(masters)!=len(mappings) or {m["_id"] for m in masters}!={m["master_id"] for m in mappings}:
        raise ValueError("Mapping integrity failure")
    summary={"source_listings":len(rows),"provisional_masters":len(masters),"platform_mappings":len(mappings),
             "review_groups":len(review),"potential_redundant_records":sum(len(g["members"])-1 for g in review),
             "ambiguous_same_platform_rows":ambiguous,"rejection_reasons":dict(rejected),
             "automatic_merges":0,"database_writes":False,"source_deletion_performed":False}
    return {"schema_version":1,"summary":summary,"master_products":masters,"platform_mappings":mappings,"review_groups":review}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--limit",type=int,default=20000)
    p.add_argument("--output",type=Path,default=Path("data/master-catalog-plan.json"))
    a=p.parse_args()
    if not 1<=a.limit<=100000:
        p.error("limit must be 1..100000")
    with MongoClient(settings.mongodb_uri,serverSelectionTimeoutMS=10000) as client:
        rows=list(client[settings.mongodb_database].platform_listings.find({}, {k:1 for k in ("platform","name","quantity","brand","listing_id","image_url","product_url")}).sort("_id",1).limit(a.limit+1).max_time_ms(60000))
    if len(rows)>a.limit:
        raise SystemExit("BLOCKED: incomplete scan; increase --limit")
    plan=build_plan(rows)
    a.output.parent.mkdir(parents=True,exist_ok=True)
    tmp=a.output.with_suffix(a.output.suffix+".tmp")
    tmp.write_text(json.dumps(plan,indent=2,ensure_ascii=False,default=str),encoding="utf-8")
    tmp.replace(a.output)
    print(json.dumps({**plan["summary"],"status":"DRY_RUN_COMPLETE","output":str(a.output)},indent=2))


if __name__=="__main__":
    main()
