import argparse
import json
from collections import Counter, defaultdict
from pymongo import MongoClient
from api.config import settings
from api.product_identity import identity


def audit(rows):
    buckets = defaultdict(list)
    reasons = Counter()
    sources = Counter()
    samples = defaultdict(list)
    for row in rows:
        ident, reason = identity(row)
        if reason:
            reasons[reason] += 1
            continue
        sources[ident["brand_source"]] += 1
        key = (ident["brand"],ident["quantity"],ident["canonical"],ident["attributes"])
        buckets[key].append((row,ident))
    counts = defaultdict(Counter)
    ambiguous = 0
    for group in buckets.values():
        if len(group)<2:
            continue
        platforms = [r.get("platform") for r,i in group]
        if not all(platforms) or len(set(platforms))!=len(platforms):
            ambiguous += len(group)
            continue
        tier = ("unknown_brand_review" if not group[0][1]["brand"] else
                "known_brand_exact_review" if len({i["title"] for r,i in group})==1
                else "punctuation_review")
        counts[tier]["groups"] += 1
        counts[tier]["potential_redundant_records"] += len(group)-1
        if len(samples[tier])<10:
            samples[tier].append([{k:r.get(k) for k in ("platform","name","quantity","listing_id")} for r,i in group])
    return {"total_platform_listings":len(rows),"identity_eligible_rows":sum(sources.values()),
            "brand_sources":dict(sources),"rejection_reasons":dict(reasons),
            "ambiguous_same_platform_rows":ambiguous,"candidate_tiers":{k:dict(v) for k,v in counts.items()},
            "candidate_samples":dict(samples),"database_writes":False,"scraping_performed":False,
            "note":"All tiers require review. No fuzzy auto-merge, barcode verification or confirmed unique count."}


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--limit",type=int,default=20000)
    a=p.parse_args()
    if not 1<=a.limit<=100000:
        p.error("limit must be 1..100000")
    with MongoClient(settings.mongodb_uri,serverSelectionTimeoutMS=10000) as client:
        rows=list(client[settings.mongodb_database].platform_listings.find({}, {k:1 for k in ("platform","name","quantity","brand","listing_id")}).sort("_id",1).limit(a.limit+1).max_time_ms(60000))
    result=audit(rows[:a.limit])
    result["truncated"]=len(rows)>a.limit
    print(json.dumps(result,indent=2,default=str))


if __name__=="__main__":
    main()
