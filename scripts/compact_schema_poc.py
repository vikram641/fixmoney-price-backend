"""Synthetic BSON benchmark; no database connection or writes.
Run: python -m scripts.compact_schema_poc
Candidate schema only, not a migration or production serializer.
"""
import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from bson import BSON, Binary

def digest_id(value):
    raw = bytes.fromhex(value)
    if len(raw) != 32:
        raise ValueError("Expected SHA256 identifier")
    return Binary(raw)

def paise(value):
    if value is None:
        return None
    amount = Decimal(str(value)) * 100
    if not amount.is_finite() or amount != amount.to_integral_value() or amount < 0:
        raise ValueError("Invalid INR amount")
    return int(amount)

def compact_price(row, region_id):
    return {"_id": digest_id(row["_id"]), "l": digest_id(row["listing_id"]),
            "r": region_id, "p": paise(row["price"]), "m": paise(row["mrp"]),
            "s": row["in_stock"], "t": row["observed_at"],
            "c": row["last_checked_at"], "e": row["eta"]}

def compact_history(row, region_id):
    return {"_id": digest_id(row["_id"]), "l": digest_id(row["listing_id"]),
            "r": region_id, "p": paise(row["price"]), "m": paise(row["mrp"]),
            "s": row["in_stock"], "t": row["observed_at"]}

def benchmark():
    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    def h(s):
        return hashlib.sha256(s.encode()).hexdigest()
    listing = h("synthetic-listing")
    location = h("synthetic-location-listing")
    base = {"listing_id": listing, "pin": "122001", "lat": 28.46, "lon": 77.06,
            "price": 99.50, "mrp": 110.0, "in_stock": True, "observed_at": now}
    latest = {"_id": location, **base, "last_checked_at": now, "eta": "10 minutes"}
    history = {"_id": h("synthetic-event"), **base,
               "location_listing_id": location, "platform": "zepto"}
    region = {"_id": 1, "pin": base["pin"], "lat": base["lat"], "lon": base["lon"]}
    # Region and listing lookup tables are required for decoding.
    pairs = {"latest_prices": (latest, compact_price(latest, 1)),
             "price_history": (history, compact_history(history, 1))}
    results = {}
    for name, (old, new) in pairs.items():
        a, b = len(BSON.encode(old)), len(BSON.encode(new))
        decoded = BSON(BSON.encode(new)).decode()
        assert bytes(decoded["l"]).hex() == old["listing_id"]
        assert bytes(decoded["_id"]).hex() == old["_id"]
        assert decoded["p"] == paise(old["price"])
        assert decoded["m"] == paise(old["mrp"])
        assert decoded["s"] == old["in_stock"]
        results[name] = {"synthetic_legacy_bytes": a, "candidate_bytes": b,
                         "reduction_percent": round(100*(a-b)/a, 2)}
    return {"status": "COMPLETE", "results": results,
            "region_document_bytes": len(BSON.encode(region)),
            "limitations": ["Synthetic records only; excludes indexes and lookup tables.",
                            "History location key and merchant must be reconstructed via mappings.",
                            "No snapshot migration: preserve historical response semantics.",
                            "No production reads or writes; full round-trip and query tests pending."]}

if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))
