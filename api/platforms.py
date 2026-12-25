"""Read-only platform directory."""
from fastapi import APIRouter, HTTPException, Query
from pymongo.errors import PyMongoError
from db.mongo import database

router = APIRouter(prefix="/v1/platforms", tags=["platforms"])

@router.get("")
async def platforms(category: str | None = Query(None, min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")):
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog unavailable")
    try:
        filters = {"enabled": True}
        if category is not None:
            filters["categories"] = category
        rows = await db.platforms.find(filters).sort([("display_order", 1), ("_id", 1)]).to_list(length=50)
    except PyMongoError:
        raise HTTPException(503, "Platform directory unavailable")
    items = [{"platform": r["_id"], "name": r["name"], "image_url": r.get("image_url"),
              "website_url": r.get("website_url"), "display_order": r.get("display_order", 0),
              "categories": r.get("categories", [])}
             for r in rows]
    return {"status": "AVAILABLE", "service_available": True, "available_platforms": [item["platform"] for item in items], "platforms": items, "total_platforms": len(items)}
