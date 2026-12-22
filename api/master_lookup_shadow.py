"""Read-only lookup against explicitly selected local plan and approvals."""
import json
import os
import logging
from collections import Counter, defaultdict
from pathlib import Path
from functools import lru_cache
from api.product_identity import identity
from api.matching import stable_listing_id

logger = logging.getLogger(__name__)


def key(row):
    ident, _ = identity(row)
    if ident is None:
        return None
    return (ident["brand"], ident["quantity"], ident["title"], ident["attributes"])


class CatalogLookup:
    def __init__(self, plan, projection):
        originals = {m["_id"]: m for m in plan["master_products"]}
        self.listings = {}
        self.candidates = defaultdict(set)
        self.platforms = defaultdict(set)
        merged = {m["_id"]: m for m in projection["merged_platform_mappings"]}
        for mapping in plan["platform_mappings"]:
            listing = mapping["_id"]
            original = originals[mapping["master_id"]]
            master = merged[listing]["master_id"]
            fingerprint = key(original)
            self.listings[listing] = (mapping["platform"], fingerprint, master)
            self.platforms[master].add(mapping["platform"])
            if fingerprint is not None:
                self.candidates[fingerprint].add(master)

    def summarize(self, products):
        counts = Counter()
        seen = set()
        for product in products:
            counts["observed"] += 1
            listing = product.listing_id or stable_listing_id(product)
            if not listing:
                counts["missing_listing_id"] += 1
                continue
            if listing in seen:
                counts["repeated_listing"] += 1
                continue
            seen.add(listing)
            fingerprint = key(product.model_dump())
            existing = self.listings.get(listing)
            if existing:
                platform, previous, master = existing
                if platform != product.platform:
                    counts["platform_conflict"] += 1
                elif fingerprint is None or previous is None:
                    counts["existing_identity_unresolved"] += 1
                elif fingerprint != previous:
                    counts["existing_identity_changed"] += 1
                else:
                    counts["existing_master_reuse_simulated"] += 1
                continue
            counts["new_listing"] += 1
            if fingerprint is None:
                counts["new_identity_unresolved"] += 1
                continue
            candidates = self.candidates.get(fingerprint, set())
            if not candidates:
                counts["new_master_candidate"] += 1
            elif len(candidates) == 1 and all(product.platform not in self.platforms[m] for m in candidates):
                counts["cross_platform_review_candidate"] += 1
            else:
                counts["ambiguous_review_candidate"] += 1
        return dict(counts)


@lru_cache(maxsize=1)
def load_catalog(plan_path, approval_path, plan_stamp, approval_stamp):
    from scripts.master_catalog_merge import project
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    approvals = json.loads(Path(approval_path).read_text(encoding="utf-8"))
    return CatalogLookup(plan, project(plan, approvals))


def observe_lookup(products):
    if os.getenv("ENABLE_MASTER_LOOKUP_SHADOW") != "1":
        return
    try:
        plan = Path(os.getenv("MASTER_SHADOW_PLAN", "data/master-catalog-plan.json"))
        approvals = Path(os.getenv("MASTER_SHADOW_APPROVALS", "data/master-approvals-local.json"))
        catalog = load_catalog(str(plan.resolve()), str(approvals.resolve()), plan.stat().st_mtime_ns, approvals.stat().st_mtime_ns)
        logger.info("MASTER_LOOKUP_SHADOW %s", catalog.summarize(products))
    except Exception:
        logger.exception("MASTER_LOOKUP_SHADOW failed; existing search unchanged")
