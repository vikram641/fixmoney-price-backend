# FixMoney Smart Savings — Catalog & Storage Engine
Version 1.0 | 21 December 2026 | Proposed architecture, not implemented

## 1. Goal and constraints
Find the lowest verified available price for an exact product variant across supported merchants, not claim the absolute lowest on the internet. Build a category-first catalog and continuously maintain prices. Start with one merchant, one category and one pricing region; expand only after validation. Budget is limited; existing FastAPI, MongoDB, Redis, Playwright and persistent collection queue should be reused. Google Drive capacity reported by owner: 5 TB. Oracle VM provisioning and merchant access/redistribution permissions remain unresolved.

## 2. High-level architecture
```mermaid
flowchart TD
 A[FixMoney app] --> B[FastAPI search and comparison]
 B --> C[Redis cache]
 B --> D[Primary catalog database]
 B --> E[Persistent priority queue]
 E --> F[Discovery workers]
 E --> G[Price workers]
 F --> H[Permitted merchant sources]
 G --> H
 F --> I[Normalize and match]
 G --> I
 I --> D
 D --> J[Archive worker]
 J --> K[Google Drive Parquet and backups]
```
Deploy as a modular monolith with separate API and worker processes initially. No mandatory Google/Bing dependency. Prefer authorized feeds/APIs, permitted sitemaps/category pages, then browser automation where permitted.

## 3. Collection pipeline
Merchant -> category tree -> subcategory -> paginated listings -> product IDs and URLs -> validation -> normalization -> matching -> idempotent upsert -> price refresh schedule.
Persist category cursor and run ID; commit checkpoint only after durable writes. Deduplicate by merchant and external ID. Track discovered, processed, failed and coverage counts; never claim full catalog coverage without evidence. Separate discovery, metadata collection and price refresh. Use incremental scans for new/removed products; do not infer delisting from a failed scan. Stop on access denial or CAPTCHA; honor rate limits and permissions.

## 4. Priority scheduling
| Priority | Demand | Proposed refresh |
|---|---|---|
| P0 | Live user demand | Immediate within budget |
| P1 | Trending | 15–30 min |
| P2 | Frequent | 1–3 hours |
| P3 | Normal | 12 hours |
| P4 | Low demand | 24–72 hours |
| P5 | Inactive | Weekly/on demand |

Intervals are targets, not guarantees. Score demand, watchlists, volatility, age and stock; use aging to avoid starvation. Enforce merchant request budgets, bounded concurrency and resource/storage backpressure. Reserve capacity for user requests. Calculate feasibility from listing-region count, refresh interval and batch size.

## 5. Data model
- products: product_id, name, brand_id, category_id, GTIN, quantity, variant, image_url.
- merchant_listings: listing_id, product_id, merchant_id, external_id, product_url, matching_status; unique merchant/external_id.
- latest_prices: listing_id, region_id, price_paise, mrp_paise, in_stock, observed_at; unique listing/region.
- price_history: listing_id, region_id, price_paise, stock, changed_at; change-only, idempotent event key.
- categories, brands, merchants, regions, product_demand, merchant_health, product_match_review.
- scrape_jobs, scrape_checkpoints, archive_manifest.
Keep metadata once; region-specific price/stock separate. Merge pricing regions only with evidence. Match GTIN or verified brand, quantity, pack, flavor and model; uncertain matches stay separate. Never overwrite a newer observation with an older one. Failed collection must not replace valid prices with empty results. Store money as integer paise. Show freshness, coverage and stock; fees and coupons separately when known.

## 6. Storage strategy
Hot: Redis cache, locks, bounded memory (initial target 64–128 MB). Warm: MongoDB catalog, current prices, recent history and jobs. Cold: Google Drive compressed Parquet history and encrypted backups, not a transactional database. DuckDB/PyArrow for archive analysis. No per-product files or raw HTML retention by default. Store image URLs only. Avoid multiple free accounts as a sharding strategy; consider self-hosted MongoDB or PostgreSQL when capacity and operations are verified.

Planning assumptions: 700 bytes/product, 350/listing, 180/latest price, 80/history event, 35% live overhead. At 430,000 products, 3 listings/product, 1 region and 2 changes/day: live ~1.33 GB, 30-day history ~6.19 GB before history overhead/compression. These are estimates, not measured BSON sizes; jobs/logs excluded. Audit actual data and index sizes before migration. Free-tier limits and Drive quotas must be verified before rollout.

