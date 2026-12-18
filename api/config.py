import os
from pathlib import Path
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Quick-Commerce Price Comparison"
    app_version: str = "1.0.0"
    debug: bool = False
    production_mode: bool = False
    cors_origins: str = ""
    legacy_alerts_enabled: bool = False
    internal_watchlist_enabled: bool = False
    max_request_body_bytes: int = Field(default=65536, ge=4096, le=1048576)

    default_pin: str = "110001"
    default_lat: float = 28.4600
    default_lon: float = 77.0600

    data_dir: Path = Path("data")
    database_url: str = "sqlite+aiosqlite:///data/comparator.db"

    mongodb_uri: str | None = None
    mongodb_database: str = "fixmoney"
    redis_url: str | None = None
    redis_catalog_ttl_seconds: int = Field(default=60, gt=0)
    redis_connect_timeout: float = Field(default=5, gt=0, le=30)
    redis_socket_timeout: float = Field(default=3, gt=0, le=30)
    redis_max_connections: int = Field(default=10, ge=1, le=100)
    redis_pool_timeout: float = Field(default=3, gt=0, le=30)
    refresh_enabled: bool = False
    refresh_interval_seconds: int = Field(default=1800, gt=0)
    refresh_batch_size: int = Field(default=3, ge=1, le=100)
    collection_enabled: bool = False
    collection_token: str | None = None

    alert_check_interval_seconds: int = Field(default=900, gt=0)
    cache_ttl_seconds: int = Field(default=300, ge=0)
    scraper_timeout_seconds: int = Field(default=45, gt=0, le=600)

    enable_blinkit: bool = True
    enable_zepto: bool = True
    enable_instamart: bool = True
    enable_flipkart: bool = True
    enable_bigbasket: bool = True

    @model_validator(mode="after")
    def _sync_database_url(self) -> "Settings":
        if self.production_mode and self.debug:
            raise ValueError("Debug must be disabled in production")
        if self.production_mode and (not self.collection_token or len(self.collection_token) < 32 or not self.redis_url or not self.mongodb_uri):
            raise ValueError("Production requires MongoDB, Redis and a strong collection token")
        if "database_url" not in self.model_fields_set:
            self.database_url = f"sqlite+aiosqlite:///{self.data_dir / 'comparator.db'}"
        return self


settings = Settings()


def init_dirs(target_settings: Settings = settings) -> None:
    os.makedirs(target_settings.data_dir, exist_ok=True)
    os.makedirs(target_settings.data_dir / "profiles", exist_ok=True)
    os.makedirs(target_settings.data_dir / "debug", exist_ok=True)
