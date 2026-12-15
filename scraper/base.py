import asyncio
import logging
from abc import ABC, abstractmethod
from pathlib import Path
from playwright.async_api import async_playwright, BrowserContext, Playwright
from api.config import settings
from api.models import PlatformProduct


from abc import ABC, abstractmethod
from playwright.async_api import (
    async_playwright,
    BrowserContext,
    Playwright,
)

from api.config import settings
from api.models import PlatformProduct

logger = logging.getLogger(__name__)


class BaseScraper(ABC):

    def __init__(self, platform_name: str):

        self.platform_name = platform_name

        # Separate persistent profile for every platform
        self.profile_dir = (
            settings.data_dir / "profiles" / platform_name
        )

        self.profile_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        self.lock = asyncio.Lock()
        self._context_lock = asyncio.Lock()

        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None

    async def _cleanup(self) -> None:

        if self._context is not None:
            try:
                await self._context.close()

                logger.info(
                    "%s browser context closed",
                    self.platform_name
                )

            except Exception as exc:
                logger.error(
                    "Error closing context for %s: %s",
                    self.platform_name,
                    exc
                )

            finally:
                self._context = None

        if self._playwright is not None:
            try:
                await self._playwright.stop()

            except Exception as exc:
                logger.error(
                    "Error stopping Playwright for %s: %s",
                    self.platform_name,
                    exc
                )

            finally:
                self._playwright = None

    async def get_context(
        self,
        headless: bool = False
    ) -> BrowserContext:

        async with self._context_lock:

            # Reuse existing browser context
            if self._context is not None:

                try:
                    await self._context.cookies()

                    logger.info(
                        "%s: Reusing existing browser session",
                        self.platform_name
                    )

                    return self._context

                except Exception as exc:

                    logger.warning(
                        "%s: Browser context unavailable: %s",
                        self.platform_name,
                        exc
                    )

                    await self._cleanup()

            # Start Playwright
            if self._playwright is None:
                self._playwright = (
                    await async_playwright().start()
                )

            try:

                logger.info(
                    "%s: Browser profile: %s",
                    self.platform_name,
                    self.profile_dir.resolve()
                )

                # Launch persistent browser
                self._context = (
                    await self._playwright.chromium
                    .launch_persistent_context(
                        user_data_dir=str(
                            self.profile_dir.resolve()
                        ),
                        headless=headless,
                        viewport={
                            "width": 1280,
                            "height": 800
                        },
                        timeout=60000
                    )
                )

                self._context.set_default_timeout(30000)

                self._context.set_default_navigation_timeout(
                    60000
                )

                logger.info(
                    "%s: Persistent browser launched",
                    self.platform_name
                )

                return self._context

            except Exception as exc:

                logger.error(
                    "%s: Browser launch failed: %s",
                    self.platform_name,
                    exc
                )

                await self._cleanup()
                raise

    async def close_context(self) -> None:

        async with self._context_lock:
            await self._cleanup()

    @abstractmethod
    async def search(
        self,
        query: str,
        pin: str,
        lat: float | None = None,
        lon: float | None = None
    ) -> list[PlatformProduct]:

        pass
