"""Read-only MongoDB storage audit. Run from repository root:
python -m scripts.db_storage_audit
No application initialization, index creation, writes or document scans.
"""
import asyncio
import json
from datetime import datetime, timezone
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError
from pydantic_settings import BaseSettings, SettingsConfigDict


class AuditSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")
    mongodb_uri: str = ""
    mongodb_database: str = "fixmoney"


def metrics(stats):
    return {key: stats.get(key) for key in (
        "count", "size", "avgObjSize", "storageSize", "totalIndexSize",
        "totalSize", "nindexes", "indexSizes"
    )}


def error_info(exc):
    return {"type": type(exc).__name__, "code": getattr(exc, "code", None)}


async def audit():
    config = AuditSettings()
    if not config.mongodb_uri:
        return {"status": "ERROR", "reason": "MONGODB_URI missing"}
    report = {"status": "COMPLETE", "observed_at": datetime.now(timezone.utc).isoformat(),
              "database": config.mongodb_database, "units": "bytes",
              "collections": [], "errors": []}
    async with AsyncMongoClient(config.mongodb_uri, serverSelectionTimeoutMS=10000,
                                connectTimeoutMS=10000, socketTimeoutMS=20000,
                                maxPoolSize=2, appname="fixmoney-storage-audit") as client:
        db = client[config.mongodb_database]
        try:
            stats = await db.command({"dbStats": 1, "scale": 1})
            report["database_stats"] = {key: stats.get(key) for key in (
                "collections", "objects", "avgObjSize", "dataSize", "storageSize",
                "indexSize", "totalSize", "indexes")}
        except PyMongoError as exc:
            report["errors"].append({"operation": "dbStats", **error_info(exc)})
        try:
            names = await db.list_collection_names(filter={"type": "collection"})
        except PyMongoError as exc:
            report["errors"].append({"operation": "listCollections", **error_info(exc)})
            names = []
        for name in sorted(names):
            try:
                stats = await db.command({"collStats": name, "scale": 1})
                report["collections"].append({"name": name, **metrics(stats)})
            except PyMongoError as exc:
                report["errors"].append({"operation": "collStats", "collection": name,
                                         **error_info(exc)})
        report["collections"].sort(key=lambda row: (row.get("size") or 0) +
                                   (row.get("totalIndexSize") or 0), reverse=True)
        report["logical_data_plus_index_bytes"] = sum(
            (row.get("size") or 0) + (row.get("totalIndexSize") or 0)
            for row in report["collections"])
        report["notes"] = [
            "Logical data plus index size is an estimate, not Atlas billed quota usage.",
            "Compare against Atlas dashboard; database scope excludes other databases.",
            "Duplicate analysis, history age and growth require a separate bounded audit.",
            "No documents read or modified; no indexes created."
        ]
        if report["errors"]:
            report["status"] = "PARTIAL" if report["collections"] or "database_stats" in report else "ERROR"
    return report


if __name__ == "__main__":
    try:
        result = asyncio.run(audit())
    except Exception as exc:
        result = {"status": "ERROR", **error_info(exc)}
    print(json.dumps(result, indent=2, default=str))
    raise SystemExit(0 if result["status"] == "COMPLETE" else 1)