Archive path: price_history/merchant/YYYY/MM/day-batch.parquet; catalog/category/; database_backups/daily/; manifests/.
Archive flow: select immutable batch/watermark -> export Zstandard Parquet -> upload -> verify checksum, count and size -> durable manifest -> delete only exact verified source records. Retry idempotently; no deletion on failure. Encrypt sensitive backups, restrict OAuth scopes, test restore and keep independent backup copies. Proposed retention: recent 7–30 days locally, adjust to measured capacity. Alert at 70%, pause bulk ingestion at 85% (initial thresholds).

## 7. Reliability and security
Job lifecycle: PENDING -> CLAIMED -> RUNNING -> SUCCESS or RETRY_WAIT -> PENDING; exhausted -> DLQ. Atomic claim, lease/heartbeat, ownership fencing on writes, bounded retry with jitter, circuit breaker, checkpointing, graceful shutdown. At-least-once execution with idempotent writes. Use transaction/outbox or recoverable invalidation for DB/cache consistency. Keep last good data on partial failures. Validate merchant URLs and redirects; restrict outbound network and private IP access. Secrets outside Git, TLS, API rate limits, least privilege, dependency audit. Monitor queue age, freshness, coverage, match accuracy, success rate, CPU/RAM, DB size and last verified backup.

## 8. Search behavior
Redis -> indexed catalog -> exact variant and region comparison -> return fresh in-stock offers; stale offers labeled and refresh queued. Missing product -> deduplicated P0 discovery -> bounded wait (up to 30s target), explicit timeout/partial status. Lowest price found only among verified offers; no savings claim without comparable fresh offers. Targets: cache 50–150ms, DB 100–500ms, autocomplete <200ms; benchmark p95 before claiming.

## 9. Proposed modules
api/routes/{search,products,comparison,history}; core/{config,security,logging}; engines/{discovery,collection,matching,pricing,archival}; scrapers/{base,merchant_adapters,universal}; scheduler/{priority,jobs,recovery}; workers/{discovery,price,archive}; storage/{repositories,mongodb,redis,google_drive,parquet_store}; monitoring/; migrations/; tests/; scripts/. Preserve existing API contracts; migrate incrementally, not a wholesale rewrite.

## 10. Roadmap and acceptance gates
1. Read-only storage audit: counts, BSON/index sizes, snapshots, duplicates, history growth; no deletion.
2. Compact schema and archive POC: verify round-trip restore and interrupted upload; no destructive migration without backup.
3. Category discovery pilot: one merchant/category/region, checkpoint resume and coverage report.
4. Central catalog: labeled matching test set, zero known variant mismatches in acceptance set.
5. Priority refresh: bounded load, no stale overwrite, no duplicate active jobs, freshness metrics.
6. Reliability: worker kill/restart, DB full, Redis outage, network errors, partial collection, backup restore, load test.
7. Deploy: verify VM/disk/cost, TLS, monitoring, rollback and alerts.
8. Expand merchant/category/region coverage only after permission and capacity checks.

## 11. Technology and decisions
Python/FastAPI, HTTPX/Playwright, JSON-LD and merchant adapters, existing MongoDB queue, Redis, Parquet/Zstandard, DuckDB, Google Drive API, Docker, Nginx, Prometheus/Grafana, GitHub Actions, Kotlin Compose Multiplatform client. Proposed branch feature/catalog-storage-engine, based on feature/on-demand-collection. Universal search experiment remains separate. First implementation task is storage audit; this document does not authorize scraping or deleting production data. Record actual measurements and decisions here as work progresses.

## 12. Implementation progress — Phase 1
- Basic read-only audit implemented in `scripts/db_storage_audit.py`; owner reported FixMoney logical data plus indexes 3.76 MiB.
- Bounded deep audit added in `scripts/db_deep_audit.py` (commit b09b877). Run `python -m scripts.db_deep_audit` from repository root. Natural-order samples capped at 2,000 documents and 16 MiB retained BSON per target collection; duplicate candidates and history dates are sample diagnostics, not exhaustive coverage or growth rates.
- Deep audit runtime validation and report pending. Atlas quota confirmation pending; logical size is not quota usage. No schema migration or bulk ingestion authorized by this milestone.

### Phase 1 measured results — 2026-12-21
Owner runtime report for corrected audit commit 3ad59ee: COMPLETE, no errors; all four target collection counts matched sample counts (not a transactional snapshot).

