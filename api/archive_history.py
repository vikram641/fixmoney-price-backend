"""Experimental history endpoint; enabled only in development."""
import asyncio
from datetime import date, datetime, time, timedelta, timezone
from fastapi import APIRouter, HTTPException, Query
from db.mongo import database

router = APIRouter()


@router.get("/history/unified")
async def unified_history(
    listing_id: str = Query(min_length=1, max_length=128),
    pin: str = Query(pattern=r"^[0-9]{6}$"),
    start: date = Query(),
    end: date = Query(),
    limit: int = Query(default=100, ge=1, le=1000),
):
    if end < start or (end - start).days > 90 or end == date.max:
        raise HTTPException(400, "Choose a date range of at most 91 days")
    db = database()
    if db is None:
        raise HTTPException(503, "MongoDB unavailable")
    try:
        from scripts.archive_index_poc import lookup
        archived = await asyncio.to_thread(lookup, listing_id, pin, start.isoformat(), end.isoformat(), full=True)
        query = {"listing_id": listing_id, "pin": pin,
                 "observed_at": {"$gte": datetime.combine(start, time.min, timezone.utc),
                                 "$lt": datetime.combine(end + timedelta(days=1), time.min, timezone.utc)}}
        cursor = db.price_history.find(query).sort([("observed_at", -1), ("_id", -1)]).limit(limit + 1).max_time_ms(10000)
        hot = [row async for row in cursor]
    except Exception:
        raise HTTPException(503, "History source unavailable; check local archive sync and MongoDB")
    def normalized(row):
        stamp = row["observed_at"]
        stamp = stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
        return {**row, "_id": str(row["_id"]), "observed_at": stamp}
    merged = {}
    overlap = 0
    for row in archived + hot:
        row = normalized(row)
        key = row["_id"]
        if key in merged:
            if merged[key] != row:
                raise HTTPException(409, "Conflicting history observation")
            overlap += 1
        merged[key] = row
    ordered = sorted(merged.values(), key=lambda row: (row["observed_at"], row["_id"]), reverse=True)
    fields = ("_id", "listing_id", "location_listing_id", "pin", "lat", "lon", "platform", "price", "mrp", "in_stock", "observed_at")
    return {"listing_id": listing_id, "pin": pin, "mongo_rows_fetched": len(hot),
            "archive_rows_matched": len(archived), "duplicates_removed": overlap,
            "returned_rows": min(limit, len(ordered)), "has_more": len(ordered) > limit,
            "archive_scope": "local_sample_index", "results": [{k: row.get(k) for k in fields} for row in ordered[:limit]]}
