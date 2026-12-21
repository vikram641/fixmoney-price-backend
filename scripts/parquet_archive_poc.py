"""Synthetic archive POC. Install pyarrow separately; no database access.
Run python -m scripts.parquet_archive_poc
"""
import hashlib
import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from bson import BSON

SCHEMA = pa.schema([
    ("event_id", pa.binary(32)),
    ("listing_id", pa.binary(32)),
    ("region_id", pa.int32()),
    ("price_paise", pa.int64()),
    ("mrp_paise", pa.int64()),
    ("in_stock", pa.bool_()),
    ("observed_at", pa.timestamp("ms", tz="UTC")),
])

def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def verify(path, manifest):
    if path.stat().st_size != manifest["bytes"] or sha256(path) != manifest["sha256"]:
        raise ValueError("Archive integrity mismatch")
    table = pq.read_table(path)
    if not table.schema.equals(SCHEMA) or table.num_rows != manifest["rows"]:
        raise ValueError("Archive schema or count mismatch")
    return table

def run():
    start = datetime(2026, 12, 21, tzinfo=timezone.utc)
    rows = [
        {"event_id": hashlib.sha256(f"event-{i}".encode()).digest(),
         "listing_id": hashlib.sha256(f"listing-{i % 100}".encode()).digest(),
         "region_id": 1, "price_paise": 10000 + (i % 17) * 50,
         "mrp_paise": None if i % 11 == 0 else 12000,
         "in_stock": i % 7 != 0, "observed_at": start + timedelta(minutes=i)}
        for i in range(10000)
    ]
    table = pa.Table.from_pylist(rows, schema=SCHEMA)
    with tempfile.TemporaryDirectory(prefix="fixmoney-archive-poc-") as directory:
        root = Path(directory)
        path = root / "history.parquet"
        pending = root / "history.parquet.partial"
        pq.write_table(table, pending, compression="zstd", compression_level=3)
        pending.replace(path)
        manifest = {"schema_version": 1, "rows": len(rows),
                    "bytes": path.stat().st_size, "sha256": sha256(path)}
        (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        restored = verify(path, manifest)
        if not restored.equals(table):
            raise AssertionError("Round trip changed records")
        damaged = root / "damaged.parquet"
        damaged.write_bytes(path.read_bytes()[:-16])
        try:
            verify(damaged, manifest)
        except ValueError:
            rejected = True
        else:
            raise AssertionError("Truncated archive accepted")
        bson_bytes = sum(len(BSON.encode(row)) for row in rows)
        return {"status": "COMPLETE", "synthetic_rows": len(rows),
                "bson_bytes": bson_bytes, "parquet_bytes": manifest["bytes"],
                "reduction_percent": round(100 * (1 - manifest["bytes"] / bson_bytes), 2),
                "manifest": manifest, "round_trip_equal": True,
                "truncated_archive_rejected": rejected,
                "limitations": ["Synthetic compact records only; no production export.",
                                "Region and listing mappings require separate durable archives.",
                                "Local temporary files only; no Drive upload or remote recovery test.",
                                "No source deletion; temporary artifacts removed on exit."]}

if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
