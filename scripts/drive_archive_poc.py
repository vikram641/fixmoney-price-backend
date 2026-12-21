"""Single-process synthetic Drive archive test. Retains test artifacts remotely."""
import hashlib
import io
import json
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
import pyarrow as pa
import pyarrow.parquet as pq
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload
from scripts.drive_auth_poc import TOKEN, SCOPES
from scripts.parquet_archive_poc import SCHEMA, sha256, verify

def find(service, parent, name):
    q = f"'{parent}' in parents and trashed = false and name = '{name}'"
    result = service.files().list(q=q, fields="nextPageToken,files(id,name,mimeType,size)", pageSize=100).execute()
    files = result.get("files", [])
    if result.get("nextPageToken") or len(files) > 1:
        raise ValueError("Ambiguous archive name")
    return files[0] if files else None

def folder(service, parent, name):
    existing = find(service, parent, name)
    mime = "application/vnd.google-apps.folder"
    if existing:
        if existing["mimeType"] != mime:
            raise ValueError("Expected folder")
        return existing["id"]
    return service.files().create(body={"name": name, "parents": [parent],
                                       "mimeType": mime}, fields="id").execute()["id"]

def upload(service, parent, path, mime):
    existing = find(service, parent, path.name)
    if existing:
        return existing["id"], True
    media = MediaFileUpload(str(path), mimetype=mime, resumable=True,
                            chunksize=256*1024)
    try:
        request = service.files().create(body={"name": path.name, "parents": [parent]},
                                         media_body=media, fields="id")
        result = None
        while result is None:
            _, result = request.next_chunk(num_retries=3)
        return result["id"], False
    finally:
        media.stream().close()

def download(service, file_id, path):
    with path.open("wb") as stream:
        transfer = MediaIoBaseDownload(stream, service.files().get_media(fileId=file_id))
        done = False
        while not done:
            _, done = transfer.next_chunk(num_retries=3)

def run():
    creds = Credentials.from_authorized_user_file(str(TOKEN))
    if set(creds.scopes or []) != set(SCOPES):
        raise ValueError("Unexpected token scopes")
    start = datetime(2026, 12, 21, tzinfo=timezone.utc)
    rows = [{"event_id": hashlib.sha256(f"event-{i}".encode()).digest(),
             "listing_id": hashlib.sha256(f"listing-{i%100}".encode()).digest(),
             "region_id": 1, "price_paise": 10000+(i%17)*50,
             "mrp_paise": None if i%11==0 else 12000,
             "in_stock": i%7!=0, "observed_at": start+timedelta(minutes=i)}
            for i in range(10000)]
    table = pa.Table.from_pylist(rows, schema=SCHEMA)
    with tempfile.TemporaryDirectory() as tmp, build("drive", "v3", credentials=creds, cache_discovery=False) as service:
        root = Path(tmp)
        local = root / "history.parquet"
        pq.write_table(table, local, compression="zstd", compression_level=3)
        digest = sha256(local)
        local = local.rename(root / f"synthetic-{digest}.parquet")
        manifest = {"schema_version": 1, "rows": len(rows), "bytes": local.stat().st_size,
                    "sha256": digest, "synthetic": True}
        parent = folder(service, folder(service, "root", "FixMoney-Storage"), "test_archives")
        file_id, reused = upload(service, parent, local, "application/octet-stream")
        restored = root / "restored.parquet"
        download(service, file_id, restored)
        if not verify(restored, manifest).equals(table):
            raise ValueError("Restored data differs")
        manifest_path = root / f"synthetic-{digest}.json"
        manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
        manifest_id, manifest_reused = upload(service, parent, manifest_path, "application/json")
        remote_manifest = root / "remote.json"
        download(service, manifest_id, remote_manifest)
        if remote_manifest.read_bytes() != manifest_path.read_bytes():
            raise ValueError("Remote manifest mismatch")
        return {"status": "COMPLETE", "rows": len(rows), "bytes": manifest["bytes"],
                "sha256": digest, "archive_reused": reused, "manifest_reused": manifest_reused,
                "remote_restore_equal": True, "remote_manifest_verified": True,
                "folder": "FixMoney-Storage/test_archives",
                "limitations": ["Single-process sequential reuse only; concurrent creation can race.",
                                "No simulated interruption or durable resumable session recovery.",
                                "Synthetic artifacts retained remotely; no MongoDB access or deletion."]}

if __name__ == "__main__":
    try:
        result = run()
    except Exception as exc:
        result = {"status": "ERROR", "error_type": type(exc).__name__,
                  "http_status": getattr(getattr(exc, "resp", None), "status", None)}
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["status"] == "COMPLETE" else 1)
