"""Local-only proof of concept. No API exposure, database writes or access bypass."""
import argparse
import base64
import asyncio
import json
import time
from urllib.parse import urlencode, urlsplit, parse_qs
from playwright.async_api import async_playwright

# Explicit opt-in merchant hosts for the experiment; extend after reviewing access terms.
HOSTS = {"www.healthkart.com", "healthkart.com", "nutrabay.com", "www.nutrabay.com",
         "hyugalife.com", "www.hyugalife.com", "www.google.com", "www.bing.com", "html.duckduckgo.com"}

def allowed(url):
    try:
        p = urlsplit(url)
        return p.scheme == "https" and p.hostname in HOSTS and not p.username and not p.password and p.port in (None, 443)
    except ValueError:
        return False

def discover(links, limit=5):
    result = []
    for link in links:
        p = urlsplit(link)
        if p.hostname == "www.google.com" and p.path == "/url":
            link = parse_qs(p.query).get("q", parse_qs(p.query).get("url", [""]))[0]
        if p.hostname == "html.duckduckgo.com" and p.path.startswith("/l/"):
            link = parse_qs(p.query).get("uddg", [""])[0]
        if p.hostname == "www.bing.com" and p.path.startswith("/ck/"):
            encoded = parse_qs(p.query).get("u", [""])[0]
            if encoded.startswith("a1"):
                try:
                    payload = encoded[2:]
                    link = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode("utf-8")
                except (ValueError, UnicodeError):
                    continue
        if allowed(link) and urlsplit(link).hostname not in {"www.google.com", "www.bing.com", "html.duckduckgo.com"} and link not in result:
            result.append(link)
        if len(result) >= limit:
            break
    return result

def nodes(value):
    if isinstance(value, list):
        for item in value:
            yield from nodes(item)
    elif isinstance(value, dict):
        yield value
        yield from nodes(value.get("@graph", []))
        yield from nodes(value.get("mainEntity", []))

def extract(scripts, url):
    products = []
    for raw in scripts:
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            continue
        for node in nodes(data):
            types = node.get("@type", [])
            if "Product" not in ([types] if isinstance(types, str) else types or []):
                continue
            offers = node.get("offers", [])
            for offer in ([offers] if isinstance(offers, dict) else offers or []):
                if not isinstance(offer, dict) or offer.get("priceCurrency") != "INR":
                    continue
                try:
                    price = float(offer["price"])
                    if not 0 < price < 10000000:
                        continue
                except (KeyError, TypeError, ValueError):
                    continue
                if not isinstance(node.get("name"), str):
                    continue
                products.append({"name": node["name"], "price": price, "currency": "INR",
                                 "image": node.get("image"), "brand": node.get("brand"),
                                 "availability": offer.get("availability"),
                                 "seller": urlsplit(url).hostname, "product_url": url})
    return products

async def run(query, direct_url=None, provider="google"):
    start = time.monotonic()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await browser.new_context(service_workers="block", accept_downloads=False)
        async def guard(route):
            parsed = urlsplit(route.request.url)
            bing_static = (provider == "bing" and not direct_url
                           and parsed.scheme == "https"
                           and parsed.hostname in {"r.bing.com", "rs.bing.com", "th.bing.com"}
                           and route.request.resource_type in {"script", "stylesheet"})
            if (not allowed(route.request.url) and not bing_static) or route.request.resource_type in {"image", "media", "font"}:
                await route.abort()
            else:
                await route.continue_()
        await context.route("**/*", guard)
        try:
            diagnostics = {}
            if direct_url:
                if not allowed(direct_url) or urlsplit(direct_url).hostname in {"www.google.com", "www.bing.com", "html.duckduckgo.com"}:
                    return {"status": "URL_NOT_ALLOWED", "results": []}
                urls = [direct_url]
            else:
                search_url = {"google": "https://www.google.com/search?", "bing": "https://www.bing.com/search?", "duckduckgo": "https://html.duckduckgo.com/html/?"}[provider] + urlencode({"q": query + " buy online India"})
                page = await context.new_page()
                response = await page.goto(search_url, wait_until="domcontentloaded", timeout=10000)
                if not response or response.status >= 400 or "/sorry/" in page.url or "captcha" in page.url.lower():
                    diagnostics = {"http_status": response.status if response else None,
                                   "final_url": page.url, "page_title": await page.title()}
                    try:
                        await page.screenshot(path="search_debug.png", timeout=3000)
                        diagnostics["screenshot"] = "search_debug.png"
                    except Exception as exc:
                        diagnostics["screenshot_error"] = type(exc).__name__
                    return {"status": "SEARCH_BLOCKED", "diagnostics": diagnostics, "results": []}
                result_selector = "#b_results li.b_algo h2 a[href]"
                if provider == "bing":
                    try:
                        await page.locator(result_selector).first.wait_for(state="attached", timeout=5000)
                    except Exception:
                        pass
                result_links = await page.locator(result_selector).evaluate_all("(els) => els.map(e => e.href)") if provider == "bing" else []
                links = await page.locator("a[href]").evaluate_all("(els) => els.map(e => e.href)")
                links = list(dict.fromkeys(result_links + links))
                urls = discover(links)
                diagnostics = {"http_status": response.status, "final_url": page.url,
                               "page_title": await page.title(), "link_count": len(links),
                               "result_link_count": len(result_links),
                               "body_preview": (await page.locator("body").inner_text(timeout=2000))[:1500],
                               "first_links": links[:20],
                               "domains": sorted({urlsplit(link).hostname for link in links if urlsplit(link).hostname}),
                               "allowed_urls": urls, "allowed_count": len(urls)}
                try:
                    await page.screenshot(path="search_debug.png", timeout=3000)
                    diagnostics["screenshot"] = "search_debug.png"
                except Exception as exc:
                    diagnostics["screenshot_error"] = type(exc).__name__
                await page.close()
            sem = asyncio.Semaphore(2)
            async def scrape(url):
                async with sem:
                    p = await context.new_page()
                    try:
                        response = await p.goto(url, wait_until="domcontentloaded", timeout=8000)
                        if not response or response.status >= 400 or not allowed(p.url):
                            return {"url": url, "status": "UNAVAILABLE", "products": []}
                        scripts = await p.locator('script[type="application/ld+json"]').all_text_contents()
                        products = extract(scripts, p.url)
                        return {"url": url, "status": "SUCCESS" if products else "NO_STRUCTURED_PRODUCT", "products": products}
                    except Exception as exc:
                        return {"url": url, "status": "ERROR", "error": type(exc).__name__, "products": []}
                    finally:
                        await p.close()
            pages = await asyncio.gather(*(scrape(url) for url in urls))
            return {"query": query, "status": "COMPLETE" if urls else "NO_ALLOWED_LINKS",
                    "diagnostics": diagnostics, "pages": pages, "results": [p for row in pages for p in row["products"]],
                    "elapsed_seconds": round(time.monotonic() - start, 2)}
        finally:
            await browser.close()

async def main(query, direct_url=None, provider="google"):
    try:
        return await asyncio.wait_for(run(query, direct_url, provider), timeout=30)
    except TimeoutError:
        return {"status": "TIMEOUT", "results": []}
    except Exception as exc:
        return {"status": "ERROR", "error": type(exc).__name__, "results": []}

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("query", nargs="?", default="")
    parser.add_argument("--url", help="Permitted merchant product URL")
    parser.add_argument("--provider", choices=["google", "bing", "duckduckgo"], default="google")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(main(args.query, args.url, args.provider)), indent=2, ensure_ascii=True))
