"""Local catalog discovery via existing API; no deletion or rate-limit bypass."""
import argparse
import json
import time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from pymongo import MongoClient
from api.config import settings

SEEDS = {
    "dairy": ["milk","curd","paneer","butter","cheese","yogurt","cream","ghee"],
    "grocery": ["rice","atta","dal","oil","sugar","salt","poha","oats","besan","pasta","noodles","spices"],
    "produce": ["apple","banana","orange","potato","onion","tomato","carrot","cucumber","spinach","lemon"],
    "snacks": ["bread","eggs","biscuits","chips","chocolate","namkeen","popcorn","tea","coffee","juice"],
    "personal": ["soap","shampoo","toothpaste","face wash","body wash","deodorant","hand wash"],
    "household": ["detergent","dishwash","floor cleaner","tissue","garbage bags","toilet cleaner"],
}

def save(path, state):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state,indent=2),encoding="utf-8")
    tmp.replace(path)

def run(a):
    if settings.production_mode or not settings.mongodb_uri:
        raise RuntimeError("Use configured non-production API and database")
    path=Path("data")/f"catalog-v2-{a.platform}-122001.json"
    with MongoClient(settings.mongodb_uri,serverSelectionTimeoutMS=10000) as client:
        db=client[settings.mongodb_database]
        def count():
            return db.platform_listings.count_documents({"platform":a.platform})
        def storage():
            s=db.command("dbStats")
            return int(s.get("storageSize",0))+int(s.get("indexSize",0))
        state=json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"completed":[],"baseline":count()}
        print(json.dumps({"baseline":state["baseline"],"current":count(),"allocated_bytes":storage(),"target":a.target}),flush=True)
        requests=0
        for category,queries in SEEDS.items():
            for query in queries:
                if query in state["completed"]:
                    continue
                if count()>=a.target or requests>=a.max_queries:
                    return
                if storage()>=a.storage_limit_mib*1024*1024:
                    print("STOP: configured storage threshold reached",flush=True)
                    return
                payload={"query":query,"pin":"122001","lat":28.46,"lon":77.06,"platforms":[a.platform]}
                req=Request("http://127.0.0.1:8085/search",data=json.dumps(payload).encode(),
                            headers={"Content-Type":"application/json"},method="POST")
                before=count()
                print(json.dumps({"category":category,"query":query,"status":"STARTING"}),flush=True)
                requests+=1
                try:
                    with urlopen(req,timeout=180) as response:
                        data=json.load(response)
                except HTTPError as exc:
                    print(json.dumps({"status":"STOP","http_status":exc.code,"retry_after":exc.headers.get("Retry-After")}),flush=True)
                    return
                except (OSError,ValueError) as exc:
                    print(json.dumps({"status":"STOP","error":type(exc).__name__}),flush=True)
                    return
                status=next((s["status"] for s in data.get("platform_statuses",[]) if s["platform"]==a.platform),"UNKNOWN")
                after=count()
                print(json.dumps({"query":query,"status":status,"before":before,"after":after,"net_change":after-before}),flush=True)
                if status!="SUCCESS":
                    return
                state["completed"].append(query)
                state["last_count"]=after
                save(path,state)
                if after>=a.target:
                    print("TARGET_REACHED",flush=True)
                    return
                time.sleep(25)
        print("SEED_LIST_EXHAUSTED",flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--platform",choices=["zepto","blinkit","flipkart"],default="zepto")
    p.add_argument("--target",type=int,default=1000)
    p.add_argument("--max-queries",type=int,default=10)
    p.add_argument("--storage-limit-mib",type=int,required=True)
    a=p.parse_args()
    if not (1<=a.target<=5000 and 1<=a.max_queries<=20 and a.storage_limit_mib>0):
        p.error("Invalid bounds")
    run(a)
