"""
═══════════════════════════════════════════════════════════════
  captcha_handler.py — CAPTCHA Detection & Human-in-the-Loop
  Runs as an async background monitor. When CAPTCHA is detected:
    1. 🔔 Plays a repeating alert sound
    2. ⏸️ Pauses the automation via asyncio.Event
    3. 👤 Waits for the user to solve the CAPTCHA
    4. ▶️ Auto-resumes when CAPTCHA disappears
═══════════════════════════════════════════════════════════════
"""

import asyncio
import logging
from typing import Optional

from playwright.async_api import Page

from src.utils import Config, play_alert_sound, is_element_visible, get_page_text

logger = logging.getLogger("quiz_solver")


class CaptchaHandler:
    """
    Async CAPTCHA sentinel that monitors the quiz page for CAPTCHA elements.
    
    Provides a pause_event (asyncio.Event) that the main orchestrator
    must await before each action. When CAPTCHA is detected, the event
    is cleared (pausing automation). When CAPTCHA is resolved, the
    event is set (resuming automation).
    
    Usage:
        captcha = CaptchaHandler(config, dashboard)
        captcha.start(quiz_page)
        
        # In main loop:
        await captcha.wait_if_paused()
        # ... do automation work ...
        
        captcha.stop()
    """

    def __init__(self, config: Config, dashboard=None):
        self.config = config
        self.dashboard = dashboard

        # The pause gate — automation waits on this
        # SET = running (default), CLEAR = paused (CAPTCHA detected)
        self.pause_event = asyncio.Event()
        self.pause_event.set()  # Start in running state

        # CAPTCHA detection config
        self.captcha_selectors = config.selector("captcha.selectors")
        self.text_indicators = config.selector("captcha.text_indicators")
        self.check_interval = config.get("captcha.detection_interval", 0.5)
        self.sound_alert = config.get("captcha.sound_alert", True)
        self.alert_frequency = config.get("captcha.alert_frequency", 1000)
        self.alert_duration = config.get("captcha.alert_duration", 500)
        self.alert_repeat_interval = config.get("captcha.alert_repeat_interval", 10)

        # State
        self._active = False
        self._monitor_task: Optional[asyncio.Task] = None
        self._captcha_detected = False
        self._page: Optional[Page] = None

    # ─── Lifecycle ──────────────────────────────────────────

    def start(self, page: Page):
        """Start the CAPTCHA monitor as a background async task."""
        if self._active:
            logger.debug("CAPTCHA monitor already running")
            return

        self._page = page
        self._active = True
        self._monitor_task = asyncio.create_task(self._monitor_loop())
        logger.info("🛡️  CAPTCHA monitor started")

    def stop(self):
        """Stop the CAPTCHA monitor."""
        self._active = False
        if self._monitor_task and not self._monitor_task.done():
            self._monitor_task.cancel()
        self._monitor_task = None
        self.pause_event.set()  # Ensure we're not stuck in paused state
        logger.info("🛡️  CAPTCHA monitor stopped")

    def update_page(self, page: Page):
        """Update the page being monitored (e.g., after navigation)."""
        self._page = page

    async def wait_if_paused(self):
        """
        Await this before each automation action.
        If CAPTCHA is active, this will block until the user solves it.
        If no CAPTCHA, this returns immediately.
        """
        if not self.pause_event.is_set():
            logger.info("⏸️  Automation paused — waiting for CAPTCHA resolution...")
            await self.pause_event.wait()
            logger.info("▶️  CAPTCHA resolved — automation resuming")

    @property
    def is_captcha_active(self) -> bool:
        return self._captcha_detected

    # ─── Detection Logic ────────────────────────────────────

    async def _detect_captcha(self) -> bool:
        """
        Multi-strategy CAPTCHA detection.
        Returns True if any CAPTCHA indicator is found.
        """
        if not self._page or self._page.is_closed():
            return False

        try:
            # Strategy 1: Check CSS selectors for known CAPTCHA elements
            for selector in self.captcha_selectors:
                try:
                    element = await self._page.query_selector(selector)
                    if element:
                        visible = await element.is_visible()
                        if visible:
                            logger.debug(f"CAPTCHA detected via selector: {selector}")
                            return True
                except Exception:
                    continue

            # Strategy 2: Check page text for CAPTCHA indicators
            try:
                page_text = await get_page_text(self._page)
                page_text_lower = page_text.lower()
                for indicator in self.text_indicators:
                    if indicator.lower() in page_text_lower:
                        logger.debug(f"CAPTCHA detected via text: '{indicator}'")
                        return True
            except Exception:
                pass

            # Strategy 3: Check for CAPTCHA iframes
            try:
                frames = self._page.frames
                for frame in frames:
                    frame_url = frame.url.lower()
                    captcha_domains = ["recaptcha", "hcaptcha", "challenges.cloudflare"]
                    if any(domain in frame_url for domain in captcha_domains):
                        logger.debug(f"CAPTCHA detected via iframe: {frame_url}")
                        return True
            except Exception:
                pass

        except Exception as e:
            logger.debug(f"CAPTCHA detection error (non-critical): {e}")

        return False

    # ─── Monitor Loop ───────────────────────────────────────

    async def _monitor_loop(self):
        """
        Background loop that continuously checks for CAPTCHAs.
        When detected: pause automation + alert user.
        When resolved: resume automation.
        """
        alert_timer = 0

        while self._active:
            try:
                captcha_found = await self._detect_captcha()

                if captcha_found and not self._captcha_detected:
                    # ── CAPTCHA just appeared ──
                    self._captcha_detected = True
                    self.pause_event.clear()  # PAUSE automation
                    alert_timer = 0

                    logger.warning("🚨 CAPTCHA DETECTED — Automation PAUSED")
                    logger.warning("👤 Please solve the CAPTCHA in the browser window")

                    # Update dashboard
                    if self.dashboard:
                        self.dashboard.set_captcha(True)
                        self.dashboard.log_warning("CAPTCHA detected! Please solve it manually.")
                        await self.dashboard.update()

                    # Play initial alert
                    if self.sound_alert:
                        await asyncio.get_event_loop().run_in_executor(
                            None, play_alert_sound,
                            self.alert_frequency, self.alert_duration, 3
                        )

                elif captcha_found and self._captcha_detected:
                    # ── CAPTCHA still present — periodic re-alert ──
                    alert_timer += self.check_interval
                    if alert_timer >= self.alert_repeat_interval:
                        alert_timer = 0
                        logger.info("🔔 CAPTCHA still present — re-alerting...")
                        if self.sound_alert:
                            await asyncio.get_event_loop().run_in_executor(
                                None, play_alert_sound,
                                self.alert_frequency, self.alert_duration, 2
                            )

                elif not captcha_found and self._captcha_detected:
                    # ── CAPTCHA just resolved ──
                    self._captcha_detected = False
                    self.pause_event.set()  # RESUME automation
                    alert_timer = 0

                    logger.info("✅ CAPTCHA resolved — automation RESUMING")

                    if self.dashboard:
                        self.dashboard.set_captcha(False)
                        self.dashboard.log_success("CAPTCHA resolved! Resuming automation.")
                        await self.dashboard.update()

                # Wait before next check
                await asyncio.sleep(self.check_interval)

            except asyncio.CancelledError:
                logger.debug("CAPTCHA monitor task cancelled")
                break
            except Exception as e:
                logger.debug(f"CAPTCHA monitor error (non-critical): {e}")
                await asyncio.sleep(self.check_interval)

        logger.debug("CAPTCHA monitor loop ended")
