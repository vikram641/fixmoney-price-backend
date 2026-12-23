from datetime import datetime, timezone
from contextvars import ContextVar
import hashlib
import json
from pymongo import AsyncMongoClient, DESCENDING, UpdateOne
from api.config import settings
from db.cache import invalidate_snapshot
from db.master_catalog import persist_masters

_client = None
collection_claim = ContextVar('collection_claim', default=None)


class CollectionLeaseLost(RuntimeError):
    pass


def database():
    global _client
    if not settings.mongodb_uri:
        return None
    if _client is None:
        _client = AsyncMongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=30000)
    return _client[settings.mongodb_database]


async def init_mongo():
    db = database()
    if db is None:
        return
    await db.command("ping")
    await db.search_snapshots.create_index([("pin", 1), ("query_key", 1), ("observed_at", DESCENDING)])
    await db.platform_listings.create_index([("platform", 1)])
    await db.latest_prices.create_index([("listing_id", 1), ("pin", 1)])
    await db.latest_prices.create_index([("pin", 1), ("lat", 1), ("lon", 1)])
    await db.latest_prices.create_index([("pin", 1), ("lat", 1), ("lon", 1), ("in_stock", 1), ("price", 1), ("_id", 1)])
    await db.platform_listings.create_index([("master_id", 1), ("platform", 1)])
    await db.platform_listings.create_index([("name", 1), ("platform", 1)])
    await db.collection_queue.create_index([("next_attempt", 1)])
    await db.search_popularity.create_index([("pin", 1), ("lat", 1), ("lon", 1), ("day", 1)])
    await db.search_popularity.create_index("expires_at", expireAfterSeconds=0)
    await db.search_popularity.create_index([("pin", 1), ("lat", 1), ("lon", 1), ("query_key", 1), ("day", 1)])
    await db.search_snapshots.create_index("observed_at")
    await db.watchlist.create_index([("price_key", 1)])
    await db.watchlist.create_index([("owner", 1)])
    await db.watch_events.create_index([("owner", 1), ("created_at", DESCENDING)])
    await db.price_history.create_index([("location_listing_id", 1), ("observed_at", DESCENDING)])


async def close_mongo():
    global _client
    if _client is not None:
        await _client.close()
        _client = None


def snapshot_key(query, pin, lat, lon, platforms):
    payload = [query.strip().casefold(), pin, lat, lon, sorted(set(platforms))]
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def price_changed(previous, current):
    return previous is None or any(previous.get(field) != current[field]
        for field in ('price', 'mrp', 'in_stock'))


