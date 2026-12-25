"""Standalone Playwright platform metadata collector."""
import argparse
import asyncio
import json
import os
from xml.etree import ElementTree as ET
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlparse
from playwright.async_api import async_playwright, Error as BrowserError
import httpx
from db.mongo import init_mongo, close_mongo, database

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


EXTRACT = """() => {
 const meta = k => document.querySelector('meta[property="'+k+'"],meta[name="'+k+'"]')?.content || '';
 const candidates = [];
 for (const el of document.querySelectorAll('img,meta[itemprop=logo],link[itemprop=logo]')) {
   const url = el.currentSrc || el.src || el.content || el.href;
   const label = [el.alt,el.id,el.getAttribute('class'),url].join(' ');
   if (url && (/logo/i.test(label) || el.getAttribute('itemprop') === 'logo')) {
     candidates.push({url,label,header:!!el.closest('header,[role=banner],nav')});
   }
 }
 for (const el of document.querySelectorAll('header *,nav *,[role=banner] *,[class*=logo i],[id*=logo i]')) {
   const bg = getComputedStyle(el).backgroundImage;
   for (const match of bg.matchAll(/url\(["']?([^"')]+)["']?\)/g)) {
     candidates.push({url:new URL(match[1],document.baseURI).href,label:'CSS '+(el.className?.baseVal || el.className || ''),header:true});
   }
 }
 return {title:document.title,description:meta('description') || meta('og:description'),
 site_name:meta('og:site_name'), candidates};
}"""

async def collect(page, website, key, client):
    network = []
    def on_response(response):
        if response.request.resource_type == "image" and "logo" in response.url.lower():
            network.append({"url":response.url,"label":"network logo","header":False})
    page.on("response",on_response)
    response = await page.goto(website, wait_until="domcontentloaded", timeout=45000)
    if response and response.status >= 400:
        raise RuntimeError(f"Website HTTP {response.status}")
    await page.wait_for_timeout(3500)
    data = await page.evaluate(EXTRACT)
    candidates = data.pop("candidates") + network
    if key == "blinkit":
        candidates = [c for c in candidates if "logo" in c["label"].lower() or "logo" in c["url"].lower()]
    debug = Path("data/platform_logo_debug") / key
    debug.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(debug / "page.png"))
    (debug / "page.html").write_text(await page.content(),encoding="utf-8")
    svgs = await page.locator('header svg, nav svg, [role=banner] svg, a[href="/"] svg, [class*=logo i] svg').evaluate_all("(els) => els.slice(0,30).map(e => e.outerHTML)")
    for i, svg in enumerate(svgs):
        (debug / f"candidate_{i}.svg").write_text(svg,encoding="utf-8")
    print(f"{key}: inline SVG candidates={len(svgs)}, debug={debug}")
    candidates.sort(key=lambda c: not c["header"])
    print(f"{key}: title={data['title']!r}, candidates={len(candidates)}")
    tokens = {"blinkit":["blinkit"],"zepto":["zepto","primary-logo"],"flipkart":["minutes"],"instamart":["instamart"],"amazon":["amazon"],"flipkart_marketplace":["flipkart"],"myntra":["myntra"],"ajio":["ajio"],"nykaa":["nykaa"],"croma":["croma"],"reliance_digital":["reliance-digital","reliance digital"]}
    url = None
    for candidate in candidates[:30]:
        raw = candidate["url"]
        if not raw.startswith("https://") or urlparse(raw).username:
            continue
        label = candidate["label"].lower()
        asset = urlparse(raw).path.lower()
        if any(bad in asset for bad in ("youtube","studio-logo","kay-beauty","brands-logo","homepage-card-logo")):
            continue
        if not any(token in asset or token in label.replace(raw.lower(),"") for token in tokens[key]):
            continue
        print(f"  candidate: {raw}")
        try:
            async with client.stream("GET",raw) as image:
                if image.status_code == 200 and image.headers.get("content-type","").startswith("image/"):
                    url = raw
                    break
        except httpx.HTTPError:
            continue
    return data, url, page.url

