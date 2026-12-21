"""Local interactive Drive authentication POC; no remote file mutations."""
import json
from pathlib import Path
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
ROOT = Path.home() / ".fixmoney-secrets"
CLIENT = ROOT / "drive_credentials.json"
TOKEN = ROOT / "drive_token.json"

def run():
    if not CLIENT.is_file():
        return {"status": "ERROR", "reason": "drive_credentials.json missing"}
    creds = None
    if TOKEN.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN))
        if set(creds.scopes or []) != set(SCOPES):
            return {"status": "ERROR", "reason": "Existing token scope mismatch"}
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT), SCOPES)
            creds = flow.run_local_server(host="127.0.0.1", port=0,
                                          access_type="offline", prompt="consent")
        granted = creds.granted_scopes
        if granted is not None and set(granted) != set(SCOPES):
            return {"status": "ERROR", "reason": "Unexpected granted scopes"}
        pending = TOKEN.with_suffix(".tmp")
        pending.write_text(creds.to_json(), encoding="utf-8")
        pending.replace(TOKEN)
    with build("drive", "v3", credentials=creds, cache_discovery=False) as service:
        quota = service.about().get(fields="storageQuota").execute().get("storageQuota", {})
    limit = int(quota["limit"]) if "limit" in quota else None
    usage = int(quota["usage"]) if "usage" in quota else None
    return {"status": "COMPLETE", "scope": SCOPES[0],
            "storage_limit_bytes": limit, "storage_used_bytes": usage,
            "storage_remaining_bytes": max(0, limit-usage) if limit is not None and usage is not None else None,
            "token_saved_outside_repository": TOKEN.is_file(),
            "notes": ["No remote files created or deleted.",
                      "Quota may be absent or shared across Google services.",
                      "Testing-mode refresh token lifetime remains a deployment constraint."]}

if __name__ == "__main__":
    try:
        result = run()
    except Exception as exc:
        result = {"status": "ERROR", "error_type": type(exc).__name__,
                  "http_status": getattr(getattr(exc, "resp", None), "status", None)}
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["status"] == "COMPLETE" else 1)
