"""Manual platform directory collection. Run with --apply to persist."""
import argparse
import asyncio
from datetime import datetime, timezone
import httpx
from db.mongo import init_mongo, close_mongo, database

# Curated platform identities; logo metadata is fetched, not guessed.
PLATFORMS = [
 ("blinkit","Blinkit","https://blinkit.com/",["10_min_delivery"],"Blinkit-yellow-rounded.svg"),
 ("zepto","Zepto","https://www.zepto.com/",["10_min_delivery"],"Zepto Logo.svg"),
 ("flipkart","Flipkart Minutes","https://www.flipkart.com/",["10_min_delivery"],"Flipkart Minutes logo.png"),
 ("instamart","Swiggy Instamart","https://www.swiggy.com/instamart",["10_min_delivery"],"Swiggy Instamart logo.png"),
 ("amazon","Amazon","https://www.amazon.in/",["fashion","electronics","beauty","home_appliances"],"Amazon logo.svg"),
 ("flipkart_marketplace","Flipkart","https://www.flipkart.com/",["fashion","electronics","beauty","home_appliances"],"Flipkart logo.svg"),
 ("myntra","Myntra","https://www.myntra.com/",["fashion","beauty"],"Myntra logo.png"),
 ("ajio","AJIO","https://www.ajio.com/",["fashion"],"Ajio logo.svg"),
 ("nykaa","Nykaa","https://www.nykaa.com/",["beauty"],"Nykaa logo.svg"),
 ("croma","Croma","https://www.croma.com/",["electronics","home_appliances"],"Croma logo.svg"),
 ("reliance_digital","Reliance Digital","https://www.reliancedigital.in/",["electronics","home_appliances"],"Reliance Digital logo.svg"),
]

async def discover_logo(client, filename):
    response = await client.get("https://commons.wikimedia.org/w/api.php", params={
        "action":"query","titles":"File:"+filename,"prop":"imageinfo",
        "iiprop":"url","iiurlwidth":400,"format":"json","formatversion":2})
    response.raise_for_status()
    for page in response.json().get("query",{}).get("pages",[]):
        for info in page.get("imageinfo",[]):
            url = info.get("thumburl") or info.get("url")
            if not url or not url.startswith("https://upload.wikimedia.org/"):
                continue
            async with client.stream("GET",url) as image:
                if image.status_code == 200 and image.headers.get("content-type","").startswith("image/"):
                    return url
    return None

async def run(args):
    try:
        if args.apply:
            await init_mongo()
            if database() is None:
                raise RuntimeError("MongoDB unavailable")
        missing = 0
        async with httpx.AsyncClient(timeout=20, follow_redirects=False,
                headers={"User-Agent":"FixMoney/1.0 (platform directory metadata)"}) as client:
            for order,(key,name,website,categories,filename) in enumerate(PLATFORMS,1):
                if args.category and args.category not in categories:
                    continue
                url = None
                try:
                    url = await discover_logo(client,filename)
                except (httpx.HTTPError,ValueError) as exc:
                    print(f"{key}: logo lookup failed: {exc}")
                if not url:
                    missing += 1
                if args.apply:
                    db = database()
                    await db.platforms.update_one({"_id":key},{
                        "$setOnInsert":{"name":name,"website_url":website,"enabled":True,
                                        "display_order":order,"image_url":None},
                        "$addToSet":{"categories":{"$each":categories}}},upsert=True)
                    if url:
                        await db.platforms.update_one({"_id":key,"image_url":{"$in":[None,""]}},
                            {"$set":{"image_url":url,"logo_source":"wikimedia_commons",
                                     "logo_source_page":"https://commons.wikimedia.org/wiki/File:"+filename.replace(" ","_"),
                                     "logo_updated_at":datetime.now(timezone.utc)}})
                print(f"{key}: {categories} | {url or 'LOGO NOT FOUND'} | {'upserted' if args.apply else 'preview'}")
                await asyncio.sleep(1)
        print(f"Finished; unresolved logo lookups: {missing}")
    finally:
        if args.apply:
            await close_mongo()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--category")
    asyncio.run(run(parser.parse_args()))
