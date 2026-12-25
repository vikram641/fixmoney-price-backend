import asyncio
import os
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from secrets import compare_digest
from api.config import settings, init_dirs
from api.models import HealthResponse, LocationUpdateRequest, LocationResponse
from api.search import router as search_router, close_all_scrapers, release_idle_browsers
from api.catalog import router as catalog_router
from api.alerts import router as alerts_router, run_alerts_check_cycle
from api.geo import geocode_pin, reverse_geocode
from db.repository import init_database
from db.mongo import init_mongo, close_mongo, database
from api.cities import router as cities_router, seed_cities
from db.cache import close_cache
from api.refresh import run_refresh_cycle
from api.rate_limit import rate_limit
from api.body_limit import BodyLimitMiddleware
from api.platform_health import router as health_router
from api.watchlist import router as watchlist_router
from api.savings import router as savings_router
from api.batch_prices import router as batch_prices_router
from api.platform_browse import router as platform_browse_router
from api.platforms import router as platforms_router, seed_platforms, refresh_platform_logos

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_dirs()
    await init_database()
    try:
        await init_mongo()
        if database() is not None:
            await seed_cities(database())
            await seed_platforms(database())
        logo_task = asyncio.create_task(refresh_platform_logos(database())) if database() is not None else None
        alert_task = asyncio.create_task(run_alerts_check_cycle()) if settings.legacy_alerts_enabled and not settings.production_mode else None
        refresh_task = (asyncio.create_task(run_refresh_cycle())
                        if settings.refresh_enabled else None)
        idle_task = asyncio.create_task(release_idle_browsers()) if os.getenv('ENABLE_IDLE_BROWSER_RELEASE') == '1' and not settings.production_mode else None
        try:
            yield
        finally:
            if logo_task is not None:
                logo_task.cancel()
                await asyncio.gather(logo_task, return_exceptions=True)
            if idle_task is not None:
                idle_task.cancel()
                await asyncio.gather(idle_task, return_exceptions=True)
            if refresh_task is not None:
                refresh_task.cancel()
                await asyncio.gather(refresh_task, return_exceptions=True)
            if alert_task is not None:
                alert_task.cancel()
                await asyncio.gather(alert_task, return_exceptions=True)
            await close_all_scrapers()
    finally:
        try:
            await close_mongo()
        finally:
            await close_cache()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    lifespan=lifespan,
    docs_url=None if settings.production_mode else '/docs',
    redoc_url=None if settings.production_mode else '/redoc',
    openapi_url=None if settings.production_mode else '/openapi.json',
)

app.middleware("http")(rate_limit)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip() and o.strip() != "*"] if settings.production_mode else ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(search_router)
app.include_router(catalog_router)
app.include_router(cities_router)
app.include_router(health_router)
if settings.legacy_alerts_enabled and not settings.production_mode:
    app.include_router(alerts_router)
if not settings.production_mode or settings.internal_watchlist_enabled:
    app.include_router(watchlist_router)
app.include_router(savings_router)
app.include_router(batch_prices_router)
app.include_router(platform_browse_router)
app.include_router(platforms_router)
if not settings.production_mode and os.getenv('ENABLE_ARCHIVE_HISTORY_POC') == '1':
    from api.archive_history import router as archive_history_router
    app.include_router(archive_history_router)

@app.middleware("http")
async def protect_legacy_routes(request, call_next):
    path = request.url.path.rstrip("/")
    if settings.production_mode and path in {"/search", "/location", "/history", "/history/products"}:
        token = request.headers.get("x-collection-token", "")
        if not settings.collection_token or not compare_digest(token.encode("utf-8"), settings.collection_token.encode("utf-8")):
            return JSONResponse({"detail": "Forbidden"}, status_code=403)
    return await call_next(request)


location_file = settings.data_dir / "location.json"
current_location_lock = asyncio.Lock()


def load_persisted_location() -> dict:
    try:
        if location_file.exists():
            data = json.loads(location_file.read_text())
            return {
                "pin": data.get("pin", settings.default_pin),
                "lat": data.get("lat", settings.default_lat),
                "lon": data.get("lon", settings.default_lon),
            }
    except Exception as exc:
        logger.warning("Failed to load persisted location: %s", exc)
    return {
        "pin": settings.default_pin,
        "lat": settings.default_lat,
        "lon": settings.default_lon,
    }


current_location = load_persisted_location()


async def persist_location() -> None:
    try:
        location_file.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(location_file.write_text, json.dumps(current_location))
    except Exception as exc:
        logger.warning("Failed to persist location: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to persist location")


@app.get("/health", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    return HealthResponse(status="ok", version=settings.app_version)


@app.post("/location", response_model=LocationResponse)
async def set_location(update: LocationUpdateRequest) -> LocationResponse:
    async with current_location_lock:
        if update.pin:
            place = await geocode_pin(update.pin)
            if not place:
                raise HTTPException(status_code=400, detail=f"Could not locate pincode {update.pin}")
            near = update.lat is not None and update.lon is not None and abs(update.lat - place["lat"]) < 0.5 and abs(update.lon - place["lon"]) < 0.5
            current_location.update(pin=update.pin, lat=update.lat if near else place["lat"], lon=update.lon if near else place["lon"])
        elif update.lat is not None and update.lon is not None:
            place = await reverse_geocode(update.lat, update.lon)
            pin = (place or {}).get("postcode", "")
            if not (pin.isdigit() and len(pin) == 6):
                raise HTTPException(status_code=400, detail="Could not resolve a pincode for this position")
            current_location.update(pin=pin, lat=update.lat, lon=update.lon)
        else:
            raise HTTPException(status_code=400, detail="Provide a pincode or coordinates")
        await persist_location()
        return LocationResponse(**current_location)


@app.get("/location", response_model=LocationResponse)
async def get_location() -> LocationResponse:
    return LocationResponse(
        pin=current_location["pin"],
        lat=current_location["lat"],
        lon=current_location["lon"],
    )


frontend_dist_dir = Path("frontend/dist")
if not settings.production_mode and (frontend_dist_dir / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(frontend_dist_dir / "assets")), name="assets")

if frontend_dist_dir.is_dir() and not settings.production_mode:
    @app.get("/{full_path:path}")
    async def serve_frontend(full_path: str):
        base_dir = frontend_dist_dir.resolve()
        try:
            file_path = (frontend_dist_dir / full_path).resolve()
            if not file_path.is_relative_to(base_dir):
                raise HTTPException(status_code=404, detail="Not found")
        except (ValueError, RuntimeError):
            raise HTTPException(status_code=404, detail="Not found")
        if file_path.is_file():
            return FileResponse(file_path)
        index_path = frontend_dist_dir / "index.html"
        if index_path.is_file():
            return FileResponse(index_path)
        raise HTTPException(status_code=404, detail="Frontend not built yet")


if settings.production_mode:
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_request_body_bytes)
