"""Collect a bounded pilot through the existing local API. API may persist results."""
import argparse
import json
import time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError

QUERIES = ["milk","curd","bread","eggs","rice","atta","dal","oil","biscuits","tea","soap","shampoo"]

def run(args):
    rows = {}
    attempts = []
    for query in QUERIES[:args.max_queries]:
        payload = {"query":query,"pin":args.pin,"lat":args.lat,"lon":args.lon,
                   "platforms":[args.platform]}
        req = Request("http://127.0.0.1:8085/search",
                      data=json.dumps(payload).encode(),
                      headers={"Content-Type":"application/json"},method="POST")
        try:
            with urlopen(req,timeout=180) as response:
                data=json.load(response)
        except (OSError,ValueError) as exc:
            attempts.append({"query":query,"status":"REQUEST_FAILED",
                             "http_status":getattr(exc,"code",None)})
            break
        statuses=data.get("platform_statuses",[])
        status=next((s["status"] for s in statuses if s["platform"]==args.platform),"UNKNOWN")
        before=len(rows)
        for group in data.get("results",[]):
            for product in group.get("platforms",[]):
                key=product.get("listing_id")
                if key and product.get("platform")==args.platform and len(rows)<args.target:
                    rows[key]={**product,"brand":group.get("brand"),"query":query}
        attempts.append({"query":query,"status":status,"new_unique":len(rows)-before,
                         "unique_total":len(rows),"cached":data.get("cached",False)})
        print(json.dumps(attempts[-1]),flush=True)
        if status!="SUCCESS" or len(rows)>=args.target:
            break
        time.sleep(args.delay)
    result={"status":"TARGET_REACHED" if len(rows)>=args.target else "PARTIAL",
            "platform":args.platform,"pin":args.pin,"unique_listings":len(rows),
            "attempts":attempts,"products":list(rows.values())}
    path=Path(args.output)
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+".tmp")
    temp.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    temp.replace(path)
    print(json.dumps({k:v for k,v in result.items() if k!="products"},indent=2))
    return result

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--platform",choices=["zepto","blinkit","flipkart"],default="zepto")
    p.add_argument("--pin",default="122001")
    p.add_argument("--lat",type=float,default=28.46)
    p.add_argument("--lon",type=float,default=77.06)
    p.add_argument("--target",type=int,default=100)
    p.add_argument("--max-queries",type=int,default=6)
    p.add_argument("--delay",type=int,default=10)
    p.add_argument("--output",default="data/catalog-pilot.json")
    a=p.parse_args()
    if not (1<=a.target<=100 and 1<=a.max_queries<=12 and a.delay>=10 and len(a.pin)==6 and a.pin.isdigit()):
        p.error("Pilot bounds exceeded")
    run(a)
