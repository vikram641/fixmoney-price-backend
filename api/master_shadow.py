"""Opt-in identity telemetry; no master writes or automatic merges."""
import logging
import os
from collections import Counter
from api.product_identity import identity
from api.master_lookup_shadow import observe_lookup
from api.matching import stable_listing_id

logger = logging.getLogger(__name__)


def summarize(products):
    counts = Counter()
    buckets = {}
    seen = set()
    for product in products:
        row = product.model_dump()
        counts["observed"] += 1
        listing = product.listing_id or stable_listing_id(product)
        if not listing:
            counts["missing_listing_id"] += 1
            continue
        key = (product.platform, listing)
        if key in seen:
            counts["repeated_listing"] += 1
            continue
        seen.add(key)
        ident, reason = identity(row)
        if not ident:
            counts["unresolved"] += 1
            counts["reason_" + reason] += 1
            continue
        counts["eligible"] += 1
        if not ident["brand"]:
            counts["unknown_brand"] += 1
        bucket = (ident["brand"], ident["quantity"], ident["title"], ident["attributes"])
        buckets.setdefault(bucket, Counter())[product.platform] += 1
    for platforms in buckets.values():
        if any(n > 1 for n in platforms.values()):
            counts["ambiguous_buckets"] += 1
        elif len(platforms) > 1:
            counts["cross_platform_review_groups"] += 1
            counts["potential_redundant_records"] += len(platforms) - 1
    return dict(counts)


def observe(products):
    observe_lookup(products)
    if os.getenv("ENABLE_MASTER_SHADOW", "0") != "1":
        return
    try:
        logger.info("MASTER_SHADOW %s", summarize(products))
    except Exception:
        logger.exception("MASTER_SHADOW failed; existing search unchanged")
