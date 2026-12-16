from datetime import datetime, timedelta, timezone
from db.mongo import database, snapshot_key

FAILURE_LIMIT = 3
COOLDOWN_SECONDS = 900
TECHNICAL_FAILURES = {"ERROR", "TIMEOUT", "AUTH_REQUIRED"}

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
    if failed and doc["consecutive_failures"] >= FAILURE_LIMIT:
        await db.platform_health.update_one({"_id": key}, {"$set": {
            "cooldown_until": now + timedelta(seconds=COOLDOWN_SECONDS)}})
