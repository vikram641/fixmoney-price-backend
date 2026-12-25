"""Location-aware platform directory; logo discovery never blocks public reads."""
import asyncio
import logging
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
import httpx
from fastapi import APIRouter, HTTPException, Query
from pymongo.errors import PyMongoError
from api.cities import location_status
from db.mongo import database

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/platforms", tags=["platforms"])
DEFAULTS = {
    "blinkit": ("Blinkit", "https://blinkit.com/", 1),
    "zepto": ("Zepto", "https://www.zepto.com/", 2),
    "flipkart": ("Flipkart Minutes", "https://www.flipkart.com/", 3),
}

async def seed_platforms(db):
    for key, (name, website, order) in DEFAULTS.items():
        await db.platforms.update_one({"_id": key}, {"$setOnInsert": {
            "name": name, "website_url": website, "image_url": None,
            "enabled": True, "display_order": order, "categories": ["10_min_delivery"],
        }}, upsert=True)
        # Backfill existing records without overwriting administrator-managed arrays.
        await db.platforms.update_one({"_id": key, "categories": {"$exists": False}},
                                      {"$set": {"categories": ["10_min_delivery"]}})

class LogoParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.candidates = []
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "link" and "icon" in (a.get("rel") or "").lower().split():
            if a.get("href"):
                self.candidates.append(a["href"])

LOGO_FILES = {
    "blinkit": "Blinkit-yellow-rounded.svg",
    "zepto": "Zepto Logo.svg",
    "flipkart": "Flipkart Minutes logo.png",
}

async def discover_logo(key):
    # Resolve known brand assets via Commons image metadata; request raster
    # thumbnails for mobile image loaders that do not support SVG.
    async with httpx.AsyncClient(timeout=15, follow_redirects=False,
            headers={"User-Agent": "FixMoney/1.0 (platform logo metadata lookup)"}) as client:
        response = await client.get("https://commons.wikimedia.org/w/api.php", params={
            "action": "query", "titles": "File:" + LOGO_FILES[key],
            "prop": "imageinfo", "iiprop": "url", "iiurlwidth": 500,
            "format": "json", "formatversion": 2})
        response.raise_for_status()
        pages = response.json().get("query", {}).get("pages", [])
        for page in pages:
            for info in page.get("imageinfo", []):
                url = info.get("thumburl") or info.get("url")
                if not isinstance(url, str):
                    continue
                parsed = urlparse(url)
                if parsed.scheme != "https" or parsed.netloc != "upload.wikimedia.org":
                    continue
                async with client.stream("GET", url) as image:
                    if image.status_code == 200 and image.headers.get("content-type", "").startswith("image/"):
                        return url
    return None

async def refresh_platform_logos(db):
    while True:
        for key in DEFAULTS:
            try:
                now = datetime.now(timezone.utc)
                claimed = await db.platforms.find_one_and_update({
                    "_id": key, "enabled": True, "image_url": {"$in": [None, ""]},
                    "$or": [{"logo_attempted_at": {"$exists": False}},
                            {"logo_discovery_version": {"$ne": 2}},
                            {"logo_attempted_at": {"$lt": now - timedelta(hours=24)}}],
                }, {"$set": {"logo_attempted_at": now, "logo_discovery_version": 2}})
                if claimed:
                    url = await discover_logo(key)
                    if url:
                        await db.platforms.update_one({"_id": key, "image_url": {"$in": [None, ""]}},
                            {"$set": {"image_url": url, "logo_source": "wikimedia_commons", "logo_source_page": "https://commons.wikimedia.org/wiki/File:" + LOGO_FILES[key].replace(" ", "_"), "logo_updated_at": now}})
            except (httpx.HTTPError, PyMongoError, ValueError):
                logger.warning("Platform logo discovery failed for %s", key)
        await asyncio.sleep(3600)

@router.get("")
async def platforms(pin: str = Query(pattern=r"^[0-9]{6}$"),
                    lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180),
                    category: str | None = Query(None, min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")):
    db = database()
    if db is None:
        raise HTTPException(503, "Catalog unavailable")
    access = await location_status(db, pin, lat, lon)
    if not access["service_available"]:
        return {**access, "platforms": [], "total_platforms": 0}
    try:
        filters = {"_id": {"$in": access["available_platforms"]}, "enabled": True}
        if category is not None:
            filters["categories"] = category
        rows = await db.platforms.find(filters).sort([("display_order", 1), ("_id", 1)]).to_list(length=50)
    except PyMongoError:
        raise HTTPException(503, "Platform directory unavailable")
    items = [{"platform": r["_id"], "name": r["name"], "image_url": r.get("image_url"),
              "website_url": r.get("website_url"), "display_order": r.get("display_order", 0),
              "categories": r.get("categories", [])}
             for r in rows]
    return {**access, "platforms": items, "total_platforms": len(items)}
