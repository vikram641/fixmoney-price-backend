"""Inspect refresh readiness without changing configuration or scraping."""
import asyncio
import json
from datetime import datetime, timezone, timedelta
import psutil
from pymongo import AsyncMongoClient
from redis.asyncio import Redis
from api.config import settings
from api.load_control import WorkerConfig
from api.refresh_policy import RefreshPolicy, eligible_snapshots

async def main():
    if not settings.mongodb_uri:
        raise RuntimeError("MongoDB is not configured")
    now = datetime.now(timezone.utc)
    async with AsyncMongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=10000) as client:
        db = client[settings.mongodb_database]
        config = WorkerConfig.model_validate(await db.system_configs.find_one({"_id": "collection_engine"}) or {
            "refresh_interval_seconds": max(900, min(86400, settings.refresh_interval_seconds)),
            "refresh_batch_size": max(1, min(10, settings.refresh_batch_size))})
        policy = RefreshPolicy.model_validate(await db.system_configs.find_one({"_id": "refresh_policy"}) or {})
        cpu = await asyncio.to_thread(psutil.cpu_percent, 0.5)
        ram = psutil.virtual_memory().percent
        due = await eligible_snapshots(db, policy, now, 50)
        location = {"pin": "122001", "lat": 28.46, "lon": 77.06}
        cutoff = now - timedelta(seconds=900)
        total = await db.latest_prices.count_documents(location)
        fresh = await db.latest_prices.count_documents({**location, "observed_at": {"$gte": cutoff}})
        redis_status = "NOT_CONFIGURED"
        if settings.redis_url:
            conn = Redis.from_url(settings.redis_url, socket_connect_timeout=5, socket_timeout=3)
            try:
                redis_status = "OK" if await conn.ping() else "FAILED"
            except Exception as exc:
                redis_status = type(exc).__name__
            finally:
                await conn.aclose()
        print(json.dumps({
            "refresh_enabled": settings.refresh_enabled,
            "collection_enabled": settings.collection_enabled,
            "worker": config.model_dump(),
            "cpu_percent": cpu, "ram_percent": ram,
            "load_allows_collection": config.enabled and cpu < config.cpu_threshold and ram < config.ram_threshold,
            "redis_ping": redis_status,
            "refresh_policy": policy.model_dump(),
            "due_snapshots_sample_count": len(due),
            "due_sample_limit": 50,
            "due_samples": [{k: d.get(k) for k in ("query_key", "pin", "platforms", "interval", "due_at")} for d in due[:10]],
            "location": location, "latest_rows": total, "fresh_rows": fresh,
            "stale_rows": total - fresh,
            "database_writes": False, "scraping_performed": False
        }, indent=2, default=str))

if __name__ == "__main__":
    asyncio.run(main())
