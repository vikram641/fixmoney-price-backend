from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, Query
from pymongo.errors import PyMongoError
from db.mongo import database, snapshot_key

router = APIRouter(prefix="/v1/products", tags=["catalog"])


@router.get("/search")
async def catalog_search(
    query: str = Query(min_length=1, max_length=200),
    pin: str = Query(pattern=r"^[0-9]{6}$"),
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180),
    platforms: list[str] = Query(default=["blinkit", "zepto", "flipkart"]),
):
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog database not configured")
    key = snapshot_key(query, pin, lat, lon, platforms)
    try:
        doc = await db.search_snapshots.find_one({"_id": key})
    except PyMongoError:
        raise HTTPException(503, "Catalog database unavailable")
    if doc is None:
        return {"query": query, "pin": pin, "total_groups": 0,
                "results": [], "platform_statuses": [], "cached": False,
                "source": "mongodb", "status": "NOT_COLLECTED",
                "observed_at": None, "stale": None}
    observed = doc["observed_at"]
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    age = max(0, (datetime.now(timezone.utc) - observed).total_seconds())
    return {**doc["response"], "query": query, "cached": True,
            "source": "mongodb", "status": "AVAILABLE",
            "observed_at": observed.isoformat(), "age_seconds": int(age),
            "stale": age > 900}
