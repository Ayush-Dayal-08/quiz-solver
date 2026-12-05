"""
═══════════════════════════════════════════════════════════════
  browser_manager.py — Dual Persistent Browser Context Manager
  Manages two isolated Playwright browser contexts:
    1. Quiz Context  — logged into the quiz platform (Account A)
    2. Gemini Context — logged into gemini.google.com (Account B)
  Each context persists cookies/sessions in separate profile dirs.
═══════════════════════════════════════════════════════════════
"""

import logging
import sys
from pathlib import Path
from typing import Optional

from playwright.async_api import (
    async_playwright,
    Playwright,
    BrowserContext,
    Page,
)

from src.utils import Config, PROFILES_DIR

logger = logging.getLogger("quiz_solver")


class BrowserManager:
    """
    Manages two persistent browser contexts with separate login sessions.
    
    Usage:
        manager = BrowserManager(config)
        await manager.launch()
        quiz_page = await manager.get_quiz_page()
        gemini_page = await manager.get_gemini_page()
        ...
        await manager.close()
    """

    def __init__(self, config: Config):
        self.config = config

        # Playwright instance
        self._playwright: Optional[Playwright] = None

        # Browser contexts (persistent — cookies survive restarts)
        self._quiz_context: Optional[BrowserContext] = None
        self._gemini_context: Optional[BrowserContext] = None

        # Active pages
        self._quiz_page: Optional[Page] = None
        self._gemini_page: Optional[Page] = None

        # Profile directories
        self._quiz_profile = str(PROFILES_DIR / "quiz-profile")
        self._gemini_profile = str(PROFILES_DIR / "gemini-profile")

    def _resolve_browser_executable(self) -> Optional[str]:
        """Resolve Chrome/Edge/Chromium cleanly across platforms, or fall back to Playwright bundled Chromium."""
        import os
        import shutil

        configured = str(self.config.get("browser.executable_path", "") or "").strip()
        if configured and Path(configured).is_file():
            return configured

        env_path = os.environ.get("QUIZ_BROWSER_PATH", "").strip()
        if env_path and Path(env_path).is_file():
            return env_path

        candidates = []
        if sys.platform == "win32":
            candidates += [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            ]
        elif sys.platform == "darwin":
            candidates += [
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/Applications/Chromium.app/Contents/MacOS/Chromium",
            ]
        else:
            candidates += [
                "/usr/bin/google-chrome",
                "/usr/bin/google-chrome-stable",
                "/usr/bin/chromium",
                "/usr/bin/chromium-browser",
                "/usr/bin/microsoft-edge",
            ]

        for path in candidates:
            if path and Path(path).is_file():
                return path

        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                return found

        logger.info("No system browser found — using Playwright's bundled Chromium")
        return None

    # ─── Lifecycle ──────────────────────────────────────────

    async def launch(self, headless: bool = None):
        """
        Launch both browser contexts.
        Each context has its own cookies, localStorage, and session data.
        """
        if headless is None:
            headless = self.config.get("browser.headless", False)

        slow_mo = self.config.get("browser.slow_mo", 50)
        viewport_w = self.config.get("browser.viewport_width", 1366)
        viewport_h = self.config.get("browser.viewport_height", 768)
        user_agent = self.config.get("browser.user_agent", "")

        logger.info("Launching Playwright...")
        self._playwright = await async_playwright().start()

        # Common launch arguments
        common_args = [
            "--disable-blink-features=AutomationControlled",
            "--disable-features=IsolateOrigins,site-per-process",
            "--no-first-run",
            "--no-default-browser-check",
        ]

        context_options = {
            "headless": headless,
            "slow_mo": slow_mo,
            "viewport": {"width": viewport_w, "height": viewport_h},
            "args": common_args,
            "ignore_default_args": ["--enable-automation"],
        }

        if user_agent:
            context_options["user_agent"] = user_agent

        chrome_path = self._resolve_browser_executable()
        if chrome_path:
            context_options["executable_path"] = chrome_path

        # ── Context 1: Quiz Account ──
        logger.info(f"Launching Quiz browser context (profile: {self._quiz_profile})")
        try:
            self._quiz_context = await self._playwright.chromium.launch_persistent_context(
                user_data_dir=self._quiz_profile,
                **context_options,
            )
            # Anti-detection: remove webdriver flag
            await self._quiz_context.add_init_script("""
                Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
                // Remove automation-related properties
                delete navigator.__proto__.webdriver;
            """)
            logger.info("✓ Quiz browser context launched")
        except Exception as e:
            logger.error(f"Failed to launch Quiz context: {e}")
            raise

        # ── Context 2: Gemini Account ──
        logger.info(f"Launching Gemini browser context (profile: {self._gemini_profile})")
        try:
            self._gemini_context = await self._playwright.chromium.launch_persistent_context(
                user_data_dir=self._gemini_profile,
                **context_options,
            )
            await self._gemini_context.add_init_script("""
                Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
                delete navigator.__proto__.webdriver;
            """)
            logger.info("✓ Gemini browser context launched")
        except Exception as e:
            logger.error(f"Failed to launch Gemini context: {e}")
            await self._safe_close_context(self._quiz_context)
            raise

    async def close(self):
        """Gracefully close both browser contexts and Playwright."""
        logger.info("Closing browser contexts...")

        await self._safe_close_context(self._quiz_context)
        self._quiz_context = None
        self._quiz_page = None

        await self._safe_close_context(self._gemini_context)
        self._gemini_context = None
        self._gemini_page = None

        if self._playwright:
            await self._playwright.stop()
            self._playwright = None

        logger.info("✓ All browser contexts closed")

    async def _safe_close_context(self, context: Optional[BrowserContext]):
        """Safely close a browser context, handling errors."""
        if context:
            try:
                await context.close()
            except Exception as e:
                logger.warning(f"Error closing context: {e}")

    # ─── Page Access ────────────────────────────────────────

    async def get_quiz_page(self) -> Page:
        """
        Get the quiz page. Creates a new page if one doesn't exist,
        or reuses the existing one.
        """
        if self._quiz_context is None:
            raise RuntimeError("Quiz context not launched. Call launch() first.")

        if self._quiz_page is None or self._quiz_page.is_closed():
            pages = self._quiz_context.pages
            if pages:
                self._quiz_page = pages[0]
            else:
                self._quiz_page = await self._quiz_context.new_page()
            logger.debug("Quiz page ready")

        return self._quiz_page

    async def get_gemini_page(self) -> Page:
        """
        Get the Gemini page. Creates a new page if one doesn't exist,
        or reuses the existing one.
        """
        if self._gemini_context is None:
            raise RuntimeError("Gemini context not launched. Call launch() first.")

        if self._gemini_page is None or self._gemini_page.is_closed():
            pages = self._gemini_context.pages
            if pages:
                self._gemini_page = pages[0]
            else:
                self._gemini_page = await self._gemini_context.new_page()
            logger.debug("Gemini page ready")

        return self._gemini_page

    # ─── Navigation ─────────────────────────────────────────

    async def navigate_quiz(self, url: str, wait_until: str = "domcontentloaded"):
        """Navigate the quiz page to a URL."""
        page = await self.get_quiz_page()
        try:
            logger.info(f"Navigating quiz page to: {url}")
            await page.goto(url, wait_until=wait_until, timeout=30000)
            logger.debug(f"Quiz page loaded: {page.url}")
        except Exception as e:
            logger.error(f"Failed to navigate quiz page to {url}: {e}")
            raise

    async def navigate_gemini(self, url: str = None, wait_until: str = "domcontentloaded"):
        """Navigate the Gemini page to its URL."""
        if url is None:
            url = self.config.get("gemini.url", "https://gemini.google.com/app")
        page = await self.get_gemini_page()
        try:
            logger.info(f"Navigating Gemini page to: {url}")
            await page.goto(url, wait_until=wait_until, timeout=30000)
            logger.debug(f"Gemini page loaded: {page.url}")
        except Exception as e:
            logger.error(f"Failed to navigate Gemini page to {url}: {e}")
            raise

    # ─── Session Checks ────────────────────────────────────

    async def is_quiz_logged_in(self) -> bool:
        """
        Check if the quiz browser context appears to be logged in.
        Returns True only when positive Moodle logged-in indicators are present.
        """
        try:
            page = await self.get_quiz_page()
            if "/login/" in (page.url or "").lower():
                return False
            # Positive Moodle logged-in DOM indicators
            user_menu = await page.query_selector(
                ".usermenu, .userbutton, .logininfo, [data-region='usermenu'], #page-my-index, .course-content"
            )
            if user_menu:
                return True
            return False
        except Exception:
            return False

    async def is_gemini_logged_in(self) -> bool:
        """
        Check if the Gemini browser context appears to be logged in.
        Heuristic: look for the prompt input area.
        """
        try:
            page = await self.get_gemini_page()
            # Look for Gemini's input area
            input_area = await page.query_selector(
                "div[contenteditable='true'], rich-textarea, textarea"
            )
            if input_area:
                return True
            # Check for sign-in prompts
            page_text = (await page.inner_text("body")).lower()
            if "sign in" in page_text or "create an account" in page_text:
                return False
            return True
        except Exception:
            return False

    # ─── Utility ────────────────────────────────────────────

    async def get_quiz_url(self) -> str:
        """Get the current URL of the quiz page."""
        page = await self.get_quiz_page()
        return page.url

    async def get_gemini_url(self) -> str:
        """Get the current URL of the Gemini page."""
        page = await self.get_gemini_page()
        return page.url

    async def quiz_go_back(self):
        """Navigate the quiz page back."""
        page = await self.get_quiz_page()
        try:
            await page.go_back(wait_until="domcontentloaded", timeout=15000)
        except Exception as e:
            logger.warning(f"Failed to go back on quiz page: {e}")

    async def wait_for_quiz_load(self, timeout: int = 15000):
        """Wait for the quiz page to finish loading."""
        page = await self.get_quiz_page()
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=timeout)
        except Exception as e:
            logger.warning(f"Quiz page load timeout: {e}")
