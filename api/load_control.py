import asyncio
import logging
import psutil
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

class WorkerConfig(BaseModel):
    enabled: bool = True
    cpu_threshold: float = Field(default=75, ge=1, le=100)
    ram_threshold: float = Field(default=80, ge=1, le=100)
    poll_seconds: int = Field(default=30, ge=10, le=300)
    refresh_interval_seconds: int = Field(default=1800, ge=900, le=86400)
    refresh_batch_size: int = Field(default=3, ge=1, le=10)

async def worker_config(db, interval=1800, batch=3):
    defaults = WorkerConfig(refresh_interval_seconds=max(900, min(86400, interval)),
                            refresh_batch_size=max(1, min(10, batch)))
    await db.system_configs.update_one({"_id": "collection_engine"},
        {"$setOnInsert": defaults.model_dump()}, upsert=True)
    doc = await db.system_configs.find_one({"_id": "collection_engine"})
    return WorkerConfig.model_validate(doc)

async def can_collect(config):
    if not config.enabled:
        logger.info("Background collection paused by configuration")
        return False
    cpu = await asyncio.to_thread(psutil.cpu_percent, 0.5)
    ram = psutil.virtual_memory().percent
    allowed = cpu < config.cpu_threshold and ram < config.ram_threshold
    if not allowed:
        logger.warning("Background collection paused: CPU %.1f%% RAM %.1f%%", cpu, ram)
    return allowed

def retry_delay(attempt):
    return min(1800, 60 * 2 ** max(0, min(attempt - 1, 5)))
