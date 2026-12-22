"""Additive master catalog. No unverified cross-platform merges or deletions."""
import hashlib
import json
import logging
import os
from pymongo import UpdateOne
from api.config import settings
from api.product_identity import identity

logger = logging.getLogger(__name__)


def master_record(listing_id, row):
    ident, reason = identity(row)
    if ident is None:
        return None, reason
    # Scope to listing and platform until independently verified cross-platform
    # evidence is available. Changed identity gets a new immutable version.
    signature = [ident["brand"], ident["quantity"], ident["title"], ident["attributes"]]
    payload = ["live-master-v1", row["platform"], listing_id, signature]
    master_id = hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()
    return {"_id": master_id, "name": row["name"], "brand": ident["brand"],
            "quantity": ident["quantity"], "image_url": row.get("image_url"),
            "identity_status": "PROVISIONAL", "source_listing_id": listing_id,
            "source_platform": row["platform"], "schema_version": 1}, None


async def persist_masters(db, listings, options):
    if settings.production_mode or os.getenv("ENABLE_MASTER_PERSISTENCE") != "1":
        return
    # Soft budget, not a hard quota. Existing legacy persistence is unchanged.
    stats = await db.command("dbStats")
    limit = int(os.getenv("MASTER_STORAGE_LIMIT_MIB", "400"))
    if limit <= 0 or stats.get("storageSize", 0) + stats.get("indexSize", 0) >= limit * 1024 * 1024:
        logger.warning("MASTER_PERSISTENCE storage budget reached")
        return
    records = {}
    unresolved = 0
    for listing_id, row in listings.items():
        record, reason = master_record(listing_id, row)
        if record is None:
            unresolved += 1
            row["master_id"] = None
            row["master_identity_status"] = "UNRESOLVED"
            continue
        records[listing_id] = record
    if not records:
        return
    result = await db.master_products.bulk_write([
        UpdateOne({"_id": record["_id"]},
                  {"$setOnInsert": {k: v for k, v in record.items() if k != "_id"}},
                  upsert=True)
        for record in records.values()
    ], ordered=False, **options)
    # Only attach references after successful master writes. Legacy fields stay.
    for listing_id, record in records.items():
        listings[listing_id]["master_id"] = record["_id"]
        listings[listing_id]["master_identity_status"] = "PROVISIONAL"
    logger.info("MASTER_PERSISTENCE eligible=%d inserted=%d reused=%d unresolved=%d",
                len(records), result.upserted_count, len(records)-result.upserted_count, unresolved)
