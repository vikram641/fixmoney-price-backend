"""Manual platform directory collection. Run with --apply to persist."""
import argparse
import asyncio
from datetime import datetime, timezone
import httpx
import json
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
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

class BrandParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.candidates = []
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "img" and "logo" in (" ".join(a.get(k) or "" for k in ("alt","class","id","src"))).lower():
            if a.get("src"):
                self.candidates.append(a["src"])
        if tag == "meta" and a.get("itemprop") == "logo" and a.get("content"):
            self.candidates.append(a["content"])
        if tag == "link" and a.get("itemprop") == "logo" and a.get("href"):
            self.candidates.append(a["href"])

async def official_logo(client, website, key):
    response = await client.get(website)
    response.raise_for_status()
    parser = BrandParser()
    parser.feed(response.text[:2000000])
    for candidate in dict.fromkeys(parser.candidates):
        url = urljoin(str(response.url), candidate)
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None,443):
            continue
        # Only accept same-site assets or explicitly known public brand CDNs.
        host = parsed.hostname or ""
        base = urlparse(website).hostname.removeprefix("www.")
        if not (host == base or host.endswith("." + base) or host.endswith(".flixcart.com") or host.endswith(".zeptocdn.com") or host.endswith(".grocerycloud.in") or host.endswith(".swiggy.com") or host.endswith(".media-amazon.com") or host.endswith(".myntra.com")):
            continue
        if key == "flipkart" and "minutes" not in url.lower():
            continue
        try:
            async with client.stream("GET",url) as image:
                if image.status_code == 200 and image.headers.get("content-type","").startswith("image/"):
                    return url
        except httpx.HTTPError:
            continue
    return None

async def run(args):
    try:
        if args.apply:
            await init_mongo()
            if database() is None:
                raise RuntimeError("MongoDB unavailable")
        overrides = json.load(open(args.logo_file, encoding='utf-8')) if args.logo_file else {}
        if not isinstance(overrides, dict) or any(k not in {p[0] for p in PLATFORMS} or not isinstance(v, str) or not v.startswith('https://') for k,v in overrides.items()):
            raise ValueError('Logo file must map known platform IDs to HTTPS URLs')
        missing = 0
        async with httpx.AsyncClient(timeout=20, follow_redirects=False,
                headers={"User-Agent":"FixMoney/1.0 (platform directory metadata)"}) as client:
            for order,(key,name,website,categories,filename) in enumerate(PLATFORMS,1):
                if args.category and args.category not in categories:
                    continue
                url = None
                if args.apply and key not in overrides:
                    existing = await database().platforms.find_one({'_id': key})
                    if existing and existing.get('image_url'):
                        print(f'{key}: existing logo retained')
                        continue
                if key in overrides:
                    try:
                        async with client.stream('GET', overrides[key], follow_redirects=True) as image:
                            if image.status_code == 200 and image.headers.get('content-type','').startswith('image/'):
                                url = str(image.url)
                    except httpx.HTTPError as exc:
                        print(f'{key}: supplied logo failed: {type(exc).__name__}')
                    if not url:
                        missing += 1
                        print(f'{key}: supplied logo not verified; unchanged')
                        continue
                try:
                    if not url:
                        url = await discover_logo(client,filename)
                except (httpx.HTTPError,ValueError) as exc:
                    print(f"{key}: logo lookup failed: {exc}")
                source = "wikimedia_commons"
                source_page = "https://commons.wikimedia.org/wiki/File:"+filename.replace(" ","_")
                if key in overrides:
                    source = "manual_verified_url"
                    source_page = overrides[key]
                if not url:
                    try:
                        url = await official_logo(client,website,key)
                        source = "official_website"
                        source_page = website
                    except (httpx.HTTPError,ValueError) as exc:
                        print(f"{key}: official website lookup failed: {exc}")
                if not url:
                    missing += 1
                if args.apply:
                    db = database()
                    await db.platforms.update_one({"_id":key},{
                        "$setOnInsert":{"name":name,"website_url":website,"enabled":True,
                                        "display_order":order,"image_url":None},
                        "$addToSet":{"categories":{"$each":categories}}},upsert=True)
                    if url:
                        await db.platforms.update_one({"_id":key} if key in overrides else {"_id":key,"image_url":{"$in":[None,""]}},
                            {"$set":{"image_url":url,"logo_source":source,
                                     "logo_source_page":source_page,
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
    parser.add_argument("--logo-file", help="JSON mapping of platform IDs to manually reviewed HTTPS image URLs")
    asyncio.run(run(parser.parse_args()))