async def import_svg(args):
    if not args.platform or not args.apply:
        raise ValueError("--import-svg requires --platform and --apply")
    base = os.environ.get("PLATFORM_IMAGE_BASE_URL", "").rstrip("/")
    if not base.startswith(("https://", "http://127.0.0.1:", "http://localhost:")):
        raise ValueError("Set PLATFORM_IMAGE_BASE_URL to your backend URL")
    raw = Path(args.import_svg).read_bytes()
    if len(raw) > 100000:
        raise ValueError("SVG too large")
    root = ET.fromstring(raw)
    allowed = {"svg","g","path","rect","circle","ellipse","polygon","polyline","line","defs","clipPath","linearGradient","radialGradient","stop","title","desc"}
    for el in root.iter():
        if el.tag.split("}")[-1] not in allowed:
            raise ValueError("Unsupported SVG element")
        for key,value in el.attrib.items():
            if key.split("}")[-1].lower().startswith("on") or key.split("}")[-1] in {"href","style"} or ("url(" in value and "url(#" not in value):
                raise ValueError("Unsupported SVG attribute")
    from PIL import Image
    from io import BytesIO
    print("Launching Chromium...", flush=True)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(timeout=20000)
        try:
            context = await browser.new_context(java_script_enabled=False, device_scale_factor=1)
            async def block_request(route):
                await route.abort()
            await context.route("**/*",block_request)
            page = await context.new_page()
            page.set_default_timeout(15000)
            print("Rendering SVG...", flush=True)
            await page.set_content(ET.tostring(root,encoding="unicode").replace("ns0:","").replace("xmlns:ns0=","xmlns="), wait_until="domcontentloaded", timeout=15000)
            print("Capturing PNG...", flush=True)
            png = await page.locator("svg").screenshot(omit_background=True, timeout=15000)
        finally:
            await asyncio.wait_for(browser.close(),timeout=15)
    print("Resizing PNG...", flush=True)
    with Image.open(BytesIO(png)) as image:
        image.thumbnail((512,512), Image.Resampling.LANCZOS)
        output = BytesIO()
        image.save(output,format="PNG",optimize=True)
        png = output.getvalue()
        print(f"PNG dimensions: {image.width}x{image.height}",flush=True)
    if len(png)>500000:
        raise ValueError("PNG too large")
    try:
        print("Connecting to MongoDB...", flush=True)
        await asyncio.wait_for(init_mongo(), timeout=45)
        db = database()
        if db is None:
            raise RuntimeError("MongoDB unavailable")
        result = await db.platforms.update_one({"_id":args.platform},{"$set":{
            "logo_png":png,"image_url":base+"/v1/platforms/"+args.platform+"/logo",
            "logo_source":"reviewed_official_svg","logo_updated_at":datetime.now(timezone.utc)}})
        if not result.matched_count:
            raise RuntimeError("Platform record not found")
        print(f"{args.platform}: stored PNG ({len(png)} bytes)")
    finally:
        await close_mongo()

async def run(args):
    if args.import_svg:
        await import_svg(args)
        return
    try:
        if args.apply:
            await init_mongo()
            if database() is None:
                raise RuntimeError("MongoDB unavailable")
        if args.apply and args.clear_wrong:
            for key, marker in (("flipkart_marketplace","YoutubeLogo-975df3.svg"),("myntra","studio-logo-new.svg"),("nykaa","Kay-Beauty.jpg")):
                if args.platform and args.platform != key:
                    continue
                if args.category and not any(p[0]==key and args.category in p[3] for p in PLATFORMS):
                    continue
                result = await database().platforms.update_one({"_id":key,"image_url":{"$regex":__import__("re").escape(marker)}},{"$set":{"image_url":None}})
                print(f"{key}: wrong logo cleared={result.modified_count}")
        missing = 0
        async with async_playwright() as pw, httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            browser = await pw.chromium.launch(headless=not args.headed)
            try:
                for order,(key,name,website,categories,_) in enumerate(PLATFORMS,1):
                    if args.category and args.category not in categories:
                        continue
                    if args.platform and args.platform != key:
                        continue
                    context = await browser.new_context()
                    try:
                        page = await context.new_page()
                        data,url,source = await collect(page,website,key,client)
                        if args.apply:
                            db = database()
                            await db.platforms.update_one({"_id":key},{
                                "$setOnInsert":{"name":name,"website_url":website,"enabled":True,
                                                "display_order":order,"image_url":None},
                                "$addToSet":{"categories":{"$each":categories}},
                                "$set":{"website_metadata":data,"metadata_source":source,
                                        "metadata_updated_at":datetime.now(timezone.utc)}},upsert=True)
                            if url:
                                await db.platforms.update_one({"_id":key} if args.replace_logo else {"_id":key,"image_url":{"$in":[None,""]}},
                                    {"$set":{"image_url":url,"logo_source":"official_website_playwright",
                                             "logo_source_page":source,"logo_updated_at":datetime.now(timezone.utc)}})
                        print(f"{key}: {url or 'LOGO NOT FOUND'}")
                        missing += int(not url)
                    except (BrowserError,RuntimeError,ValueError) as exc:
                        missing += 1
                        print(f"{key}: {type(exc).__name__}: {exc}")
                    finally:
                        await context.close()
                    await asyncio.sleep(1)
            finally:
                await browser.close()
        print(f"Finished; unresolved logo lookups: {missing}")
    finally:
        if args.apply:
            await close_mongo()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--category")
    parser.add_argument("--platform",choices=[p[0] for p in PLATFORMS])
    parser.add_argument("--headed",action="store_true")
    parser.add_argument("--import-svg")
    parser.add_argument("--clear-wrong",action="store_true")
    parser.add_argument("--replace-logo", action="store_true", help="Replace existing URL only when a new candidate passes checks")
    asyncio.run(run(parser.parse_args()))
