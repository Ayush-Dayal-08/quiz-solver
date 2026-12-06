"""
Dual-browser manager for OS-level mode:
  1. Quiz Browser   -> 100% vanilla Chrome/Edge via subprocess (zero Playwright/CDP).
  2. Gemini Browser -> Playwright persistent context running behind Quiz Chrome.
"""

import asyncio
import ctypes
from ctypes import wintypes
from datetime import datetime
import inspect
import logging
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Callable, List, Optional, Tuple

from PIL import Image
from playwright.async_api import BrowserContext, Page, Playwright, async_playwright

from src.utils import Config, PROFILES_DIR, SCREENSHOTS_DIR
from src_os.os_input import (
    VK_CONTROL,
    VK_HOME,
    VK_LEFT,
    VK_MENU,
    VK_RETURN,
    close_window,
    enable_dpi_awareness,
    focus_and_maximize,
    get_client_screen_rect,
    hotkey,
    keep_screen_awake,
    press_key,
    scroll_human,
    type_human,
    user32,
)
from src_os.os_vision import (
    OcrLine,
    WinOcrWorker,
    capture_region,
    changed_pixel_count,
    inspect_viewport_activity,
)

logger = logging.getLogger("quiz_solver")


def find_system_browser_exe(config: Optional[Config] = None) -> str:
    """Locate Chrome/Edge via settings, QUIZ_BROWSER_PATH env var, standard paths, or PATH."""
    configured = str(config.get("browser.executable_path", "") or "").strip() if config else ""
    if configured and os.path.exists(configured):
        return configured
    env_path = os.environ.get("QUIZ_BROWSER_PATH", "").strip()
    if env_path and os.path.exists(env_path):
        return env_path
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    for cmd in ("chrome", "google-chrome", "msedge", "microsoft-edge", "chromium"):
        hit = shutil.which(cmd)
        if hit and os.path.exists(hit):
            return hit
    raise FileNotFoundError(
        "Chrome or Edge executable not found. Set 'browser.executable_path' in "
        "config/settings.yaml or set the QUIZ_BROWSER_PATH environment variable."
    )


