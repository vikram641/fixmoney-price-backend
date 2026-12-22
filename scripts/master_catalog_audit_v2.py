"""Read-only candidate audit. No tier authorizes a persistent SKU merge."""
import argparse
import json
import re
from collections import Counter, defaultdict
from itertools import combinations
from pymongo import MongoClient
from rapidfuzz import fuzz
from api.config import settings
from api.matching import (extract_brand, extract_attributes, normalize_text,
                          normalize_quantity, comparison_name, products_match)
from api.models import PlatformProduct


def inspect(row):
    name = row.get("name")
    if not isinstance(name, str) or not name.strip():
        return None, ["missing_name"]
    title = " ".join(normalize_text(name).split())
    brand = extract_brand(name)
    raw_brand = row.get("brand")
    if isinstance(raw_brand, str) and raw_brand.strip():
        brand = " ".join(normalize_text(raw_brand).split())
    declared = normalize_quantity(row.get("quantity"))
    embedded = normalize_quantity(name)
    reasons = []
    if not brand:
        reasons.append("unknown_brand")
    if declared and embedded and declared != embedded:
        reasons.append("quantity_conflict")
    if row.get("quantity") and not declared:
        reasons.append("unparseable_declared_quantity")
    quantity = declared or embedded
    if not quantity:
        reasons.append("missing_quantity")
    elif not re.fullmatch(r"(?:[1-9]\d*x)?(?:\d+(?:\.\d+)?)(?:ml|g|pcs)", quantity):
        reasons.append("complex_quantity")
    if re.search(r"\b(?:combo|bundle|assorted|pack of|free|approx)\b", title):
        reasons.append("pack_or_offer_review")
    if not row.get("platform"):
        reasons.append("missing_platform")
    if reasons:
        return None, reasons
    attrs = tuple(sorted((k, tuple(sorted(v))) for k,v in extract_attributes(name).items()))
    return (brand, quantity, title, comparison_name(name), attrs), []


def audit(rows):
    reasons = Counter()
    rejected_samples = defaultdict(list)
    buckets = defaultdict(list)
    unresolved = 0
    for row in rows:
        key, errors = inspect(row)
        if errors:
            unresolved += 1
            for error in errors:
                reasons[error] += 1
                if len(rejected_samples[error]) < 5:
                    rejected_samples[error].append({k:row.get(k) for k in ("platform","name","quantity","brand")})
        else:
            buckets[key[:2]].append((row,key))
    pairs = Counter()
    samples = defaultdict(list)
    exact_buckets = defaultdict(list)
    normalized_buckets = defaultdict(list)
    for bucket in buckets.values():
        for row,key in bucket:
            exact_buckets[(key[0],key[1],key[2],key[4])].append(row)
            normalized_buckets[(key[0],key[1],key[3],key[4])].append(row)
        for (a,ka),(b,kb) in combinations(bucket,2):
            if a["platform"] == b["platform"]:
                continue
            if ka[4] != kb[4]:
                continue
            if ka[2] == kb[2]:
                tier = "exact_title"
            elif ka[3] and ka[3] == kb[3]:
                tier = "normalized_title_review"
            elif ka[3] and kb[3] and fuzz.token_sort_ratio(ka[3],kb[3]) >= 90:
                pa = PlatformProduct(platform=a["platform"],name=a["name"],quantity=a.get("quantity"),price=0)
                pb = PlatformProduct(platform=b["platform"],name=b["name"],quantity=b.get("quantity"),price=0)
                if not products_match(pa,pb):
                    continue
                tier = "fuzzy_review"
            else:
                continue
            pairs[tier] += 1
            if len(samples[tier]) < 15:
                samples[tier].append([{k:r.get(k) for k in ("platform","name","quantity","listing_id")} for r in (a,b)])
    def summarize(groups):
        valid = [g for g in groups.values() if len(g)>1 and len({r["platform"] for r in g})==len(g)]
        return {"groups":len(valid),"potential_redundant_records":sum(len(g)-1 for g in valid)}
    return {
        "total_platform_listings":len(rows),
        "platform_counts":dict(Counter(r.get("platform","unknown") for r in rows)),
        "identity_eligible_rows":len(rows)-unresolved,
        "unresolved_rows":unresolved,
        "rejection_reasons":dict(reasons),
        "rejection_samples":dict(rejected_samples),
        "exact_title_candidates":summarize(exact_buckets),
        "normalized_title_candidates_including_exact":summarize(normalized_buckets),
        "cross_platform_candidate_pairs":dict(pairs),
        "candidate_samples":dict(samples),
        "database_writes":False,
        "scraping_performed":False,
        "note":"Reasons may overlap. Pair counts are not duplicate counts. Normalized and fuzzy matches require review; no barcode verification or merge authorization."
    }


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit",type=int,default=20000)
    args=parser.parse_args()
    if not 1<=args.limit<=100000:
        parser.error("limit must be 1..100000")
    with MongoClient(settings.mongodb_uri,serverSelectionTimeoutMS=10000) as client:
        fields={k:1 for k in ("platform","name","quantity","brand","listing_id")}
        rows=list(client[settings.mongodb_database].platform_listings.find({},fields).sort("_id",1).limit(args.limit+1).max_time_ms(60000))
    result=audit(rows[:args.limit])
    result["truncated"]=len(rows)>args.limit
    print(json.dumps(result,indent=2,default=str))


if __name__=="__main__":
    main()
