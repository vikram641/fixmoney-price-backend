from datetime import datetime, timezone
from uuid import uuid4
from db.cache import client
from api.demand import RELEASE_LOCK
from redis.exceptions import RedisError
from db.mongo import snapshot_key
from api.cities import location_platforms
from api.platform_health import rate_limit_active

SEEDS = {
    "dairy": ("Amul Milk", "Mother Dairy Milk", "Curd", "Paneer", "Butter", "Cheese", "Ghee", "Buttermilk", "Lassi", "Cream"),
    "staples": ("Atta", "Basmati Rice", "Poha", "Suji", "Besan", "Maida", "Oats", "Dalia", "Sugar", "Salt"),
    "pulses": ("Toor Dal", "Moong Dal", "Masoor Dal", "Chana Dal", "Urad Dal", "Rajma", "Kabuli Chana", "Kala Chana", "Green Peas", "Soy Chunks"),
    "produce": ("Potato", "Onion", "Tomato", "Carrot", "Cucumber", "Capsicum", "Cauliflower", "Cabbage", "Spinach", "Ginger"),
    "fruit": ("Banana", "Apple", "Orange", "Papaya", "Grapes", "Pomegranate", "Guava", "Pineapple", "Watermelon", "Lemon"),
    "oil_spices": ("Mustard Oil", "Sunflower Oil", "Groundnut Oil", "Soybean Oil", "Turmeric Powder", "Chilli Powder", "Cumin", "Coriander Powder", "Garam Masala", "Black Pepper"),
    "snacks": ("Parle G", "Marie Biscuit", "Maggi Noodles", "Pasta", "Potato Chips", "Namkeen", "Bread", "Rusk", "Peanut Butter", "Corn Flakes"),
    "beverages": ("Tea", "Coffee", "Green Tea", "Fruit Juice", "Coconut Water", "Mineral Water", "Lemon Drink", "Chocolate Drink", "Glucose Powder", "Soda Water"),
    "personal_care": ("Dove Shampoo", "Soap", "Toothpaste", "Toothbrush", "Face Wash", "Body Wash", "Hair Oil", "Hand Wash", "Shaving Cream", "Conditioner"),
    "household": ("Detergent Powder", "Dishwash Liquid", "Floor Cleaner", "Toilet Cleaner", "Laundry Liquid", "Garbage Bags", "Tissue Paper", "Kitchen Towel", "Scrub Pad", "Glass Cleaner"),
}

async def discover_once(db):
    config = await db.system_configs.find_one({"_id": "catalog_discovery"})
    if not config or config.get("enabled") is not True:
        return 0
    # Keep discovery below interactive collection priority.
    if await db.collection_queue.count_documents({"status": {"$in": ["PENDING", "RUNNING"]}}) >= 5:
        return 0
    cities = await db.city_configs.find({"enabled": True}).to_list(length=7)
    now = datetime.now(timezone.utc)
    for city in cities:
        for location in city.get("locations", []):
            if not location.get("enabled"):
                continue
            pin, lat, lon = (location[k] for k in ("pin", "lat", "lon"))
            platforms = [p for p in location_platforms(city, location) if p in ("blinkit", "zepto", "flipkart")]
            if not platforms or any([await rate_limit_active(p) for p in platforms]):
                continue
            for category, queries in SEEDS.items():
                for query in queries:
                    key = snapshot_key(query, pin, lat, lon, platforms)
                    if await db.search_snapshots.find_one({"_id": key, "complete": {"$ne": False}}, {"_id": 1}):
                        continue
                    conn = client()
                    if conn is None:
                        return 0
                    owner = uuid4().hex
                    lock_key = "fixmoney:demand:admission-lock:v1"
                    try:
                        if not await conn.set(lock_key, owner, nx=True, ex=120):
                            return 0
                    except (RedisError, OSError, ValueError):
                        return 0
                    try:
                        if await db.collection_queue.count_documents({"status": {"$in": ["PENDING", "RUNNING"]}}) >= 5:
                            return 0
                        result = await db.collection_queue.update_one(
                        {"_id": key}, {"$setOnInsert": {
                            "query_key": query.casefold(), "pin": pin, "lat": lat, "lon": lon,
                            "platforms": platforms, "status": "PENDING", "attempts": 0,
                            "priority": 10, "category": category, "source": "discovery",
                            "created_at": now, "next_attempt": now}}, upsert=True)
                        if result.upserted_id is not None:
                            return 1
                    finally:
                        try:
                            await conn.eval(RELEASE_LOCK, 1, lock_key, owner)
                        except (RedisError, OSError, ValueError):
                            pass
    return 0
