from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, HTTPException, Query
from api.cities import location_status
from api.catalog_engine import FRESHNESS_SECONDS
from db.mongo import database

router = APIRouter(prefix="/v1/savings", tags=["savings"])

def ranked_deals(rows, limit):
    deals = {}
    for row in rows:
        for group in row.get("response", {}).get("results", []):
            products = [p for p in group.get("platforms", []) if p.get("in_stock") is True
                        and p.get("listing_id") and p.get("price", 0) > 0]
            if len({p["platform"] for p in products}) < 2:
                continue
            low = min(products, key=lambda p: p["price"])
            high = max((p for p in products if p["platform"] != low["platform"]), key=lambda p: p["price"])
            saving = round(high["price"] - low["price"], 2)
            if saving <= 0:
                continue
            key = low["listing_id"]
            deal = {"cheapest": low, "comparison": high, "savings": saving,
                    "observed_at": row["observed_at"]}
            if key not in deals or deals[key]["savings"] < saving:
                deals[key] = deal
    return sorted(deals.values(), key=lambda d: d["savings"], reverse=True)[:limit]

@router.get("/best")
async def best(pin: str = Query(pattern=r"^[0-9]{6}$"), lat: float = Query(ge=-90, le=90),
               lon: float = Query(ge=-180, le=180), limit: int = Query(20, ge=1, le=50)):
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog unavailable")
    access = await location_status(db, pin, lat, lon)
    if not access["service_available"]:
        return {**access, "deals": []}
    now = datetime.now(timezone.utc)
    rows = await db.search_snapshots.find({"pin": pin, "lat": lat, "lon": lon,
        "complete": True, "observed_at": {"$gte": now - timedelta(seconds=FRESHNESS_SECONDS), "$lte": now},
        "platforms": {"$not": {"$elemMatch": {"$nin": access["available_platforms"]}}}
        }).sort("observed_at", -1).limit(100).to_list(length=100)
    return {"deals": ranked_deals(rows, limit), "source": "recent_complete_snapshots"}

@router.get("/recent-searches")
async def recent(pin: str = Query(pattern=r"^[0-9]{6}$"), lat: float = Query(ge=-90, le=90),
                 lon: float = Query(ge=-180, le=180)):
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog unavailable")
    access = await location_status(db, pin, lat, lon)
    if not access["service_available"]:
        return {**access, "queries": []}
    rows = await db.search_snapshots.find({"pin": pin, "lat": lat, "lon": lon},
        {"query_key": 1}).sort("observed_at", -1).limit(100).to_list(length=100)
    return {"queries": list(dict.fromkeys(r["query_key"] for r in rows))[:20]}
