"""Unified POC runner. Never deletes MongoDB records."""
import argparse
import json
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from scripts.drive_auth_poc import TOKEN
from scripts.archive_scheduler_poc import cycle
from scripts.archive_recovery_engine import recover
from scripts.archive_cleanup_dry_run import report


def run(days, batch, limit, upload):
    run_id = uuid.uuid4().hex
    result = {"run_id":run_id,"status":"COMPLETE","upload_enabled":upload,
              "retention_days":days,"source_deletion_performed":False,"stages":{}}
    TOKEN.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(TOKEN.parent/"lifecycle-run-lock.sqlite3",timeout=120)) as lock, lock:
        lock.execute("BEGIN IMMEDIATE")
        with closing(sqlite3.connect(TOKEN.parent/"lifecycle-audit.sqlite3",timeout=120)) as audit:
            audit.execute("CREATE TABLE IF NOT EXISTS stages (run_id TEXT,stage TEXT,status TEXT,updated_at TEXT,details TEXT,PRIMARY KEY(run_id,stage))")
            audit.commit()
            def record(stage,status,details):
                with audit:
                    audit.execute("INSERT OR REPLACE INTO stages VALUES (?,?,?,?,?)",
                        (run_id,stage,status,datetime.now(timezone.utc).isoformat(),json.dumps(details,default=str)))
            for stage, action in [
                ("scheduler",lambda:cycle(days,batch,upload)),
                ("recovery",lambda:recover(days,limit,batch,upload)),
                ("cleanup_report",lambda:report(days,limit)),
            ]:
                record(stage,"PREPARED",{})
                try:
                    outcome=action()
                except Exception as exc:
                    outcome={"status":"ERROR","error_type":type(exc).__name__}
                result["stages"][stage]=outcome
                status=outcome.get("status","ERROR")
                record(stage,status,outcome)
                if status!="COMPLETE" or outcome.get("truncated",False):
                    result["status"]="BLOCKED"
                    result["blocked_stage"]=stage
                    break
    return result


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--retention-days",type=int,default=30)
    p.add_argument("--batch-size",type=int,default=1000)
    p.add_argument("--limit",type=int,default=10000)
    p.add_argument("--upload",action="store_true")
    p.add_argument("--loop",action="store_true")
    p.add_argument("--interval-seconds",type=int,default=86400)
    a=p.parse_args()
    if not 0<=a.retention_days<=3650 or not 1<=a.batch_size<=10000 or not a.batch_size<=a.limit<=100000 or a.interval_seconds<60:
        p.error("Invalid bounds")
    while True:
        try:
            result=run(a.retention_days,a.batch_size,a.limit,a.upload)
        except Exception as exc:
            result={"status":"BLOCKED","error_type":type(exc).__name__,"source_deletion_performed":False}
        print(json.dumps(result,indent=2,default=str),flush=True)
        if not a.loop or result["status"]!="COMPLETE":
            raise SystemExit(0 if result["status"]=="COMPLETE" else 1)
        time.sleep(a.interval_seconds)