def utc_timestamp(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def history_observation_id(value):
    stamp = utc_timestamp(value["observed_at"]).isoformat(timespec="milliseconds")
    return hashlib.sha256(json.dumps([value["location_listing_id"], stamp]).encode()).hexdigest()


def is_new_history_observation(previous, current):
    if previous is not None:
        if utc_timestamp(previous["observed_at"]) >= utc_timestamp(current["observed_at"]):
            return False
    return price_changed(previous, current)


def snapshot_coverage(statuses):
    return bool(statuses) and all(s.status in {"SUCCESS", "DISABLED"} for s in statuses)


def monotonic_update(value, timestamp_field):
    # Match by identity only; conditional update is atomic inside MongoDB.
    # Literal protects product strings beginning with a dollar sign.
    newer = {"$or": [
        {"$eq": [{"$ifNull": ["$" + timestamp_field, None]}, None]},
        {"$lt": ["$" + timestamp_field, {"$literal": value[timestamp_field]}]},
    ]}
    return [{"$set": {
        field: {"$cond": [newer, {"$literal": item}, "$" + field]}
        for field, item in value.items()
    }}]


async def save_snapshot(response, lat, lon, platforms, retained_times=None, collection_started_at=None):
    db = database()
    if db is None:
        return
    claim = collection_claim.get()
    args = (db, response, lat, lon, platforms, retained_times, collection_started_at)
    if claim is None:
        key, price_keys = await _persist_snapshot(*args)
    else:
        async with db.client.start_session() as session:
            async def persist(transaction):
                # Write the queue document in the same transaction so a
                # concurrent reclaim conflicts with this transaction.
                owner = dict(claim)
                scheduled = owner.pop("scheduled_refresh", False)
                direct = owner.pop("direct_search", False)
                collection = db.direct_search_leases if direct else (db.search_snapshots if scheduled else db.collection_queue)
                expiry = "lease_until" if direct else ("refresh_lease_until" if scheduled else "next_attempt")
                result = await collection.update_one(
                    {**owner, expiry: {"$gt": datetime.now(timezone.utc)}},
                    {"$inc": {"persist_revision": 1}}, session=transaction)
                if not result.matched_count:
                    raise CollectionLeaseLost("Collection lease lost before persistence")
                return await _persist_snapshot(*args, session=transaction)
            key, price_keys = await session.with_transaction(persist)
    if response.results:
        await invalidate_snapshot(key)
    if price_keys:
        try:
            from api.watchlist import evaluate_watches
            if not settings.production_mode or settings.internal_watchlist_enabled:
                await evaluate_watches(db, price_keys)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Watch evaluation failed")


async def _persist_snapshot(db, response, lat, lon, platforms, retained_times, collection_started_at, session=None):
    options = {"session": session} if session is not None else {}
    saved_at = datetime.now(timezone.utc)
    observed = collection_started_at or saved_at
    key = snapshot_key(response.query, response.pin, lat, lon, platforms)
    retained_times = retained_times or {}
    platform_times = {s.platform: retained_times.get(s.platform, observed) for s in response.platform_statuses if s.status == 'SUCCESS'}
    listings = {}
    prices = {}
    observations = {}
    for group in response.results:
        for product in group.platforms:
            if not product.listing_id or product.platform in retained_times:
                continue
            listing = product.model_dump()
            for field in ("price", "mrp", "in_stock", "eta", "unit_pricing"):
                listing.pop(field, None)
            listings[product.listing_id] = listing
            price_key = snapshot_key(product.listing_id, response.pin, lat, lon, [])
            observations[price_key] = {
                "location_listing_id": price_key, "listing_id": product.listing_id,
                "pin": response.pin, "lat": lat, "lon": lon,
                "observed_at": observed, "price": product.price,
                "mrp": product.mrp, "in_stock": product.in_stock,
                "platform": product.platform,
            }
            prices[price_key] = {
                "listing_id": product.listing_id, "pin": response.pin,
                "lat": lat, "lon": lon, "observed_at": observed,
                "last_checked_at": observed, "price": product.price,
                "mrp": product.mrp, "in_stock": product.in_stock, "eta": product.eta,
                "unit_pricing": product.unit_pricing.model_dump() if product.unit_pricing else None,
            }
    if listings:
        await persist_masters(db, listings, options)
        await db.platform_listings.bulk_write([
            UpdateOne({"_id": key}, {"$set": value}, upsert=True)
            for key, value in listings.items()
        ], ordered=False, **options)
        cursor = await db.price_history.aggregate([
            {"$match": {"location_listing_id": {"$in": list(observations)}}},
            {"$sort": {"location_listing_id": 1, "observed_at": -1, "_id": -1}},
            {"$group": {"_id": "$location_listing_id", "latest": {"$first": "$$ROOT"}}},
        ], **options)
        previous = {row["_id"]: row["latest"] async for row in cursor}
        changed = [value for key, value in observations.items()
                   if is_new_history_observation(previous.get(key), value)]
        if changed:
            await db.price_history.bulk_write([
                UpdateOne({"_id": history_observation_id(value)},
                          {"$setOnInsert": value}, upsert=True)
                for value in changed
            ], ordered=False, **options)
        await db.latest_prices.bulk_write([
            UpdateOne({"_id": key}, monotonic_update(value, "observed_at"), upsert=True)
            for key, value in prices.items()
        ], ordered=False, **options)
    if response.results:
        complete = snapshot_coverage(response.platform_statuses)
        await db.search_snapshots.update_one(
            {"_id": key},
            monotonic_update({"query_key": response.query.strip().casefold(), "pin": response.pin,
                      "lat": lat, "lon": lon, "platforms": sorted(set(platforms)),
                      "observed_at": min(platform_times.values(), default=observed), "updated_at": saved_at, "collection_started_at": observed,
                      "platform_observed_at": platform_times, "complete": complete,
                      "response": response.model_dump(mode="json")}, "collection_started_at"),
            upsert=True, **options)
    return key, list(prices)