def _visible_chrome_hwnds() -> set:
    """List all visible Chrome/Edge top-level window handles."""
    hwnds = set()
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    class_buf = ctypes.create_unicode_buffer(64)

    def callback(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
            user32.GetClassNameW(hwnd, class_buf, 64)
            if class_buf.value.startswith("Chrome_WidgetWin"):
                hwnds.add(hwnd)
        return True

    user32.EnumWindows(EnumWindowsProc(callback), 0)
    return hwnds


class OSBrowserManager:
    """
    Launches unmodified vanilla Chrome for the quiz site (driven purely via OS
    screen capture + SendInput) and Playwright Chromium/Chrome for Gemini.
    """

    def __init__(self, config: Config, dashboard=None):
        self.config = config
        self.dashboard = dashboard
        ocr_timeout = float(config.get("os.ocr_read_timeout_seconds", 60.0) or 60.0)
        self.ocr = WinOcrWorker(read_timeout=ocr_timeout)

        self._quiz_profile = str(PROFILES_DIR / "quiz-profile")
        self._gemini_profile = str(PROFILES_DIR / "gemini-profile")

        self._quiz_proc: Optional[subprocess.Popen] = None
        self.quiz_hwnd: Optional[int] = None

        self._playwright: Optional[Playwright] = None
        self._gemini_context: Optional[BrowserContext] = None
        self._gemini_page: Optional[Page] = None

    async def launch(self, start_url: str = "about:blank"):
        """Launch Playwright Gemini first in background, then vanilla Quiz Chrome in front."""
        enable_dpi_awareness()
        keep_screen_awake(True)

        exe_path = find_system_browser_exe(self.config)

        # 1. Launch Playwright Gemini context first and load Gemini URL
        logger.info("Launching Playwright Gemini context (background)...")
        self._playwright = await async_playwright().start()
        viewport_w = self.config.get("browser.viewport_width", 1366)
        viewport_h = self.config.get("browser.viewport_height", 768)
        user_agent = self.config.get("browser.user_agent", "")
        ctx_opts = {
            "headless": False,
            "executable_path": exe_path,
            "slow_mo": self.config.get("browser.slow_mo", 50),
            "viewport": {"width": viewport_w, "height": viewport_h},
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-default-browser-check",
            ],
            "ignore_default_args": ["--enable-automation"],
        }
        if user_agent:
            ctx_opts["user_agent"] = user_agent

        self._gemini_context = await self._playwright.chromium.launch_persistent_context(
            user_data_dir=self._gemini_profile,
            **ctx_opts,
        )
        await self._gemini_context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
        )
        await self.navigate_gemini()
        logger.info("✓ Gemini browser context launched")

        # 2. Launch unmodified vanilla Chrome for Quiz site on top in foreground
        await self._launch_quiz_chrome(exe_path, start_url)

    async def _launch_quiz_chrome(self, exe_path: str, start_url: str):
        before_hwnds = _visible_chrome_hwnds()
        logger.info("Launching vanilla Chrome for quiz site...")
        self._quiz_proc = subprocess.Popen(
            [
                exe_path,
                f"--user-data-dir={self._quiz_profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "--hide-crash-restore-bubble",
                "--start-maximized",
                "--new-window",
                start_url,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        # Wait for the newly created Quiz Chrome window handle
        self.quiz_hwnd = None
        wait_sec = max(5.0, float(self.config.get("os.chrome_window_wait_seconds", 30.0) or 30.0))
        deadline = time.time() + wait_sec
        while time.time() < deadline:
            new_hwnds = _visible_chrome_hwnds() - before_hwnds
            if new_hwnds:
                self.quiz_hwnd = next(iter(new_hwnds))
                break
            await asyncio.sleep(0.25)

        if not self.quiz_hwnd:
            raise RuntimeError("Could not detect launched Quiz Chrome window.")

        focus_and_maximize(self.quiz_hwnd)
        await asyncio.sleep(0.4)
        logger.info(f"✓ Vanilla Quiz Chrome ready (HWND={self.quiz_hwnd})")

    def _close_quiz_chrome_sync(self):
        if self.quiz_hwnd:
            close_window(self.quiz_hwnd)
            self.quiz_hwnd = None
        if self._quiz_proc:
            try:
                self._quiz_proc.wait(timeout=3.0)
            except Exception:
                try:
                    self._quiz_proc.terminate()
                    self._quiz_proc.wait(timeout=3.0)
                except Exception:
                    pass
            self._quiz_proc = None

    async def reload_quiz(self, wait: bool = True, label: str = "reloaded page"):
        """Reload current tab in Quiz Chrome cleanly via Ctrl+R."""
        self.focus_quiz()
        await asyncio.sleep(0.1)
        await asyncio.to_thread(hotkey, VK_CONTROL, ord("R"))
        if wait:
            await self.wait_for_page_load(min_wait=1.2, reload_after=None, label=label)

    async def reset_quiz_session(self, start_url: str):
        """
        Restart Quiz Chrome with cleared Moodle session cookies/tabs to break a stuck
        server-side Moodle PHP session lock immediately instead of waiting 2 hours.
        """
        await asyncio.to_thread(self._close_quiz_chrome_sync)
        await asyncio.sleep(0.6)

        profile_root = Path(self._quiz_profile) / "Default"
        for sub in (profile_root / "Network", profile_root):
            if sub.exists():
                for pat in ("Cookies*", "Session*"):
                    for f in sub.glob(pat):
                        if f.is_file():
                            try:
                                f.unlink()
                            except Exception:
                                pass
        sess_dir = profile_root / "Sessions"
        if sess_dir.exists():
            for f in sess_dir.iterdir():
                if f.is_file():
                    try:
                        f.unlink()
                    except Exception:
                        pass

        await self._launch_quiz_chrome(find_system_browser_exe(self.config), start_url)
        await self.wait_for_page_load(min_wait=1.5, reload_after=None, label="fresh session")

    def focus_quiz(self) -> bool:
        """Ensure vanilla Quiz Chrome is foregrounded; return True if newly focused."""
        if self.quiz_hwnd and user32.GetForegroundWindow() != self.quiz_hwnd:
            focus_and_maximize(self.quiz_hwnd)
            return True
        return False

    def _safe_client_rect(self) -> Tuple[int, int, int, int]:
        """Return valid Quiz Chrome client rect, restoring iconic/collapsed windows first."""
        if not self.quiz_hwnd:
            raise RuntimeError("Quiz browser not launched.")
        if user32.IsIconic(self.quiz_hwnd):
            focus_and_maximize(self.quiz_hwnd)
        l, t, r, b = get_client_screen_rect(self.quiz_hwnd)
        for _ in range(4):
            if not (l < -10000 or t < -10000 or r <= l + 20 or b <= t + 20):
                break
            focus_and_maximize(self.quiz_hwnd)
            time.sleep(0.08)
            l, t, r, b = get_client_screen_rect(self.quiz_hwnd)
        if l < -10000 or t < -10000 or r <= l + 20 or b <= t + 20:
            raise RuntimeError("Quiz Chrome window rectangle is invalid; restore the window and retry")
        return l, t, r, b

    def get_quiz_content_rect(self) -> Tuple[int, int, int, int]:
        """
        Return (left, top, right, bottom) of Quiz Chrome web viewport,
        excluding top tabs/address bar (~96px).
        """
        l, t, r, b = self._safe_client_rect()
        top_chrome_offset = min(100, max(75, (b - t) // 10))
        top_y = min(t + top_chrome_offset, b - 20)
        return l, top_y, max(l + 20, r), max(top_y + 20, b)

    async def wait_if_paused(self):
        """Suspend automation step safely while Web Dashboard pause is active."""
        dash = getattr(self, "dashboard", None)
        fn = getattr(dash, "wait_if_paused", None)
        if callable(fn):
            res = fn()
            if inspect.isawaitable(res):
                await res

    def _push_live_frame(self, image, label: str = "live", force: bool = False):
        """Stream viewport frame to in-memory Web Command Center without disk spam."""
        dash = getattr(self, "dashboard", None)
        if not dash or not hasattr(dash, "set_live_frame") or image is None:
            return
        if self._is_black_frame(image):
            return
        try:
            dash.set_live_frame(image, label=label, force=force)
        except Exception:
            pass

    def capture_region_safe(self, bbox: Tuple[int, int, int, int]):
        """Capture viewport bbox without stealing mouse/keyboard focus."""
        img = capture_region(bbox)
        if getattr(img, "width", 0) >= 400 and getattr(img, "height", 0) >= 250:
            self._push_live_frame(img, label="live_view", force=False)
        return img

    def get_chrome_loading_strip_rect(self) -> Tuple[int, int, int, int]:
        """Return (left, top, right, bottom) covering first-tab spinner + Reload/Stop icon."""
        l, t, r, b = self._safe_client_rect()
        # Tight box on tab spinner + Stop/Reload button only (avoids omnibox & extra tabs)
        l2 = l + 8
        t2 = t + 6
        return l2, t2, max(l2 + 16, min(r, l + 135)), max(t2 + 16, min(b, t + 82))

    async def _set_loading_status(self, message: Optional[str] = None, active: bool = True, prev=None):
        """Show/restore a clear 'waiting for loading circle' status on Dashboard."""
        if not self.dashboard:
            if message:
                logger.info(message)
            return prev
        if active:
            if prev is None:
                prev = (self.dashboard.status, getattr(self.dashboard, "status_icon", "▶"))
            self.dashboard.set_status("LOADING", "⏳")
            if message:
                self.dashboard.log_info(message)
            await self.dashboard.update()
            return prev
        if prev is not None and self.dashboard.status == "LOADING":
            self.dashboard.set_status(prev[0], prev[1])
            await self.dashboard.update()
        return None

    async def wait_for_page_load(
        self,
        timeout: float = 35.0,
        max_spinner_timeout: float = 85.0,
        http_spinner_timeout: float = 125.0,
        reload_after: Optional[float] = 55.0,
        min_wait: float = 0.8,
        poll_interval: float = 0.28,
        label: str = "page/content",
        ready_check: Optional[Callable[..., Any]] = None,
    ) -> bool:
        """
        Wait until Chrome's tab circle and in-page AJAX spinner settle (or until
        new content visibly settles / passes ready_check despite a lingering tab icon).
        """
        await self.wait_if_paused()
        await asyncio.sleep(min_wait)
        if not self.quiz_hwnd:
            return True

        if getattr(self.config, "get", None) and self.config.get("night.enabled", False):
            timeout = max(timeout, 65.0)
            max_spinner_timeout = max(max_spinner_timeout, 150.0)
            http_spinner_timeout = max(http_spinner_timeout, 190.0)

        if self.focus_quiz():
            await asyncio.sleep(0.15)

        start_t = time.time()
        deadline = start_t + max(1.0, timeout - min_wait)
        ajax_deadline = start_t + max(timeout, max_spinner_timeout)
        http_deadline = start_t + max(timeout, max_spinner_timeout, http_spinner_timeout)
        transition_deadline = start_t + 4.5

        stable_streak = 0
        busy_ticks = 0
        announced = False
        reloaded_once = False
        had_transition = False
        vp_idle_since: Optional[float] = None
        last_ready_check = 0.0
        prev_dash = None
        last_reason = "idle"
        cur_vp = None

        def _shift_timers(dt: float):
            nonlocal start_t, deadline, ajax_deadline, http_deadline, transition_deadline, vp_idle_since, last_ready_check
            if dt <= 0.05:
                return
            start_t += dt
            deadline += dt
            ajax_deadline += dt
            http_deadline += dt
            transition_deadline += dt
            if vp_idle_since is not None:
                vp_idle_since += dt
            if last_ready_check > 0:
                last_ready_check += dt

        async def _capture_pair():
            t0 = time.monotonic()
            _, strip_img = await self._capture_resilient(
                self.get_chrome_loading_strip_rect, allow_focus=False
            )
            vp_box, vp_img = await self._capture_resilient(
                self.get_quiz_content_rect, allow_focus=False
            )
            return vp_box, strip_img, vp_img, time.monotonic() - t0

        vp_rect, prev_strip, prev_vp, _ = await _capture_pair()

        while (now := time.time()) < deadline:
            t_pause_chk = time.monotonic()
            await self.wait_if_paused()
            _shift_timers(time.monotonic() - t_pause_chk)
            await asyncio.sleep(poll_interval)
            vp_rect, cur_strip, cur_vp, rec_dt = await _capture_pair()
            if rec_dt > 1.0:
                _shift_timers(rec_dt)

            tab_px = changed_pixel_count(prev_strip, cur_strip, pixel_threshold=18)
            tab_busy = tab_px >= 15
            vp_state, vp_box, vp_px = inspect_viewport_activity(prev_vp, cur_vp)
            prev_strip, prev_vp = cur_strip, cur_vp
            self._push_live_frame(cur_vp, label=f"wait_{label}" if label else "loading", force=False)

            if vp_state == "transition":
                had_transition = True
            if vp_state in ("spinner", "transition"):
                vp_idle_since = None
            elif vp_idle_since is None:
                vp_idle_since = now

            circle_busy = tab_busy or vp_state == "spinner"
            layout_settling = vp_state == "transition" and now < transition_deadline

            if circle_busy:
                if vp_state == "idle" and vp_idle_since is not None:
                    idle_for = now - vp_idle_since
                    # Content painted and stayed calm -> don't stall/Ctrl+R on a lingering tab favicon
                    if had_transition and idle_for >= 4.5:
                        logger.info(f"✓ {label} viewport settled while tab indicator still active")
                        await self._set_loading_status(active=False, prev=prev_dash)
                        return True
                    if ready_check is not None and tab_busy and idle_for >= 2.0 and (now - last_ready_check) >= 4.0:
                        last_ready_check = now
                        try:
                            lines = await self.ocr.recognize_image(cur_vp, offset_x=vp_rect[0], offset_y=vp_rect[1])
                            is_ready = ready_check(cur_vp, vp_rect, lines)
                            if inspect.isawaitable(is_ready):
                                is_ready = await is_ready
                            if is_ready:
                                logger.info(f"✓ {label} content visible on screen while tab still spinning")
                                await self._set_loading_status(active=False, prev=prev_dash)
                                return True
                        except Exception as e:
                            logger.debug(f"ready_check skipped for {label}: {e}")

                last_reason = f"tab={tab_px}px, vp={vp_state}@{vp_box}({vp_px}px)"
                stable_streak = 0
                busy_ticks += 1
                elapsed = now - start_t
                cap_deadline = http_deadline if tab_busy else ajax_deadline
                should_reload = (not had_transition) or (vp_state == "spinner")
                if (
                    reload_after is not None
                    and not reloaded_once
                    and should_reload
                    and elapsed >= reload_after
                ):
                    reloaded_once = True
                    prev_dash = await self._set_loading_status(
                        f"🔄 {label} still loading after {elapsed:.0f}s ({last_reason}) — reloading...",
                        active=True,
                        prev=prev_dash,
                    )
                    await self.reload_quiz(wait=False)
                    await asyncio.sleep(1.2)
                    vp_rect, prev_strip, prev_vp, _ = await _capture_pair()
                    had_transition = False
                    vp_idle_since = None
                    deadline = min(cap_deadline, max(deadline, time.time() + 30.0))
                    transition_deadline = time.time() + 4.5
                    continue

                if deadline < cap_deadline and (deadline - now) < 2.0:
                    deadline = min(cap_deadline, now + 10.0)
                if busy_ticks >= 3 and not announced:
                    announced = True
                    prev_dash = await self._set_loading_status(
                        f"⏳ Loading circle active — please wait for {label} ({last_reason})...",
                        active=True,
                        prev=prev_dash,
                    )
            elif layout_settling:
                stable_streak = 0
                last_reason = f"layout_transition@{vp_box}({vp_px}px)"
            else:
                stable_streak += 1
                if stable_streak >= 3:
                    await self._set_loading_status(active=False, prev=prev_dash)
                    await asyncio.sleep(0.35)
                    return True

        await self._set_loading_status(active=False, prev=prev_dash)
        if cur_vp is not None:
            self.save_image(cur_vp, f"os_wait_timeout_{label}")
        logger.warning(
            f"Loading wait for {label} timed out after {time.time() - start_t:.0f}s "
            f"[{last_reason}] — continuing"
        )
        return False

    @staticmethod
    def _is_black_frame(img) -> bool:
        """True when RDP disconnect or display sleep captures an all-black frame."""
        try:
            ext = img.convert("RGB").getextrema()
            return all(hi <= 8 for _, hi in ext)
        except Exception:
            return False

    async def _capture_resilient(
        self,
        rect_fn: Callable[[], Tuple[int, int, int, int]],
        allow_focus: bool = True,
    ) -> Tuple[Tuple[int, int, int, int], "Image.Image"]:
        """Capture screen region safely, waiting for Windows display/RDP recovery across OSError bursts."""
        is_night = bool(getattr(self.config, "get", None) and self.config.get("night.enabled", False))
        max_attempts = 45 if is_night else 15
        warned = False
        last_err: Optional[Exception] = None
        for attempt in range(max_attempts):
            await self.wait_if_paused()
            try:
                bbox = rect_fn()
                img = await asyncio.to_thread(capture_region, bbox)
                return bbox, img
            except (OSError, RuntimeError) as err:
                last_err = err
                if not warned:
                    warned = True
                    logger.warning(
                        f"Screen grab failed ({err}) — waiting for Windows display/RDP session to recover..."
                    )
                    dash = getattr(self, "dashboard", None)
                    if dash and hasattr(dash, "log_warning"):
                        dash.log_warning("Screen grab paused — waiting for Windows display/RDP recovery...")
                if attempt + 1 >= max_attempts:
                    raise
                await asyncio.sleep(2.0)
                if allow_focus and getattr(self, "focus_quiz", None):
                    self.focus_quiz()
        raise last_err if last_err is not None else OSError("screen grab failed")

    async def capture_and_ocr(
        self, label: Optional[str] = None
    ) -> Tuple["Image.Image", Tuple[int, int, int, int], List[OcrLine]]:
        """Focus Quiz Chrome, wait for window paint if switched, capture viewport, and run OCR."""
        await self.wait_if_paused()
        switched = self.focus_quiz()
        await asyncio.sleep(0.35 if switched else 0.08)
        bbox, img = await self._capture_resilient(self.get_quiz_content_rect, allow_focus=True)
        if getattr(self.config, "get", None) and self.config.get("night.enabled", False) and self._is_black_frame(img):
            logger.warning("Display/Chrome captured all-black frame in night mode — waiting for display redraw...")
            for _ in range(6):
                await asyncio.sleep(2.0)
                self.focus_quiz()
                try:
                    bbox, img = await self._capture_resilient(self.get_quiz_content_rect, allow_focus=True)
                except (OSError, RuntimeError):
                    continue
                if not self._is_black_frame(img):
                    break
        saved = False
        if label and self.config.get("logging.screenshot_every_question", True):
            self.save_image(img, label)
            saved = True
        if not saved:
            self._push_live_frame(img, label=label or "ocr_view", force=True)
        lines = await self.ocr.recognize_image(img, offset_x=bbox[0], offset_y=bbox[1])
        return img, bbox, lines

    def save_image(self, image, label: str) -> str:
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)
        path = SCREENSHOTS_DIR / f"{ts}_{safe}.png"
        image.save(path, format="PNG")
        self._push_live_frame(image, label=label, force=True)
        return str(path)

    async def navigate_quiz(self, url: str, wait_seconds: float = 2.0):
        """Navigate vanilla Quiz Chrome via Ctrl+L address bar + Enter and wait for load."""
        await self.wait_if_paused()
        self.focus_quiz()
        await asyncio.sleep(0.15)
        await asyncio.to_thread(hotkey, VK_CONTROL, ord("L"))
        await asyncio.sleep(0.15)
        await asyncio.to_thread(type_human, url)
        await asyncio.sleep(0.1)
        await asyncio.to_thread(press_key, VK_RETURN)
        await self.wait_for_page_load(min_wait=min(1.2, wait_seconds))

    async def go_back(self, wait_seconds: float = 1.5):
        """Navigate back in Quiz Chrome via Alt+Left and wait for load."""
        await self.wait_if_paused()
        self.focus_quiz()
        await asyncio.to_thread(hotkey, VK_MENU, VK_LEFT)
        await self.wait_for_page_load(min_wait=min(1.0, wait_seconds))

    async def scroll_to_top(self):
        """Scroll Quiz Chrome cleanly to top of page via Home key."""
        await self.wait_if_paused()
        self.focus_quiz()
        await asyncio.to_thread(press_key, VK_HOME)
        await asyncio.sleep(0.35)

    async def scroll_down(self, notches: int = 6):
        """Scroll Quiz Chrome down using humanized OS mouse wheel events."""
        await self.wait_if_paused()
        self.focus_quiz()
        l, t, r, b = self.get_quiz_content_rect()
        cx, cy = (l + r) // 2, (t + b) // 2
        await asyncio.to_thread(scroll_human, -abs(notches), cx, cy)
        await asyncio.sleep(0.45)

    async def scroll_up(self, notches: int = 4):
        """Scroll Quiz Chrome up using humanized OS mouse wheel events."""
        await self.wait_if_paused()
        self.focus_quiz()
        l, t, r, b = self.get_quiz_content_rect()
        cx, cy = (l + r) // 2, (t + b) // 2
        await asyncio.to_thread(scroll_human, abs(notches), cx, cy)
        await asyncio.sleep(0.45)

    async def switch_to_tab(self, index: int):
        """Switch to 1-based Chrome tab (Ctrl+1..Ctrl+9)."""
        await self.wait_if_paused()
        self.focus_quiz()
        idx = max(1, min(9, int(index)))
        await asyncio.to_thread(hotkey, VK_CONTROL, ord(str(idx)))
        await asyncio.sleep(0.3)

    async def close_current_tab(self):
        """Close the active Chrome tab via Ctrl+W."""
        await self.wait_if_paused()
        self.focus_quiz()
        await asyncio.to_thread(hotkey, VK_CONTROL, ord("W"))
        await asyncio.sleep(0.35)

    async def get_gemini_page(self) -> Page:
        if self._gemini_context is None:
            raise RuntimeError("Gemini context not launched.")
        if self._gemini_page is None or self._gemini_page.is_closed():
            pages = self._gemini_context.pages
            self._gemini_page = pages[0] if pages else await self._gemini_context.new_page()
        return self._gemini_page

    async def navigate_gemini(self, url: Optional[str] = None):
        if url is None:
            url = self.config.get("gemini.url", "https://gemini.google.com/app")
        page = await self.get_gemini_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)

    async def close(self):
        """Close OCR worker, Playwright Gemini context, and vanilla Quiz Chrome."""
        keep_screen_awake(False)
        self.ocr.close()
        if self._gemini_context:
            try:
                await self._gemini_context.close()
            except Exception as e:
                logger.warning(f"Error closing Gemini context: {e}")
            self._gemini_context = None
            self._gemini_page = None
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None
        self._close_quiz_chrome_sync()
