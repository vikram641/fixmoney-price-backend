"""Read-only catalog audit; candidate groups are not verified SKU identities."""
import argparse
import json
import re
from collections import Counter, defaultdict

from bson import BSON
from pymongo import MongoClient
from api.config import settings
from api.matching import extract_brand, extract_attributes, normalize_text, normalize_quantity


def identity(row):
    name = row.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    brand = extract_brand(name)
    quantity = normalize_quantity(row.get("quantity"))
    if not brand or not quantity:
        return None
    if not re.fullmatch(r"(?:[1-9]\d*x)?[1-9]\d*(?:\.\d+)?(?:ml|g|pcs)", quantity):
        return None
    # Preserve all title tokens, including pack and formulation details.
    # Do not strip quantities: this intentionally misses some valid matches.
    title = " ".join(normalize_text(name).split())
    title_quantity = normalize_quantity(name)
    if title_quantity and title_quantity != quantity:
        return None
    if re.search(r"\b(?:combo|bundle|assorted|pack of|free|approx)\b", title):
        return None
    attrs = tuple(sorted((k, tuple(sorted(v))) for k, v in extract_attributes(name).items()))
    return brand, quantity, title, attrs


def audit(rows):
    buckets = defaultdict(list)
    unresolved = []
    platforms = Counter()
    for row in rows:
        platforms[row.get("platform", "unknown")] += 1
        key = identity(row)
        if key is None:
            unresolved.append(row)
        else:
            buckets[key].append(row)
    groups = []
    ambiguous = []
    for key, members in buckets.items():
        counts = Counter(m.get("platform") for m in members)
        if None in counts or max(counts.values()) > 1:
            ambiguous.extend(members)
        elif len(members) > 1:
            groups.append(members)
    duplicates = sum(len(g) - 1 for g in groups)
    # Gross common-field BSON estimate, not net disk or index savings.
    common = ("name", "image_url", "quantity", "brand", "category")
    gross = sum(sum(len(BSON.encode({k: m[k] for k in common if k in m})) - 5
                    for m in g[1:]) for g in groups)
    return {
        "total_platform_listings": len(rows),
        "platform_counts": dict(platforms),
        "provisional_master_candidates": len(rows) - duplicates,
        "strict_title_cross_platform_groups": len(groups),
        "potential_duplicate_metadata_records": duplicates,
        "missing_or_unsafe_identity_rows": len(unresolved),
        "ambiguous_same_platform_rows": len(ambiguous),
        "gross_duplicate_metadata_bson_bytes": gross,
        "samples": [[{k: m.get(k) for k in ("platform", "name", "quantity", "listing_id")} for m in g]
                    for g in groups[:15]],
        "database_writes": False,
        "scraping_performed": False,
        "note": "Conservative title candidates only; no barcode verification, no merge authorization. Unmatched rows may still be duplicates."
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=20000)
    args = parser.parse_args()
    if not 1 <= args.limit <= 100000:
        parser.error("limit must be 1..100000")
    with MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=10000) as client:
        db = client[settings.mongodb_database]
        fields = {k: 1 for k in ("platform", "name", "quantity", "listing_id", "image_url", "brand", "category")}
        rows = list(db.platform_listings.find({}, fields).sort("_id", 1).limit(args.limit + 1).max_time_ms(60000))
    result = audit(rows[:args.limit])
    result["truncated"] = len(rows) > args.limit
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