| Collection | Documents | BSON bytes | Index bytes |
|---|---:|---:|---:|
| search_snapshots | 26 | 613453 | 110592 |
| platform_listings | 1259 | 610554 | 307200 |
| latest_prices | 1259 | 381765 | 536576 |
| price_history | 1760 | 569428 | 405504 |

Snapshot response field: 603506 bytes (98.38%); 763 nested offers examined, 2 repeated exact payloads. Listing metadata (platform/name/quantity) yielded 6 excess candidate records among 1259; not proven duplicate SKUs. History date counts: Dec 16: 1036, Dec 17: 444, Dec 20: 280; not a forecast or measured daily change rate. History identifiers listing_id and location_listing_id occupy 300960 bytes. Latest-price index bytes exceed BSON bytes; no index removal approved.

Read-only audit execution validated. Remaining capacity gate: Atlas dashboard quota confirmation. Index usage and longitudinal growth remain unmeasured. Phase 2 may proceed as an isolated non-destructive POC: benchmark compact schema against existing BSON sizes, verify Parquet/Zstandard round trip and interrupted upload handling before any migration. No bulk collection or source deletion. Original roadmap and thresholds unchanged.

### Phase 2.1–2.2 — Initial compact price schema POC
Added scripts/compact_schema_poc.py (a361f45). Synthetic BSON comparison only: reversible 32-byte SHA256 binary IDs, integer paise, short field names, integer region reference. Keep public hex IDs unchanged. Preserve price, MRP, stock and timestamps; latest price also retains ETA and last checked time. Region mapping must preserve exact configured coordinates; history merchant and location key require verified mapping. No production integration. Snapshot reference design deferred until historical response semantics and retained platform freshness can be preserved. Product/listing schema, index costs, full round-trip tests and real-data benchmark pending. Run python -m scripts.compact_schema_poc; runtime results pending. No migration or deletion.

### Phase 2 synthetic benchmark runtime results
Owner ran compact_schema_poc successfully: latest price 307 -> 152 BSON bytes (50.49% reduction); history 372 -> 123 bytes (66.94% reduction); region document 56 bytes. These are synthetic measurements excluding indexes and lookup tables, not production savings. Latest price candidate meets the initial 180-byte estimate; history exceeds the 80-byte estimate. Full round-trip, real-data benchmark, listing/product and snapshot design remain pending. Next isolated task: lossless Parquet/Zstandard archive POC and restore validation; no source deletion.

### Phase 2.3 — Local archive POC
Added scripts/parquet_archive_poc.py (6732c6d). Generates 10,000 synthetic compact history events, writes typed Parquet with Zstandard level 3, verifies SHA256, byte count, row count and schema, checks exact table round trip and rejects a truncated archive. Run `python -m pip install pyarrow` then `python -m scripts.parquet_archive_poc`. Runtime validation pending. Temporary local artifacts only; no database access or deletion. Production mapping archives, durable manifests, Drive upload and interrupted remote upload tests remain pending. Compression benchmark uses descriptive synthetic BSON field names, not the compact BSON benchmark from Phase 2.2.

### Phase 2.3 runtime validation
Owner ran local archive POC with PyArrow 27.0.0: COMPLETE, 10000 synthetic rows, descriptive BSON 1796360 bytes, Parquet/Zstandard 389533 bytes, reduction 78.32%. Exact table round trip and truncated archive rejection passed. Local temporary archive only; remote upload, durable mappings and production restore not tested. Next: isolated Google Drive integration using least-privilege OAuth, dedicated test folder, verified remote content and idempotent retry; no source deletion. Capacity and production migration gates remain open.


### Phase 2.4 — Google Drive integration runtime validation
Owner reported two successful drive_auth_poc runs (d4fcb7d) with drive.file scope and token outside repository. Quota limit 5497558138880 bytes, used 78861150546, remaining 5418696988334 at test time. Saved token reused; testing-mode token lifetime and unattended deployment remain unresolved.
Owner reported two COMPLETE drive_archive_poc runs (2bcf30a): 10000 synthetic rows, 389533 bytes, SHA256 4c318ffeb52ff39609fd7cb38fc14628ea71b47e7e00c87683154d886cbff6a0. Both exact remote restore and remote manifest verification passed. First run created archive and manifest; second reused both. Test artifacts retained under FixMoney-Storage/test_archives. No MongoDB access or source deletion. Sequential reuse only, not concurrent uniqueness or interrupted upload recovery. Next acceptance gate: failure injection and recovery, including interrupted upload, corrupt remote content and manifest failure; no production deletion. Full schema/mapping validation, real-data benchmark, durable production manifest and Atlas quota gates remain open.
