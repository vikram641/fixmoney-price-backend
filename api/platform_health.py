from datetime import datetime, timedelta, timezone
from db.mongo import database, snapshot_key

FAILURE_LIMIT = 3
COOLDOWN_SECONDS = 900
from pydantic import BaseModel, Field
from fastapi import APIRouter, Header, HTTPException
from api.config import settings
from secrets import compare_digest

router = APIRouter(prefix="/v1/admin", tags=["monitoring"])

class HealthConfig(BaseModel):
    failure_limit: int = Field(default=3, ge=1, le=20)
    cooldown_seconds: int = Field(default=900, ge=60, le=86400)
    rate_limit_cooldown_seconds: int = Field(default=1800, ge=60, le=86400)

async def health_config(db):
    doc = await db.system_configs.find_one({"_id": "platform_health"})
    return HealthConfig.model_validate(doc or {})

@router.get("/platform-health")
async def platform_health(x_collection_token: str = Header(default="")):
    if not settings.collection_token or not compare_digest(x_collection_token.encode('utf-8'), settings.collection_token.encode('utf-8')):
        raise HTTPException(403, "Forbidden")
    db = database()
    if db is None:
        raise HTTPException(503, "Database unavailable")
    rows = await db.platform_health.find({}, {"_id": 0}).limit(500).to_list(length=500)
    now = datetime.now(timezone.utc)
    for row in rows:
        until = row.get("cooldown_until")
        row["circuit_open"] = bool(until and until.replace(tzinfo=timezone.utc) > now)
    return {"config": (await health_config(db)).model_dump(), "platforms": rows}

TECHNICAL_FAILURES = {"ERROR", "TIMEOUT", "AUTH_REQUIRED", "RATE_LIMITED"}
_rate_limit_until = {}

async def rate_limit_active(platform):
    now = datetime.now(timezone.utc)
    if _rate_limit_until.get(platform, now) > now:
        return True
    db = database()
    if db is None:
        return False
    return bool(await db.platform_health.find_one({
        "_id": "rate_limit:" + platform, "cooldown_until": {"$gt": now}
    }))

async def record_rate_limit(platform):
    now = datetime.now(timezone.utc)
    _rate_limit_until[platform] = now + timedelta(seconds=1800)
    db = database()
    if db is None:
        return
    config = await health_config(db)
    until = now + timedelta(seconds=config.rate_limit_cooldown_seconds)
    _rate_limit_until[platform] = until
    await db.platform_health.update_one({"_id": "rate_limit:" + platform},
        {"$max": {"cooldown_until": until}, "$set": {"platform": platform,
         "scope": "platform", "last_status": "RATE_LIMITED", "last_checked_at": now}}, upsert=True)


def health_key(platform, pin, lat, lon):
    return snapshot_key(platform, pin, lat, lon, [])

async def cooling_down(platform, pin, lat, lon):
    db = database()
    if db is None:
        return False
    return bool(await db.platform_health.find_one({
        "_id": health_key(platform, pin, lat, lon),
        "cooldown_until": {"$gt": datetime.now(timezone.utc)}
    }))

async def record_health(status, pin, lat, lon):
    db = database()
    if db is None:
        return
    if status.status not in TECHNICAL_FAILURES | {"SUCCESS", "EMPTY_OR_UNAVAILABLE"}:
        return
    now = datetime.now(timezone.utc)
    key = health_key(status.platform, pin, lat, lon)
    failed = status.status in TECHNICAL_FAILURES
    fields = {"platform": status.platform, "pin": pin, "lat": lat, "lon": lon,
              "last_status": status.status, "last_checked_at": now}
    if not failed:
        fields.update(consecutive_failures=0, cooldown_until=now)
    increments = {"checks": 1}
    if failed:
        increments.update(consecutive_failures=1, failures=1)
    elif status.status == "SUCCESS":
        increments["successes"] = 1
    else:
        increments["empty_responses"] = 1
    from pymongo import ReturnDocument
    doc = await db.platform_health.find_one_and_update(
        {"_id": key}, {"$set": fields, "$inc": increments},
        upsert=True, return_document=ReturnDocument.AFTER)
    config = await health_config(db)
    if failed and doc["consecutive_failures"] >= config.failure_limit:
        await db.platform_health.update_one({"_id": key}, {"$set": {
            "cooldown_until": now + timedelta(seconds=config.cooldown_seconds)}})
