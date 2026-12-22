"""Backfill existing listings; stop API and discovery workers before applying."""
import argparse
import json
from collections import Counter
from pymongo import MongoClient
from api.config import settings
from db.master_catalog import master_record


def run(db, a):
    counts = Counter()
    budget = a.storage_limit_mib * 1024 * 1024
    cursor = db.platform_listings.find({"master_id": None}).sort("_id", 1).limit(a.limit).batch_size(100)
    for row in cursor:
        counts["scanned"] += 1
        listing_id = row.get("listing_id")
        if not isinstance(listing_id, str) or listing_id != row["_id"] or not row.get("platform"):
            counts["invalid_listing"] += 1
            continue
        record, reason = master_record(listing_id, row)
        if record is None:
            counts["unresolved"] += 1
            counts["reason_" + reason] += 1
            continue
        counts["eligible"] += 1
        if not a.apply:
            continue
        if counts["eligible"] == 1 or counts["eligible"] % 25 == 0:
            stats = db.command("dbStats")
            if stats.get("storageSize", 0) + stats.get("indexSize", 0) >= budget:
                return dict(counts), "STORAGE_LIMIT"
        existing = db.master_products.update_one({"_id": record["_id"]},
            {"$setOnInsert": {k:v for k,v in record.items() if k != "_id"}}, upsert=True)
        counts["inserted" if existing.upserted_id is not None else "reused"] += 1
        # Compare the original listing identity fields atomically; never
        # overwrite a link established by another worker.
        guard = {"_id": listing_id, "master_id": None}
        for field in ("listing_id","platform","name","quantity","brand"):
            guard[field] = row.get(field)
        linked = db.platform_listings.update_one(guard, {"$set": {
            "master_id": record["_id"], "master_identity_status": "PROVISIONAL"}})
        counts["linked" if linked.matched_count else "concurrent_change"] += 1
        if counts["eligible"] % 100 == 0:
            print(json.dumps(dict(counts)), flush=True)
    return dict(counts), "BATCH_COMPLETE" if counts["scanned"] == a.limit else "SCAN_COMPLETE"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--limit", type=int, default=10000)
    p.add_argument("--storage-limit-mib", type=int, required=True)
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    if settings.production_mode or not settings.mongodb_uri:
        p.error("Configured non-production environment required")
    if not 1 <= a.limit <= 20000 or a.storage_limit_mib <= 0:
        p.error("Invalid bounds")
    with MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=10000) as client:
        db = client[settings.mongodb_database]
        stats = db.command("dbStats")
        print(json.dumps({"mode":"APPLY" if a.apply else "DRY_RUN",
            "storage_plus_indexes_bytes":stats.get("storageSize",0)+stats.get("indexSize",0),
            "existing_masters":db.master_products.count_documents({}),
            "existing_links":db.platform_listings.count_documents({"master_id":{"$type":"string"}})}), flush=True)
        counts, status = run(db,a)
        print(json.dumps({"status":status, **counts, "source_deletion":False,
                          "scraping":False, "database_writes_enabled":a.apply}), flush=True)


if __name__ == "__main__":
    main()
