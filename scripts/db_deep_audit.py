"""Bounded read-only audit; run python -m scripts.db_deep_audit.
Samples natural cursor order, not random. Never exports document values.
"""
import asyncio
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from bson import BSON
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError
from scripts.db_storage_audit import AuditSettings, error_info

LIMIT = 2000
MAX_BYTES = 16 * 1024 * 1024
TARGETS = ("search_snapshots", "platform_listings", "latest_prices", "price_history")

def summarize(rows, name):
    fields = Counter()
    identities = Counter()
    payloads = Counter()
    days = Counter()
    total = 0
    for row in rows:
        total += len(BSON.encode(row))
        for key, value in row.items():
            fields[key] += len(BSON.encode({key: value})) - 5
        if name == "platform_listings":
            # Exact metadata duplicates only; not evidence of equivalent variants.
            keys = ("platform", "name", "quantity")
            if all(row.get(k) is not None for k in keys):
                identities[tuple(str(row[k]) for k in keys)] += 1
        if name == "search_snapshots":
            response = row.get("response")
            if isinstance(response, dict):
                for group in response.get("results", []):
                    if isinstance(group, dict):
                        for item in group.get("platforms", []):
                            if isinstance(item, dict):
                                digest = hashlib.sha256(BSON.encode({"item": item})).digest()
                                payloads[digest] += 1
        if name == "price_history":
            stamp = row.get("changed_at") or row.get("observed_at") or row.get("created_at")
            if isinstance(stamp, datetime):
                days[stamp.date().isoformat()] += 1
    return {
        "sample_documents": len(rows), "sample_bson_bytes": total,
        "top_field_bytes": dict(fields.most_common(20)),
        "exact_metadata_duplicate_excess": sum(n-1 for n in identities.values()),
        "metadata_identity_eligible": sum(identities.values()),
        "snapshot_repeated_exact_items": sum(n-1 for n in payloads.values()),
        "snapshot_items_examined": sum(payloads.values()),
        "sample_history_events_by_day": dict(sorted(days.items())),
    }

async def audit():
    cfg = AuditSettings()
    if not cfg.mongodb_uri:
        return {"status": "ERROR", "reason": "MONGODB_URI missing"}
    report = {"status": "COMPLETE", "observed_at": datetime.now(timezone.utc).isoformat(),
              "database": cfg.mongodb_database, "collections": {}, "errors": [],
              "notes": ["Natural-order bounded sample; not representative of all documents.",
                        "Exact duplicates are candidates only; no matching or deletion decisions.",
                        "Daily history counts are sampled, not measured full growth.",
                        "No writes, index creation or document values exported."]}
    async with AsyncMongoClient(cfg.mongodb_uri, serverSelectionTimeoutMS=10000,
                                socketTimeoutMS=20000, maxPoolSize=2,
                                appname="fixmoney-deep-audit") as client:
        db = client[cfg.mongodb_database]
        names = await db.list_collection_names(filter={"type": "collection"})
        for name in TARGETS:
            if name not in names:
                report["errors"].append({"collection": name, "reason": "missing"})
                continue
            rows = []
            size = 0
            try:
                stats = await db.command({"collStats": name, "scale": 1})
                async with db[name].find({}).limit(LIMIT).batch_size(32).max_time_ms(15000) as cursor:
                    async for row in cursor:
                        size += len(BSON.encode(row))
                        if size > MAX_BYTES:
                            break
                        rows.append(row)
                result = summarize(rows, name)
                result["collection_documents"] = stats.get("count")
                result["collection_bson_bytes"] = stats.get("size")
                result["collection_index_bytes"] = stats.get("totalIndexSize")
                result["sample_complete"] = len(rows) == stats.get("count")
                report["collections"][name] = result
            except PyMongoError as exc:
                report["errors"].append({"collection": name, **error_info(exc)})
    if report["errors"]:
        report["status"] = "PARTIAL" if report["collections"] else "ERROR"
    return report

if __name__ == "__main__":
    try:
        result = asyncio.run(audit())
    except Exception as exc:
        result = {"status": "ERROR", **error_info(exc)}
    print(json.dumps(result, indent=2, default=str))
    raise SystemExit(0 if result["status"] == "COMPLETE" else 1)
