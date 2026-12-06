"""
OS-level Moodle driver replacing DOM auto_login, course_finder, explorer,
navigator, content_scraper, submission_handler, and captcha_handler.
"""

import asyncio
import logging
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
from rapidfuzz import fuzz
import yaml

from src.content_scraper import ContentScraper
from src.explorer import Explorer
from src.memory_manager import MemoryManager
from src.utils import (
    Config,
    PERSISTENT_DIR,
    SidebarItem,
    extract_grade_percentage,
    extract_marks,
    harden_secret_file,
    human_delay,
    is_quiz_item,
    parse_quiz_number,
    play_alert_sound,
)
from src_os.os_browser import OSBrowserManager
from src_os.os_input import (
    VK_BACK,
    VK_CONTROL,
    VK_RETURN,
    VK_TAB,
    click_at,
    ctrl_click_at,
    hotkey,
    press_key,
    type_human,
)
from src_os.os_vision import (
    OcrLine,
    detect_captcha_lines,
    detect_page_load_error,
    detect_session_lock_error,
    filter_lines,
    find_any_text,
    find_blue_button,
    find_text,
    has_green_done_badge,
    normalize_ocr_dotted_numbers,
)

logger = logging.getLogger("quiz_solver")

DEFAULT_DASHBOARD_URL = "https://amigo.amityonline.com/my/courses.php"
PORTAL_LOGIN_URL = "https://amityonline.com/"


class OSMoodleController:
    """Drives Moodle pages in vanilla Chrome via OCR coordinates and SendInput."""

    TOPIC_LOAD_MAX_WAIT_SECONDS = 300.0
    TOPIC_LOAD_POLL_INTERVAL = 2.5

    def __init__(
        self,
        config: Config,
        browser: OSBrowserManager,
        memory: MemoryManager,
        dashboard=None,
    ):
        self.config = config
        self.browser = browser
        self.memory = memory
        self.dashboard = dashboard
        self.content_cleaner = ContentScraper()
        self._credentials = self._load_credentials()
        cfg_dash = str(config.get("quiz.dashboard_url", "") or "").strip() if config else ""
        self.dashboard_url = (
            cfg_dash
            or self._credentials.get("quiz", {}).get("dashboard_url")
            or DEFAULT_DASHBOARD_URL
        )
        self._current_course_code: Optional[str] = None
        self._recovering_session = False
        self._multi_tab_supported: Optional[bool] = None
        self._inline_topic_results: List[Tuple[dict, str, bool]] = []

    async def recover_if_session_locked(
        self, lines: Optional[Sequence[OcrLine]] = None, reopen_course: bool = True
    ) -> bool:
        """
        If Moodle shows 'Unable to obtain lock for session id ...', restart Quiz Chrome
        with fresh session cookies and re-login immediately instead of waiting 2 hours.
        """
        if self._recovering_session:
            return False
        if lines is None:
            _, _, lines = await self.browser.capture_and_ocr()
        if not detect_session_lock_error(lines):
            return False

        self._recovering_session = True
        try:
            self._dash_warn("🔒 Moodle session lock detected — restarting Chrome session cleanly...")
            if self.dashboard:
                self.dashboard.set_status("SESSION LOCK", "🔒")
                await self.dashboard.update()
            prefer_sso = bool(
                getattr(getattr(self, "config", None), "get", lambda *a: True)("auth.prefer_portal_sso", True)
            )
            await self.browser.reset_quiz_session(PORTAL_LOGIN_URL if prefer_sso else self.dashboard_url)
            if not await self.ensure_quiz_logged_in(should_stop=getattr(self, "_stop_check", None)):
                return False
            if reopen_course and self._current_course_code:
                await self.find_and_open_course(self._current_course_code)
            return True
        finally:
            self._recovering_session = False

    def _dash_warn(self, msg: str):
        logger.warning(msg)
        if self.dashboard:
            self.dashboard.log_warning(msg)

    def _dash_info(self, msg: str):
        logger.info(msg)
        if self.dashboard:
            self.dashboard.log_info(msg)

    @staticmethod
    def _load_credentials() -> dict:
        cred_path = PERSISTENT_DIR / "config" / "credentials.yaml"
        if not cred_path.exists():
            logger.warning(
                "config/credentials.yaml not found — auto-login is disabled. "
                "Copy config/credentials.example.yaml to credentials.yaml and fill it in."
            )
            return {}
        try:
            harden_secret_file(cred_path)
            with open(cred_path, "r", encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
        except Exception as exc:
            logger.error(f"Failed to load credentials from {cred_path}: {exc}")
            return {}

    # ─── CAPTCHA Guard ──────────────────────────────────────

    async def wait_if_captcha(self, should_stop=None):
        """Pause and alert user if CAPTCHA / Cloudflare appears on Quiz screen."""
        alerted = False
        while True:
            if should_stop is not None and should_stop():
                return
            _, _, lines = await self.browser.capture_and_ocr()
            hit = detect_captcha_lines(lines)
            if not hit:
                if alerted:
                    if self.dashboard:
                        self.dashboard.set_captcha(False)
                        await self.dashboard.update()
                    self._dash_info("✓ CAPTCHA cleared — resuming automation")
                return
            if not alerted:
                self._dash_warn(f"🛡️ CAPTCHA detected ({hit}) — solve in Chrome to resume...")
                if self.dashboard:
                    self.dashboard.set_captcha(True)
                    self.dashboard.set_status("CAPTCHA PAUSED", "🛡️")
                    await self.dashboard.update()
                if self.config.get("captcha.sound_alert", True):
                    await asyncio.to_thread(
                        play_alert_sound,
                        self.config.get("captcha.alert_frequency", 1000),
                        self.config.get("captcha.alert_duration", 500),
                    )
                alerted = True
            await asyncio.sleep(2.0)

    # ─── Quiz Site Auto-Login ───────────────────────────────

    @staticmethod
    def _is_portal_screen(lines: Sequence[OcrLine]) -> bool:
        """True when Chrome is on AmityOnline homepage, Student Login modal, or Digital Campus SSO page."""
        return bool(
            find_any_text(
                lines,
                [
                    "Login/Register",
                    "Login / Register",
                    "DIGITAL CAMPUS",
                    "Discover Our In-Demand Online Programs",
                    "Explore All Programs",
                    "Amity University Online Student Login",
                    "Email Id/Form Id",
                    "AMIGO Learning Portal",
                    "Platform Overview",
                    "AmityOnline Digital Campus",
                ],
                min_score=76,
            )
        )

    @staticmethod
    def _is_digital_campus_screen(lines: Sequence[OcrLine]) -> bool:
        """True when Chrome has already signed into AmityOnline Digital Campus (asodl.amizone.net)."""
        if find_any_text(
            lines, ["Email Id/Form Id", "Login/Register", "Explore All Programs"], min_score=76
        ):
            return False
        if find_any_text(
            lines,
            [
                "AMIGO Learning Portal",
                "AmityOnline Digital Campus",
                "Platform Overview",
                "Post Your Queries",
                "beSocial Community",
                "Paid Industry Certificates",
            ],
            min_score=78,
        ):
            return True
        return bool(
            find_text(lines, "AMIGO", min_score=88) and find_text(lines, "beSocial", min_score=80)
        )

    @classmethod
    def _is_amigo_ready_screen(cls, lines: Sequence[OcrLine]) -> bool:
        """True only when Chrome reached the authenticated AMIGO portal (never homepage or Digital Campus)."""
        if (
            cls._is_login_screen(list(lines))
            or cls._is_portal_screen(lines)
            or cls._is_digital_campus_screen(lines)
        ):
            return False
        if find_any_text(
            lines,
            ["Course overview", "Course Menu", "Amigo Dashboard", "Sort by course name", "View Course"],
            min_score=84,
        ):
            return True
        joined = " ".join(l.text.lower() for l in lines)
        return bool(re.search(r"\bmy\s+courses\b", joined))

    @staticmethod
    def _find_amigo_portal_tile(
        bbox: Tuple[int, int, int, int], lines: Sequence[OcrLine]
    ) -> Optional[OcrLine]:
        """Locate the AMIGO Learning Portal tile on Digital Campus even if white footer text is missed by OCR."""
        width = bbox[2] - bbox[0]
        height = bbox[3] - bbox[1]
        min_x = bbox[0] + int(width * 0.25)
        hit = find_any_text(
            lines, ["AMIGO Learning Portal", "Learning Portal"], min_score=74, x_range=(min_x, bbox[2])
        )
        if hit:
            return hit[1]
        amigo_candidates = [
            ln for ln in lines if re.search(r"\bamigo\b", ln.text, re.I) and "amity" not in ln.text.lower()
        ]
        return find_text(
            amigo_candidates,
            "AMIGO",
            min_score=88,
            x_range=(bbox[0] + int(width * 0.35), bbox[2]),
            y_range=(bbox[1] + 35, bbox[1] + int(height * 0.72)),
        )

    async def _login_via_amity_portal(self, max_attempts: int = 2) -> bool:
        """Sign into AMIGO via https://amityonline.com/ -> Student Login -> AMIGO Learning Portal (no reCAPTCHA)."""
        creds = self._credentials.get("quiz", {})
        username = creds.get("username", "")
        password = creds.get("password", "")
        if not username or not password:
            logger.error("Quiz credentials missing in config/credentials.yaml")
            return False

        for attempt in range(max_attempts):
            _, bbox, lines = await self.browser.capture_and_ocr()
            if self._is_amigo_ready_screen(lines):
                return True
            if attempt > 0 and not (self._is_portal_screen(lines) or self._is_digital_campus_screen(lines)):
                await self.browser.navigate_quiz(PORTAL_LOGIN_URL, wait_seconds=2.5)
                _, bbox, lines = await self.browser.capture_and_ocr()
                if self._is_amigo_ready_screen(lines):
                    return True
            if not self._is_portal_screen(lines) and not self._is_digital_campus_screen(lines):
                await self.browser.navigate_quiz(PORTAL_LOGIN_URL, wait_seconds=2.5)
                await self.browser.wait_for_page_load(
                    min_wait=1.0,
                    label="AmityOnline portal",
                    ready_check=lambda _i, _b, olines: (
                        self._is_portal_screen(olines)
                        or self._is_digital_campus_screen(olines)
                        or self._is_amigo_ready_screen(olines)
                    ),
                )
                _, bbox, lines = await self.browser.capture_and_ocr()
                if self._is_amigo_ready_screen(lines):
                    return True

            if not self._is_digital_campus_screen(lines):
                def _is_forgot_pw(ln: OcrLine) -> bool:
                    t = ln.text.lower()
                    return (
                        "forgot" in t
                        or "password?" in t
                        or bool(re.search(r"\b(?:rgot|got|ot)\s+password\b", t))
                    )

                def _modal_safe(olines: Sequence[OcrLine]) -> List[OcrLine]:
                    return [
                        ln
                        for ln in olines
                        if not _is_forgot_pw(ln)
                        and not any(w in ln.text.lower() for w in ("otp", "refer", "support"))
                    ]

                def _modal_scale(olines: Sequence[OcrLine]) -> float:
                    eyd_ln = find_text(olines, "Enter your details", min_score=74)
                    if eyd_ln and eyd_ln.w > 40:
                        return max(0.55, min(1.45, eyd_ln.w / 425.0))
                    title_ln = find_text(olines, "Amity University Online", min_score=76)
                    if title_ln and title_ln.w > 40:
                        return max(0.55, min(1.45, title_ln.w / 374.0))
                    return 1.0

                safe_lines = _modal_safe(lines)
                # 1. Open Login/Register modal if neither modal nor Student Login fields are open yet
                if not find_any_text(safe_lines, ["Email Id/Form Id", "Login With Email", "Student Login"], min_score=76):
                    lr_hit = find_any_text(
                        lines,
                        ["Login/Register", "Login / Register"],
                        min_score=74,
                        y_range=(bbox[1], bbox[1] + 240),
                    )
                    if lr_hit:
                        click_xy = (lr_hit[1].cx, lr_hit[1].cy)
                    else:
                        apply_hit = find_text(lines, "Apply Now", min_score=80, y_range=(bbox[1], bbox[1] + 240))
                        supp_hit = find_text(
                            lines, "Student Support", min_score=80, y_range=(bbox[1], bbox[1] + 240)
                        )
                        if apply_hit and supp_hit and supp_hit.x > apply_hit.right + 30:
                            click_xy = ((apply_hit.right + supp_hit.x) // 2, (apply_hit.cy + supp_hit.cy) // 2)
                        else:
                            if attempt == 0:
                                await self.browser.navigate_quiz(PORTAL_LOGIN_URL, wait_seconds=2.5)
                            continue
                    await asyncio.to_thread(click_at, click_xy[0], click_xy[1])
                    await asyncio.sleep(1.0)
                    _, bbox, lines = await self.browser.capture_and_ocr()
                    safe_lines = _modal_safe(lines)

                # 2. Switch modal from Register tab to Student Login tab (only when not already inside Student Login)
                in_student_tab = bool(
                    find_any_text(
                        lines,
                        ["Enter your details", "Login With Email", "Login With OTP", "Email Id/Form Id", "Password"],
                        min_score=76,
                    )
                    or any(_is_forgot_pw(ln) for ln in lines)
                )
                if not in_student_tab:
                    sl_hit = find_text(
                        safe_lines, "Student Login", min_score=80, y_range=(bbox[1] + 60, bbox[1] + 550)
                    )
                    if sl_hit:
                        await asyncio.to_thread(click_at, sl_hit.cx, sl_hit.cy)
                        await asyncio.sleep(0.9)
                        _, bbox, lines = await self.browser.capture_and_ocr()
                        safe_lines = _modal_safe(lines)

                # 2b. Guarantee 'Login With Email' mode (never OTP mode): if Password AND Forgot Password? are absent, click 'Login With Email'
                fp_lbl = next((ln for ln in lines if _is_forgot_pw(ln)), None)
                pass_lbl = find_text(
                    [ln for ln in safe_lines if "email" not in ln.text.lower()],
                    "Password",
                    min_score=78,
                    y_range=(bbox[1] + 180, bbox[3] - 60),
                )
                if not pass_lbl and not fp_lbl:
                    otp_lbl = find_text(lines, "Login With OTP", min_score=76)
                    email_mode_hit = find_text(
                        [
                            ln
                            for ln in safe_lines
                            if "email" in ln.text.lower() and (not otp_lbl or ln.cx < otp_lbl.x)
                        ],
                        "Login With Email",
                        min_score=76,
                        y_range=(bbox[1] + 120, bbox[3] - 120),
                    )
                    mode_xy = (
                        (email_mode_hit.cx, email_mode_hit.cy)
                        if email_mode_hit
                        else (
                            (
                                otp_lbl.x + max(12, min(42, otp_lbl.w // 5)),
                                otp_lbl.cy,
                            )
                            if otp_lbl and any(k in otp_lbl.text.lower() for k in ("email", "with")) and "otp" in otp_lbl.text.lower() and otp_lbl.w >= 140
                            else None
                        )
                    )
                    if mode_xy:
                        await asyncio.to_thread(click_at, mode_xy[0], mode_xy[1])
                        await asyncio.sleep(0.7)
                        _, bbox, lines = await self.browser.capture_and_ocr()
                        safe_lines = _modal_safe(lines)
                        fp_lbl = next((ln for ln in lines if _is_forgot_pw(ln)), None)
                        pass_lbl = find_text(
                            [ln for ln in safe_lines if "email" not in ln.text.lower()],
                            "Password",
                            min_score=78,
                            y_range=(bbox[1] + 180, bbox[3] - 60),
                        )

                # 3. Fill Email Id/Form Id + Password (scale-invariant & anchored above Forgot Password? / Log In)
                scale = _modal_scale(lines)
                sub_candidates = [
                    ln
                    for ln in safe_lines
                    if not any(w in ln.text.lower() for w in ("student", "with", "register", "enter your details"))
                ]
                sub_hit = find_any_text(
                    sub_candidates,
                    ["Log In", "Login", "Sign In"],
                    min_score=78,
                    y_range=(bbox[1] + 220, bbox[3] - 40),
                )
                email_candidates = [
                    ln
                    for ln in safe_lines
                    if not any(w in ln.text.lower() for w in ("with email", "student", "enter your details", "password"))
                ]
                email_hit = find_any_text(
                    email_candidates,
                    ["Email Id/Form Id", "Email Id / Form Id", "Email Id", "Form Id"],
                    min_score=76,
                    y_range=(bbox[1] + 150, bbox[3] - 80),
                )
                if email_hit:
                    ex, ey = email_hit[1].cx, email_hit[1].cy
                elif pass_lbl:
                    ex, ey = pass_lbl.cx, max(bbox[1] + 150, pass_lbl.cy - round(78 * scale))
                elif fp_lbl:
                    ex, ey = fp_lbl.x + round(35 * scale), round(fp_lbl.y - 132 * scale)
                elif sub_hit:
                    ex, ey = sub_hit[1].cx, round(sub_hit[1].y - 175 * scale)
                else:
                    lwe = find_text(
                        [ln for ln in safe_lines if "email" in ln.text.lower()],
                        "Login With Email",
                        min_score=76,
                    )
                    if lwe:
                        ex, ey = lwe.x + round(40 * scale), lwe.bottom + round(72 * scale)
                    else:
                        eyd = find_text(safe_lines, "Enter your details", min_score=76)
                        if not eyd:
                            continue
                        ex, ey = eyd.x + round(80 * scale), eyd.bottom + round(108 * scale)

                await asyncio.to_thread(click_at, ex, ey)
                await asyncio.sleep(0.18)
                await asyncio.to_thread(hotkey, VK_CONTROL, ord("A"))
                await asyncio.sleep(0.1)
                await asyncio.to_thread(press_key, VK_BACK)
                await asyncio.sleep(0.08)
                await asyncio.to_thread(type_human, username)
                await human_delay(0.35, 0.1)
                # Leave Email input cleanly via Tab so Chrome's email autofill dropdown closes before Password click
                await asyncio.to_thread(press_key, VK_TAB)
                await asyncio.sleep(0.1)

                pass_candidates = [
                    ln for ln in safe_lines if "email" not in ln.text.lower()
                ]
                pass_lbl_below = find_text(
                    pass_candidates,
                    "Password",
                    min_score=78,
                    y_range=(ey + round(18 * scale), min(bbox[3], ey + round(140 * scale))),
                    x_range=(max(bbox[0], ex - 160), min(bbox[2], ex + 340)),
                )
                if pass_lbl_below:
                    px, py = pass_lbl_below.cx, pass_lbl_below.cy
                elif fp_lbl:
                    px, py = fp_lbl.x + round(35 * scale), round(fp_lbl.y - 54 * scale)
                elif sub_hit:
                    px, py = sub_hit[1].cx, round(sub_hit[1].y - 97 * scale)
                else:
                    px, py = ex, ey + round(78 * scale)
                if fp_lbl:
                    px = min(px, fp_lbl.x + round(40 * scale))

                await asyncio.to_thread(click_at, px, py)
                await asyncio.sleep(0.18)
                await asyncio.to_thread(hotkey, VK_CONTROL, ord("A"))
                await asyncio.sleep(0.1)
                await asyncio.to_thread(press_key, VK_BACK)
                await asyncio.sleep(0.08)
                await asyncio.to_thread(type_human, password)
                await human_delay(0.35, 0.1)

                # Click harmless static modal header text to blur input & dismiss Chrome 'Manage passwords...' popup before Submit
                blur_hit = find_any_text(
                    lines,
                    ["Enter your details", "Amity University Online"],
                    min_score=74,
                    y_range=(bbox[1], max(bbox[1] + 20, ey - round(25 * scale))),
                )
                if blur_hit:
                    await asyncio.to_thread(click_at, blur_hit[1].cx, blur_hit[1].cy)
                    await asyncio.sleep(0.18)

                sub_hit_submit = find_any_text(
                    sub_candidates,
                    ["Log In", "Login", "Sign In"],
                    min_score=78,
                    y_range=(py + round(18 * scale), min(bbox[3], py + round(230 * scale))),
                )
                if sub_hit_submit:
                    sub_x = (
                        min(sub_hit_submit[1].cx, fp_lbl.x + round(45 * scale))
                        if fp_lbl
                        else sub_hit_submit[1].cx
                    )
                    await asyncio.to_thread(click_at, sub_x, sub_hit_submit[1].cy)
                else:
                    await asyncio.to_thread(press_key, VK_RETURN)

                await self.browser.wait_for_page_load(
                    timeout=45.0,
                    min_wait=1.5,
                    label="AmityOnline Digital Campus",
                    ready_check=lambda _i, obbox, olines: (
                        self._is_amigo_ready_screen(olines)
                        or self._find_amigo_portal_tile(obbox, olines) is not None
                    ),
                )
                await asyncio.sleep(0.8)
                _, bbox, lines = await self.browser.capture_and_ocr()
                if self._is_amigo_ready_screen(lines):
                    self._dash_info("✓ Signed in via AmityOnline Student Portal SSO (no CAPTCHA)")
                    return True
                if find_any_text(lines, ["invalid credentials", "incorrect password"], min_score=80):
                    logger.error("AmityOnline Student Portal rejected credentials")
                    return False

            # 4. Click 'AMIGO Learning Portal' tile on Digital Campus dashboard (poll briefly if still painting)
            portal_hit = self._find_amigo_portal_tile(bbox, lines)
            if not portal_hit:
                for _ in range(5):
                    await asyncio.sleep(1.5)
                    _, bbox, lines = await self.browser.capture_and_ocr()
                    if self._is_amigo_ready_screen(lines):
                        self._dash_info("✓ Signed in via AmityOnline Student Portal SSO (no CAPTCHA)")
                        return True
                    portal_hit = self._find_amigo_portal_tile(bbox, lines)
                    if portal_hit:
                        break
            if not portal_hit:
                continue
            self._dash_info("→ Clicking AMIGO Learning Portal tile on Digital Campus...")
            await asyncio.to_thread(click_at, portal_hit.cx, portal_hit.cy)
            await self.browser.wait_for_page_load(
                timeout=45.0,
                min_wait=1.5,
                label="AMIGO Learning Portal",
                ready_check=lambda _i, _b, olines: self._is_amigo_ready_screen(olines),
            )
            _, _, alines = await self.browser.capture_and_ocr()
            if self._is_amigo_ready_screen(alines):
                # If AMIGO opened as foreground Tab 2, close Digital Campus Tab 1 so Tab 1 stays AMIGO
                await self.browser.switch_to_tab(1)
                _, _, tab1_lines = await self.browser.capture_and_ocr()
                if not self._is_amigo_ready_screen(tab1_lines) and (
                    self._is_digital_campus_screen(tab1_lines) or self._is_portal_screen(tab1_lines)
                ):
                    await self.browser.close_current_tab()
                self._dash_info("✓ Signed in via AmityOnline Student Portal SSO (no CAPTCHA)")
                return True

            # Handle AMIGO opening in a new Chrome tab (Tab 2) while Digital Campus remains Tab 1
            if self._is_digital_campus_screen(alines) or find_any_text(
                alines, ["AMIGO Learning Portal", "Platform Overview"], min_score=78
            ):
                await self.browser.switch_to_tab(2)
                await self.browser.wait_for_page_load(
                    min_wait=1.0,
                    label="AMIGO tab",
                    ready_check=lambda _i, _b, olines: self._is_amigo_ready_screen(olines),
                )
                _, _, tlines = await self.browser.capture_and_ocr()
                if self._is_amigo_ready_screen(tlines):
                    await self.browser.switch_to_tab(1)
                    await self.browser.close_current_tab()
                    self._dash_info("✓ Signed in via AmityOnline Student Portal SSO (no CAPTCHA)")
                    return True
                await self.browser.switch_to_tab(1)

        return False

    async def ensure_quiz_logged_in(self, should_stop=None) -> bool:
        """Detect Moodle/Portal login via OCR; prefer CAPTCHA-free AmityOnline SSO when unauthenticated."""
        # Give reCAPTCHA iframe time to finish painting on freshly opened login pages
        await asyncio.sleep(1.5)
        img, bbox, lines = await self.browser.capture_and_ocr(label="os_login_check")
        is_moodle_login = self._is_login_screen(lines)
        is_portal = self._is_portal_screen(lines)
        has_captcha = bool(detect_captcha_lines(lines))

        if not is_moodle_login and not is_portal:
            await self.wait_if_captcha(should_stop=should_stop)
            return True

        creds = self._credentials.get("quiz", {})
        username = creds.get("username", "")
        password = creds.get("password", "")
        if not username or not password:
            logger.error("Quiz credentials missing in config/credentials.yaml")
            return False

        prefer_sso = bool(
            getattr(getattr(self, "config", None), "get", lambda *a: True)("auth.prefer_portal_sso", True)
        )
        if prefer_sso or is_portal or has_captcha:
            self._dash_info("🔐 Login required — using AmityOnline Student Portal SSO (CAPTCHA-free)...")
            if await self._login_via_amity_portal():
                return True
            # Re-capture before deciding whether to fall back to direct Moodle login
            img, bbox, lines = await self.browser.capture_and_ocr()
            if self._is_amigo_ready_screen(lines):
                return True
            if self._is_portal_screen(lines) or self._is_digital_campus_screen(lines) or not self._is_login_screen(lines):
                return False

        # If user already opened an image puzzle ("select all squares"), wait first without clicking inputs
        joined_low = " ".join(l.text.lower() for l in lines)
        if "select all" in joined_low:
            return await self._wait_for_login_captcha_and_submit(should_stop=should_stop)

        self._dash_info("🔐 Login screen detected — filling credentials via OS input...")
        self.browser.save_image(img, "os_login_page")

        user_lbl = find_text(lines, "Username", min_score=80)
        if user_lbl:
            await asyncio.to_thread(click_at, user_lbl.x + 65, user_lbl.bottom + 24)
            await asyncio.sleep(0.15)
            await asyncio.to_thread(hotkey, VK_CONTROL, ord("A"))
            await asyncio.sleep(0.08)
            await asyncio.to_thread(press_key, VK_BACK)
            await asyncio.to_thread(type_human, username)
            await human_delay(0.4, 0.15)

        pass_lbl = find_text(lines, "Password", min_score=80)
        if pass_lbl:
            await asyncio.to_thread(click_at, pass_lbl.x + 65, pass_lbl.bottom + 24)
            await asyncio.sleep(0.15)
            await asyncio.to_thread(hotkey, VK_CONTROL, ord("A"))
            await asyncio.sleep(0.08)
            await asyncio.to_thread(press_key, VK_BACK)
            await asyncio.to_thread(type_human, password)
            await human_delay(0.4, 0.15)

        # Re-capture after filling credentials to check if login reCAPTCHA is present
        img, bbox, lines = await self.browser.capture_and_ocr(label="os_login_pre_submit")
        if detect_captcha_lines(lines) and not self._is_recaptcha_checked(img, bbox, lines):
            return await self._wait_for_login_captcha_and_submit(should_stop=should_stop)

        btn_xy = find_blue_button(img, bbox[0], bbox[1], lines, ["Log in", "Login", "Sign in"])
        if btn_xy:
            await asyncio.to_thread(click_at, btn_xy[0], btn_xy[1])
        else:
            await asyncio.to_thread(press_key, VK_RETURN)

        await self.browser.wait_for_page_load(min_wait=1.2)
        img_after, bbox_after, after_lines = await self.browser.capture_and_ocr(label="os_login_after")
        if self._is_login_screen(after_lines):
            if detect_captcha_lines(after_lines):
                return await self._wait_for_login_captcha_and_submit(should_stop=should_stop)
            logger.error("OS login failed — still on login screen")
            return False

        self._dash_info("✓ Quiz login succeeded via OS input")
        return True

    @staticmethod
    def _is_login_screen(lines: List[OcrLine]) -> bool:
        joined = " ".join(l.text.lower() for l in lines)
        return (
            ("enter your details" in joined or "welcome to" in joined)
            or ("username" in joined and "password" in joined and "log in" in joined)
        )

    async def _wait_for_login_captcha_and_submit(self, should_stop=None) -> bool:
        """
        Pause on login reCAPTCHA until solved by user (leaving browser usable).
        Exits immediately if user logs in manually, or auto-clicks 'Log in' once
        green checkmark pixels appear next to 'I'm not a robot'.
        """
        self._dash_warn("🛡️ Login CAPTCHA detected — solve it in Chrome (script is waiting)...")
        if self.dashboard:
            self.dashboard.set_captcha(True)
            self.dashboard.set_status("CAPTCHA PAUSED", "🛡️")
            await self.dashboard.update()
        if self.config.get("captcha.sound_alert", True):
            await asyncio.to_thread(
                play_alert_sound,
                self.config.get("captcha.alert_frequency", 1000),
                self.config.get("captcha.alert_duration", 500),
            )

        auto_clicked_submit = False
        while True:
            if should_stop is not None and should_stop():
                return False
            await asyncio.sleep(1.5)
            if should_stop is not None and should_stop():
                return False
            # Do NOT steal focus aggressively while user clicks CAPTCHA in Chrome
            bbox = self.browser.get_quiz_content_rect()
            try:
                img = await asyncio.to_thread(self.browser.capture_region_safe, bbox)
            except (OSError, RuntimeError) as err:
                logger.debug(f"CAPTCHA monitor screen grab transient error: {err}")
                await asyncio.sleep(2.0)
                continue
            lines = await self.browser.ocr.recognize_image(img, offset_x=bbox[0], offset_y=bbox[1])

            if not self._is_login_screen(lines) and not detect_captcha_lines(lines):
                if self.dashboard:
                    self.dashboard.set_captcha(False)
                    await self.dashboard.update()
                self._dash_info("✓ Login CAPTCHA cleared and signed in!")
                return True

            if not auto_clicked_submit and self._is_recaptcha_checked(img, bbox, lines):
                btn_xy = find_blue_button(img, bbox[0], bbox[1], lines, ["Log in", "Login", "Sign in"])
                if btn_xy:
                    await asyncio.to_thread(click_at, btn_xy[0], btn_xy[1])
                    auto_clicked_submit = True
                    await self.browser.wait_for_page_load(
                        timeout=30.0,
                        max_spinner_timeout=45.0,
                        http_spinner_timeout=90.0,
                        reload_after=None,
                        min_wait=1.2,
                        label="login submit",
                    )

    @classmethod
    def _is_recaptcha_checked(
        cls, image, bbox: Tuple[int, int, int, int], lines: List[OcrLine]
    ) -> bool:
        """Check whether the green checkmark is visible beside 'I'm not a robot'."""
        robot_lbl = find_any_text(lines, ["I'm not a robot", "not a robot"], min_score=78)
        if not robot_lbl:
            return False
        _, rln = robot_lbl
        chk_box = (
            max(bbox[0], rln.x - 60),
            max(bbox[1], rln.y - 25),
            rln.x,
            min(bbox[3], rln.bottom + 25),
        )
        return cls._has_recaptcha_checkmark(image, bbox[0], bbox[1], chk_box)

    @staticmethod
    def _has_recaptcha_checkmark(
        image, offset_x: int, offset_y: int, chk_bbox: Tuple[int, int, int, int]
    ) -> bool:
        """Detect bright green reCAPTCHA checkmark pixels inside checkbox area."""
        rgb = image.convert("RGB")
        w, h = rgb.size
        px = rgb.load()
        x1 = max(0, chk_bbox[0] - offset_x)
        y1 = max(0, chk_bbox[1] - offset_y)
        x2 = min(w, chk_bbox[2] - offset_x)
        y2 = min(h, chk_bbox[3] - offset_y)
        hits = 0
        for y in range(y1, y2, 2):
            for x in range(x1, x2, 2):
                r, g, b = px[x, y]
                if g > 115 and (g - r) > 45 and (g - b) > 35:
                    hits += 1
                    if hits >= 6:
                        return True
        return False

    # ─── Course Finding ─────────────────────────────────────

    @staticmethod
    def _course_cards_y_min(bbox: Tuple[int, int, int, int], lines: Sequence[OcrLine]) -> int:
        """
        Return minimum Y coordinate where course cards can appear on My Courses,
        excluding the top nav, tabs, and 'Sort by / Search' input row so typed
        search queries never match themselves.
        """
        controls = find_any_text(
            lines,
            ["Sort by course name", "Sort by", "Search courses"],
            min_score=80,
            y_range=(bbox[1] + 50, bbox[1] + 290),
        )
        search_lbl = find_any_text(
            lines,
            ["Search"],
            min_score=85,
            y_range=(bbox[1] + 130, bbox[1] + 280),
        )
        anchor = controls[1] if controls else (search_lbl[1] if search_lbl else None)
        if anchor:
            return max(bbox[1] + 225, anchor.bottom + 20)
        return bbox[1] + 70

    @classmethod
    def _has_rendered_course_cards(
        cls, bbox: Tuple[int, int, int, int], lines: Sequence[OcrLine]
    ) -> bool:
        """Check above the footer whether My Courses has finished rendering course cards or empty state."""
        footer = find_text(lines, "Important Links", min_score=82)
        y_max = (footer.y - 20) if footer else (bbox[3] - 40)
        y_min = cls._course_cards_y_min(bbox, lines)
        if y_max <= y_min:
            return False
        if find_any_text(
            lines,
            ["View Course", "Resume", "Let's Start", "Completed", "In progress"],
            min_score=84,
            y_range=(y_min, y_max),
        ):
            return True
        return bool(
            find_any_text(
                lines,
                ["No courses", "You're not enrolled"],
                min_score=92,
                y_range=(y_min, y_max),
            )
        )

    async def _wait_for_course_overview_ready(self, max_attempts: int = 2):
        """Wait for AJAX course cards on 'My courses' if only the loading spinner is visible."""
        for attempt in range(max_attempts):
            _, bbox, lines = await self.browser.capture_and_ocr()
            if await self.recover_if_session_locked(lines, reopen_course=False):
                continue
            on_overview = bool(
                find_any_text(lines, ["Course overview", "Sort by course name"], min_score=80)
            )
            if not on_overview:
                return
            if self._has_rendered_course_cards(bbox, lines):
                return
            if attempt == 0:
                self._dash_info("⏳ Course overview is still loading — waiting for course cards...")
            await self.browser.wait_for_page_load(
                min_wait=1.0,
                label="Course overview cards",
                ready_check=lambda _img, obbox, olines: self._has_rendered_course_cards(obbox, olines),
            )

    async def _open_my_courses_screen(self) -> bool:
        """Navigate to My Courses and wait for course cards to render."""
        await self.browser.navigate_quiz(self.dashboard_url, wait_seconds=3.0)
        await self.recover_if_session_locked(reopen_course=False)
        if not await self.ensure_quiz_logged_in(should_stop=getattr(self, "_stop_check", None)):
            return False

        # Ensure we land on My Courses if login redirected elsewhere
        _, _, lines = await self.browser.capture_and_ocr()
        if not self._is_amigo_ready_screen(lines):
            await self.browser.navigate_quiz(self.dashboard_url, wait_seconds=2.5)

        await self._wait_for_course_overview_ready()
        return True

    async def discover_undone_courses(self) -> List[str]:
        """Scan My Courses visually and return course codes not marked 100% completed."""
        if not await self._open_my_courses_screen():
            return []

        await self.browser.scroll_to_top()
        undone: List[str] = []
        seen_codes: set = set()
        prev_sig = None

        for _ in range(10):
            _, bbox, lines = await self.browser.capture_and_ocr()
            sig = (tuple(ln.text for ln in lines[:12]), len(lines))
            if sig == prev_sig:
                break
            prev_sig = sig

            footer = find_text(lines, "Important Links", min_score=82)
            y_max = (footer.y - 20) if footer else (bbox[3] - 40)
            y_min = self._course_cards_y_min(bbox, lines)
            if y_max <= y_min:
                if footer:
                    break
                await self.browser.scroll_down(notches=6)
                continue

            area_lines = filter_lines(lines, y_range=(y_min, y_max), x_range=(bbox[0], bbox[2]))
            code_hits: List[Tuple[str, OcrLine]] = []
            for ln in area_lines:
                m_code = re.search(r"(?:\(\s*|\b)([A-Z]{2,6}\d{3,4})(?:\s*\)|\b)", ln.text)
                if m_code:
                    code_hits.append((m_code.group(1).upper(), ln))

            code_hits.sort(key=lambda pair: (pair[1].y // 40, pair[1].x))
            for code, ln in code_hits:
                if code in seen_codes:
                    continue
                seen_codes.add(code)

                cx_min = max(bbox[0], ln.x - 60)
                cx_max = min(bbox[2], ln.x + 310)
                cy_min = max(y_min, ln.y - 45)
                cy_max = min(y_max, ln.bottom + 175)
                for _ocode, oln in code_hits:
                    if oln is ln:
                        continue
                    if abs(oln.y - ln.y) <= 75 and oln.x > ln.x + 100:
                        cx_max = min(cx_max, oln.x - 16)
                    if oln.y > ln.bottom + 85 and oln.x >= cx_min - 40 and oln.x <= cx_max + 40:
                        cy_max = min(cy_max, oln.y - 25)

                card_lines = filter_lines(area_lines, y_range=(cy_min, max(cy_min + 20, cy_max)), x_range=(cx_min, max(cx_min + 40, cx_max)))
                pct_val: Optional[int] = None
                for cln in card_lines:
                    m_pct = re.search(r"(\d{1,3})\s*%", cln.text)
                    if m_pct:
                        pct_val = min(100, int(m_pct.group(1)))
                        break

                if pct_val is not None and pct_val >= 100:
                    continue
                if pct_val is None and find_text(card_lines, "Course Completed", min_score=86):
                    continue
                undone.append(code)

            if footer:
                break
            await self.browser.scroll_down(notches=6)

        return undone

    async def find_and_open_course(self, course_code: str) -> bool:
        """Open My Courses, find course_code on screen, and open its course overview."""
        code = course_code.strip().upper()
        self._current_course_code = code
        if not await self._open_my_courses_screen():
            return False
        if await self._scan_and_click_course(code, wait_first=False):
            return True

        # Fallback: click Search input if visible (or right of 'Sort by course name') and type course_code
        await self.browser.scroll_to_top()
        img, bbox, lines = await self.browser.capture_and_ocr()
        search_box = find_any_text(
            lines, ["Search", "Search courses"], min_score=82, y_range=(bbox[1] + 130, bbox[1] + 280)
        )
        click_xy = None
        if search_box:
            click_xy = (search_box[1].cx, search_box[1].cy)
        else:
            sort_hit = find_any_text(
                lines, ["Sort by course name", "Sort by"], min_score=80, y_range=(bbox[1] + 130, bbox[1] + 280)
            )
            if sort_hit:
                click_xy = (sort_hit[1].right + 90, sort_hit[1].cy)

        if click_xy:
            await asyncio.to_thread(click_at, click_xy[0], click_xy[1])
            await asyncio.sleep(0.15)
            await asyncio.to_thread(hotkey, VK_CONTROL, ord("A"))
            await asyncio.to_thread(type_human, code)
            await asyncio.to_thread(press_key, VK_RETURN)
            await self.browser.wait_for_page_load(min_wait=1.0, label=f"search results for {code}")
            await self._wait_for_course_overview_ready(max_attempts=1)
            if await self._scan_and_click_course(code, max_scrolls=4, wait_first=False):
                return True

        img, _, _ = await self.browser.capture_and_ocr(label=f"os_course_{code}_not_found")
        logger.error(f"Course '{code}' not found visually on dashboard")
        return False

    @staticmethod
    def _is_course_page_lines(code: str, lines: Sequence[OcrLine]) -> bool:
        """True only when Chrome left My Courses and actually shows an opened course page."""
        has_course_chrome = bool(
            find_any_text(
                lines,
                ["Course Menu", "Course Objectives", "#Module 1", "#Module 2", "#Module 3"],
                min_score=82,
            )
        )
        on_my_courses = bool(
            find_any_text(
                lines,
                ["Sort by course name", "View Course", "Course Completed"],
                min_score=82,
            )
        )
        if on_my_courses and not has_course_chrome:
            return False
        if has_course_chrome:
            return True
        if find_text(lines, "Activities", min_score=85) and find_any_text(lines, ["Grades", "Badges"], min_score=85):
            return True
        code_up = (code or "").strip().upper()
        if code_up and find_text(lines, code_up, min_score=86) and not on_my_courses:
            return bool(find_any_text(lines, ["Course", "Grades", "Badges"], min_score=84))
        return False

    async def _scan_and_click_course(
        self, code: str, max_scrolls: int = 8, wait_first: bool = True
    ) -> bool:
        if wait_first:
            await self.browser.wait_for_page_load(min_wait=0.5, label="course list")
        await self.browser.scroll_to_top()
        for _ in range(max_scrolls):
            img, bbox, lines = await self.browser.capture_and_ocr()
            if self._is_course_page_lines(code, lines):
                return True
            footer = find_text(lines, "Important Links", min_score=82)
            y_max = (footer.y - 20) if footer else (bbox[3] - 40)
            y_min = self._course_cards_y_min(bbox, lines)
            if y_max <= y_min:
                await self.browser.scroll_down(notches=6)
                continue
            hit = find_text(lines, code, min_score=86, y_range=(y_min, y_max))
            if hit:
                # Try clicking 'View Course' inside this card (up to 2 tries without aborting slow load via Ctrl+R)
                for _click_try in range(2):
                    action_hit = find_any_text(
                        lines,
                        ["View Course", "Resume", "Let's Start"],
                        min_score=80,
                        y_range=(max(y_min, hit.y - 30), min(y_max, hit.bottom + 150)),
                        x_range=(max(bbox[0], hit.x - 80), min(bbox[2], hit.right + 120)),
                    )
                    target = action_hit[1] if action_hit else hit
                    await asyncio.to_thread(click_at, target.cx, target.cy)
                    await self.browser.wait_for_page_load(
                        timeout=45.0,
                        max_spinner_timeout=95.0,
                        http_spinner_timeout=115.0,
                        reload_after=None,
                        min_wait=1.2,
                        label=f"course {code}",
                        ready_check=lambda _img, _b, olines: self._is_course_page_lines(code, olines),
                    )
                    _, bbox, lines = await self.browser.capture_and_ocr()
                    if await self.recover_if_session_locked(lines, reopen_course=False):
                        return False
                    if self._is_course_page_lines(code, lines):
                        return True
                    logger.warning(f"Course click verification failed for {code} — retrying card")
                    footer = find_text(lines, "Important Links", min_score=82)
                    y_max = (footer.y - 20) if footer else (bbox[3] - 40)
                    y_min = self._course_cards_y_min(bbox, lines)
                    if y_max <= y_min:
                        break
                    hit = find_text(lines, code, min_score=86, y_range=(y_min, y_max)) or hit
            if footer:
                break
            await self.browser.scroll_down(notches=6)
        return False

    # ─── Module Exploration (Card-Based Visual Scan) ────────

    async def explore_modules(
        self, target_modules: List[int], force: bool = False
    ) -> Dict[str, dict]:
        """Explore each requested module visually via OS scrolling and OCR."""
        if not force and not self.config.get("exploration.force_re_explore", False):
            all_cached = all(self.memory.has_site_map(f"module_{m}") for m in target_modules)
            if all_cached:
                logger.info("Site map found in memory — skipping visual exploration")
                return {f"module_{m}": self.memory.get_site_map(f"module_{m}") for m in target_modules}

        result: Dict[str, dict] = {}
        for mod_num in target_modules:
            if force and hasattr(self.browser, "reload_quiz"):
                # Tab 1 remains on Module <mod_num> after Ctrl+Click batches; reload stale DOM before verification scan
                if hasattr(self.browser, "scroll_to_top"):
                    await self.browser.scroll_to_top()
                _, pre_bbox, pre_lines = await self.browser.capture_and_ocr()
                if self._is_on_module_page(mod_num, pre_bbox, pre_lines):
                    await self.browser.reload_quiz(wait=True, label=f"refresh Module {mod_num}")
            if not await self.open_module_page(mod_num):
                logger.warning(f"Could not open Module {mod_num} card")
                continue

            items = await self._scan_module_cards(mod_num)
            items_dicts = [Explorer._item_to_dict(it) for it in items]
            module_key = f"module_{mod_num}"
            if items_dicts:
                self.memory.set_site_map(module_key, items_dicts)
            result[module_key] = {"items": items_dicts}

            # Return to course overview before next module via Course tab (fallback Alt+Left)
            if len(target_modules) > 1:
                if not await self._return_to_course_overview():
                    await self.browser.go_back(wait_seconds=2.0)
                    if force and hasattr(self.browser, "reload_quiz"):
                        await self.browser.reload_quiz(wait=True, label="refresh Course overview")

        return result

    @staticmethod
    def _filter_module_card_lines(lines: Sequence[OcrLine]) -> List[OcrLine]:
        """Exclude prerequisite notices like 'Not visible unless: #Module 5' when locating module cards."""
        return [
            ln for ln in lines
            if "unless" not in ln.text.lower() and "not visible" not in ln.text.lower()
        ]

    @staticmethod
    def _main_content_x_range(
        bbox: Tuple[int, int, int, int], lines: Sequence[OcrLine]
    ) -> Tuple[int, int]:
        """
        Return X range for the main content column, excluding the left Course Menu
        sidebar even when the 'Course Menu' title has scrolled off screen.
        """
        width = bbox[2] - bbox[0]
        left_col_end = bbox[0] + int(width * 0.22)
        if find_text(lines, "Course Menu", min_score=80, x_range=(bbox[0], bbox[0] + int(width * 0.28))):
            return left_col_end, bbox[2]

        left_items = [
            ln
            for ln in lines
            if ln.y > bbox[1] + 85
            and bbox[0] <= ln.x
            and ln.right <= left_col_end
            and re.search(
                r"(?:#?Module\s+\d+|Quiz\s*:|\d+\.\d+)",
                normalize_ocr_dotted_numbers(ln.text),
                re.I,
            )
        ]
        right_content = [
            ln for ln in lines if ln.y > bbox[1] + 85 and ln.x > bbox[0] + int(width * 0.25)
        ]
        if len(left_items) >= 3 and len(right_content) >= 2:
            return left_col_end, bbox[2]
        return bbox[0], bbox[2]

    @classmethod
    def _is_on_module_page(
        cls, module_num: int, bbox: Tuple[int, int, int, int], lines: Sequence[OcrLine]
    ) -> bool:
        """
        Verify visually that the current screen is inside #Module <module_num>'s card page
        (not inside a quiz/topic activity, Course Overview, or another module's page).
        """
        norm_lines = [
            OcrLine(re.sub(r"\bmodu[1Il]e\b", "Module", ln.text, flags=re.I), ln.x, ln.y, ln.w, ln.h, ln.words)
            for ln in lines
        ]
        in_quiz_or_activity = find_any_text(
            norm_lines,
            [
                "Question 1",
                "Quiz navigation",
                "Finish attempt",
                "Attempt quiz",
                "Re-attempt",
                "Continue your attempt",
                "Summary of attempt",
                "Finish review",
                "Not yet answered",
                "Answer saved",
                "Highest grade",
                "Mark as done",
                "Done: View",
                "Answer the questions",
                "Previous Activity",
                "Next Section",
                "Jump to activity",
            ],
            min_score=82,
        )
        if in_quiz_or_activity:
            return False

        main_x = cls._main_content_x_range(bbox, norm_lines)
        width = bbox[2] - bbox[0]
        # Heading '#Module X : ...' is left-aligned in main area; prev/next pills sit on right (>72%)
        heading_x_range = (main_x[0], min(main_x[1], bbox[0] + int(width * 0.72)))
        no_overview_cards = not find_any_text(
            norm_lines,
            ["Let's Start", "Course Objectives", "Sort by course name", "View Course"],
            min_score=80,
            y_range=(bbox[1] + 200, bbox[3]),
            x_range=main_x,
        )
        mod_header = find_any_text(
            norm_lines,
            [f"#Module {module_num}", f"Module {module_num} :"],
            min_score=84,
            y_range=(bbox[1] + 75, min(bbox[3], bbox[1] + 680)),
            x_range=heading_x_range,
        )
        if not mod_header:
            # Windows OCR can skip the bold '#Module N' header row; verify via N.x.y cards & right nav pill.
            has_breadcrumb_slash = any(
                "/" in ln.text
                for ln in filter_lines(norm_lines, y_range=(bbox[1] + 60, bbox[1] + 220), x_range=main_x)
            )
            if has_breadcrumb_slash or not no_overview_cards:
                return False
            other_main_hdr = any(
                int(m) != module_num
                for ln in filter_lines(
                    norm_lines,
                    y_range=(bbox[1] + 180, min(bbox[3], bbox[1] + 680)),
                    x_range=heading_x_range,
                )
                if "/" not in ln.text
                for m in re.findall(r"#?\bModule\s+(\d+)\b", ln.text, re.I)
            )
            if other_main_hdr:
                return False
            target_card_hits = 0
            other_card_hits = 0
            for ln in filter_lines(norm_lines, y_range=(bbox[1] + 260, bbox[3]), x_range=main_x):
                nt = normalize_ocr_dotted_numbers(ln.text)
                for m in re.findall(r"(?:^|\bQuiz\s*:\s*|\s)(\d+)\.\d+(?:\.\d+)?", nt, re.I):
                    if int(m) == module_num:
                        target_card_hits += 1
                    else:
                        other_card_hits += 1
            right_pill_fallback = bool(
                find_any_text(
                    norm_lines,
                    [f"Module {module_num + 1}", f"Module {module_num - 1}"],
                    min_score=78,
                    y_range=(bbox[1] + 380, bbox[3]),
                    x_range=(heading_x_range[1] - 40, main_x[1]),
                )
            )
            return (
                (target_card_hits >= 2 and target_card_hits > other_card_hits)
                or (right_pill_fallback and target_card_hits >= 1 and target_card_hits >= other_card_hits)
            )

        if "/" in mod_header[1].text:
            return False

        # Ensure it's not a dark Course Overview grid card (cards sit in 3-col grid with 'Let's Start'/'Resume')
        has_cards_or_progress = find_any_text(
            norm_lines,
            ["Quiz :", "1.1.1", f"{module_num}.1.", "To do", "0%", "100%"],
            min_score=75,
            y_range=(mod_header[1].bottom, bbox[3]),
            x_range=main_x,
        )
        # Right-hand module navigation pills ('< #Module 2', 'Module 4 >', 'Feedback Form') only exist on module subpages
        right_nav_pill = find_any_text(
            norm_lines,
            [
                f"Module {module_num - 1}",
                f"Module {module_num + 1}",
                "Feedback Form",
            ],
            min_score=75,
            y_range=(mod_header[1].y - 30, mod_header[1].bottom + 40),
            x_range=(heading_x_range[1] - 40, main_x[1]),
        )
        # Also make sure other '#Module N' overview cards are not sitting beside it at same Y
        other_mod_same_row = any(
            m != str(module_num)
            for ln in filter_lines(
                norm_lines,
                y_range=(mod_header[1].y - 30, mod_header[1].bottom + 30),
                x_range=heading_x_range,
            )
            for m in re.findall(r"#?\bModule\s+(\d+)\b", ln.text, re.I)
        )
        return bool(has_cards_or_progress or right_nav_pill or no_overview_cards) and not other_mod_same_row

    async def _return_to_course_overview(self) -> bool:
        """Return from a wrong #Module subpage or activity back to the Course Overview cards grid."""
        await self.browser.scroll_to_top()
        _, bbox, lines = await self.browser.capture_and_ocr()
        main_x = self._main_content_x_range(bbox, lines)
        tab_y = (bbox[1] + 250, min(bbox[3], bbox[1] + 620))

        # Overview already visible when multiple "Let's Start" / card titles sit in main_x
        if find_any_text(lines, ["Let's Start"], min_score=80, y_range=(bbox[1] + 250, bbox[3]), x_range=main_x):
            return True

        def _overview_ready(_img, obbox, olines):
            mx = self._main_content_x_range(obbox, olines)
            return bool(
                find_any_text(
                    olines,
                    ["Let's Start", "Course Objectives"],
                    min_score=80,
                    y_range=(obbox[1] + 220, obbox[3]),
                    x_range=mx,
                )
            )

        # 1. Exact 'Course' tab next to Grades/Activities/Badges
        course_tab = find_text(
            lines, "Course", min_score=78, y_range=tab_y, x_range=(main_x[0], main_x[0] + 220)
        )
        if course_tab:
            await asyncio.to_thread(click_at, course_tab.cx, course_tab.cy)
            await self.browser.wait_for_page_load(min_wait=1.0, label="Course overview", ready_check=_overview_ready)
            return True

        # 2. OCR sometimes garbles 'Course' (e.g. "cow; \"" because of underline); derive from 'Grades' or 'Activities'
        grades_tab = find_text(lines, "Grades", min_score=82, y_range=tab_y, x_range=(main_x[0] + 80, main_x[0] + 380))
        if grades_tab:
            await asyncio.to_thread(click_at, max(main_x[0] + 40, grades_tab.x - 58), grades_tab.cy)
            await self.browser.wait_for_page_load(min_wait=1.0, label="Course overview", ready_check=_overview_ready)
            return True

        act_tab = find_text(lines, "Activities", min_score=82, y_range=tab_y, x_range=(main_x[0] + 150, main_x[0] + 520))
        if act_tab:
            await asyncio.to_thread(click_at, max(main_x[0] + 40, act_tab.x - 135), act_tab.cy)
            await self.browser.wait_for_page_load(min_wait=1.0, label="Course overview", ready_check=_overview_ready)
            return True

        # 3. Inside an activity/quiz page: click the Course root segment in top breadcrumb ('Course / #Module N / ...')
        course_code = getattr(self, "_current_course_code", "") or ""
        top_crumbs = [
            ln for ln in filter_lines(lines, y_range=(bbox[1] + 55, bbox[1] + 170), x_range=main_x)
            if "/" in ln.text
        ]
        if top_crumbs:
            cln = top_crumbs[0]
            first_seg = cln.text.split("/")[0]
            if course_code and course_code.lower() in first_seg.lower():
                bx, by = cln.word_center(course_code)
            else:
                bx, by = (min(cln.right - 15, cln.x + min(110, max(20, cln.w // 6))), cln.cy)
            await asyncio.to_thread(click_at, bx, by)
            await self.browser.wait_for_page_load(min_wait=1.0, label="Course overview", ready_check=_overview_ready)
            _, abbox, after_lines = await self.browser.capture_and_ocr()
            if self._is_course_page_lines(course_code, after_lines) or _overview_ready(None, abbox, after_lines):
                return True

        # 4. Fallback when tabs & breadcrumb weren't usable: re-open active course cleanly via My Courses
        if course_code and await self.find_and_open_course(course_code):
            return True

        return False

    @staticmethod
    def _module_card_bounds(
        ln: OcrLine,
        card_lines: List[OcrLine],
        bbox: Tuple[int, int, int, int],
        main_x_range: Tuple[int, int],
    ) -> Tuple[int, int]:
        """Tight x-bounds for a single Course Overview card so lookup/clicks stay out of neighbor cards."""
        x_min = max(bbox[0], min(main_x_range[0], ln.x - 12), ln.x - 60)
        x_max = min(bbox[2], max(ln.right + 20, ln.x + 285))
        right_candidates = [
            o.x - 24
            for o in card_lines
            if o is not ln
            and abs(o.y - ln.y) <= 45
            and o.x >= ln.x + 120
            and re.search(
                r"(?:^|\s|#)(?:Module\s+\d+|Study\s+Material|Live\s+Class|VIRTUAL)",
                o.text,
                re.IGNORECASE,
            )
        ]
        if right_candidates:
            x_max = min(x_max, min(right_candidates))
        return (x_min, max(x_min + 60, x_max))

    async def scan_course_overview_progress(
        self, target_modules: Optional[List[int]] = None
    ) -> Dict[int, Optional[int]]:
        """Return to Course Overview and read visual completion % (auto-discovering modules when None)."""
        await self._return_to_course_overview()
        await self.browser.scroll_to_top()
        progress: Dict[int, Optional[int]] = {}
        target_set = {int(m) for m in target_modules} if target_modules is not None else None
        max_steps = 4 if target_set is not None else 6
        prev_sig = None

        for step in range(max_steps):
            _, bbox, lines = await self.browser.capture_and_ocr(
                label="os_course_overview_verify" if step == 0 else None
            )
            sig = (tuple(ln.text for ln in lines[:12]), len(lines))
            if target_set is None and sig == prev_sig:
                break
            prev_sig = sig

            main_x = self._main_content_x_range(bbox, lines)
            card_lines = self._filter_module_card_lines(lines)
            if target_set is not None:
                candidate_nums = [(m, None) for m in sorted(target_set)]
            else:
                discovered: List[Tuple[int, OcrLine]] = []
                for ln in filter_lines(card_lines, y_range=(bbox[1] + 80, bbox[3] - 40), x_range=main_x):
                    m_mod = re.search(r"#?\bModule\s*(\d+)\b", ln.text, re.I)
                    if m_mod:
                        discovered.append((int(m_mod.group(1)), ln))
                candidate_nums = discovered

            for mod_num, direct_ln in candidate_nums:
                if mod_num in progress and progress[mod_num] not in (-1,):
                    if target_set is None or progress[mod_num] is not None:
                        continue
                ln = direct_ln
                if ln is None:
                    card_hit = find_any_text(
                        card_lines,
                        [f"#Module {mod_num}", f"Module {mod_num} :"],
                        min_score=82,
                        y_range=(bbox[1] + 80, bbox[3] - 40),
                        x_range=main_x,
                    )
                    if not card_hit:
                        continue
                    ln = card_hit[1]
                band_y = (ln.y, min(bbox[3], ln.bottom + 240))
                band_x = self._module_card_bounds(ln, card_lines, bbox, main_x)
                if find_any_text(lines, ["Not available"], min_score=82, y_range=band_y, x_range=band_x):
                    progress[mod_num] = None
                    continue
                pct = None
                for bl in filter_lines(lines, y_range=band_y, x_range=band_x):
                    m_pct = re.search(r"(\d{1,3})\s*%", bl.text)
                    if m_pct:
                        pct = min(100, int(m_pct.group(1)))
                        break
                if pct is not None:
                    progress[mod_num] = pct
                elif find_any_text(lines, ["Let's Start", "Resume"], min_score=80, y_range=band_y, x_range=band_x):
                    progress[mod_num] = 0
                elif target_set is None:
                    progress.setdefault(mod_num, -1)

            if target_set is not None and len(progress) >= len(target_set):
                break
            if target_set is None and find_text(lines, "Important Links", min_score=82):
                break
            await self.browser.scroll_down(notches=5)

        return progress

    async def open_module_page(self, module_num: int) -> bool:
        """Ensure we are on #Module <module_num> card page via breadcrumb or course card."""
        await self.browser.wait_for_page_load(min_wait=0.4, label=f"Module {module_num}")
        _, bbox, lines = await self.browser.capture_and_ocr()
        if await self.recover_if_session_locked(lines, reopen_course=True):
            _, bbox, lines = await self.browser.capture_and_ocr()

        if self._is_on_module_page(module_num, bbox, lines):
            return True

        main_x = self._main_content_x_range(bbox, lines)
        on_activity_or_quiz = bool(find_any_text(
            lines,
            ["Attempt quiz", "Continue your attempt", "Summary of attempt", "Question 1", "Mark as done", "Done: View"],
            min_score=82,
        ))
        on_overview = bool(find_any_text(
            lines,
            ["Let's Start", "Course Objectives"],
            min_score=80,
            x_range=main_x,
        ))
        if not on_activity_or_quiz and not on_overview:
            # Scrolled down inside the current module page (e.g. between batches): scroll to top first.
            await self.browser.scroll_to_top()
            _, bbox, lines = await self.browser.capture_and_ocr()
            if self._is_on_module_page(module_num, bbox, lines):
                return True
            main_x = self._main_content_x_range(bbox, lines)
            on_overview = bool(find_any_text(
                lines,
                ["Let's Start", "Course Objectives"],
                min_score=80,
                x_range=main_x,
            ))

        top_band = (bbox[1], bbox[1] + 150)

        # Try clicking breadcrumb "#Module X" near top of activity/quiz page
        crumb = find_any_text(
            lines,
            [f"#Module {module_num}", f"Module {module_num}"],
            min_score=82,
            y_range=top_band,
            x_range=main_x,
        )
        if crumb:
            cx, cy = crumb[1].word_center("Module")
            await asyncio.to_thread(click_at, cx, cy)
            await self.browser.wait_for_page_load(
                min_wait=1.0,
                label=f"Module {module_num}",
                ready_check=lambda _img, obbox, olines: self._is_on_module_page(module_num, obbox, olines),
            )
            _, abbox, alines = await self.browser.capture_and_ocr()
            if self._is_on_module_page(module_num, abbox, alines):
                return True

        # Return to Course Overview if currently inside another module (skip when already on Overview)
        if crumb or not on_overview:
            await self._return_to_course_overview()

        # Otherwise scan Course Overview for Module card (skip left Course Menu sidebar)
        mod_queries = [f"#Module {module_num}", f"Module {module_num} :", f"Module {module_num}"]
        is_night = bool(getattr(getattr(self, "config", None), "get", lambda *a: False)("night.enabled", False))
        max_scrolls = 10 if is_night else 7

        await self.browser.scroll_to_top()
        for scroll_idx in range(max_scrolls):
            img, bbox, lines = await self.browser.capture_and_ocr(
                label=f"os_module_{module_num}_lookup" if scroll_idx == 0 else None
            )
            if await self.recover_if_session_locked(lines, reopen_course=True):
                continue
            main_x_range = self._main_content_x_range(bbox, lines)
            card_lines = self._filter_module_card_lines(lines)

            card_hit = find_any_text(
                card_lines,
                mod_queries,
                min_score=82,
                y_range=(bbox[1] + 80, bbox[3] - 40),
                x_range=main_x_range,
            )
            if card_hit:
                _, ln = card_hit
                if ln.y > bbox[3] - 190 and scroll_idx < max_scrolls - 1:
                    await self.browser.scroll_down(notches=3)
                    continue
                btn_area_y = (ln.y, min(bbox[3], ln.bottom + 240))
                btn_area_x = self._module_card_bounds(ln, card_lines, bbox, main_x_range)
                # Check if module is locked ("Not available unless...")
                if find_any_text(lines, ["Not available"], min_score=82, y_range=btn_area_y, x_range=btn_area_x):
                    self._dash_warn(f"Module {module_num} appears locked ('Not available') on course page")
                    self.browser.save_image(img, f"os_module_{module_num}_locked")
                    return False

                action_btn = find_any_text(
                    lines,
                    ["Let's Start", "Resume"],
                    min_score=78,
                    y_range=btn_area_y,
                    x_range=btn_area_x,
                )
                has_progress = any(
                    re.search(r"\d+\s*%", bl.text)
                    for bl in filter_lines(lines, y_range=btn_area_y, x_range=btn_area_x)
                )
                if action_btn:
                    await asyncio.to_thread(click_at, action_btn[1].cx, action_btn[1].cy)
                elif has_progress:
                    # Started cards ("XX% complete") have no button; click the card title directly.
                    await asyncio.to_thread(click_at, ln.cx, ln.cy)
                else:
                    start_btn = find_blue_button(
                        img,
                        bbox[0],
                        bbox[1],
                        lines,
                        ["Let's Start", "Resume"],
                        y_range=btn_area_y,
                        x_range=btn_area_x,
                    )
                    if start_btn:
                        await asyncio.to_thread(click_at, start_btn[0], start_btn[1])
                    else:
                        await asyncio.to_thread(click_at, ln.cx, ln.cy)

                await self.browser.wait_for_page_load(
                    timeout=45.0,
                    max_spinner_timeout=240.0,
                    http_spinner_timeout=300.0,
                    reload_after=150.0,
                    min_wait=1.0,
                    label=f"Module {module_num}",
                    ready_check=lambda _img, obbox, olines: self._is_on_module_page(module_num, obbox, olines),
                )
                aimg, abbox, alines = await self.browser.capture_and_ocr()
                if await self.recover_if_session_locked(alines, reopen_course=True):
                    continue
                if self._is_on_module_page(module_num, abbox, alines):
                    return True
                # If we left Course Overview, allow slow SPA header/cards a brief settle before scrolling/failing
                if not find_any_text(alines, ["Let's Start"], min_score=80, x_range=main_x_range):
                    await asyncio.sleep(1.5)
                    aimg, abbox, alines = await self.browser.capture_and_ocr()
                    if self._is_on_module_page(module_num, abbox, alines):
                        return True
                # Tall module banners may push activity cards slightly below initial viewport
                await self.browser.scroll_down(notches=4)
                simg, sbbox, slines = await self.browser.capture_and_ocr()
                if self._is_on_module_page(module_num, sbbox, slines):
                    return True
                self.browser.save_image(aimg, f"os_module_{module_num}_verify_fail")
                self._dash_warn(f"Verification check: clicked card did not open Module {module_num} — retrying")
                await self.browser.go_back(wait_seconds=1.2)
                continue
            await self.browser.scroll_down(notches=6)

        if await self._try_open_module_from_sidebar(module_num):
            return True

        self.browser.save_image(img, f"os_module_{module_num}_not_found")
        return False

    async def _try_open_module_from_sidebar(self, module_num: int) -> bool:
        """Backup route: click '#Module <module_num>' directly in the left Course Menu sidebar."""
        await self.browser.scroll_to_top()
        _, bbox, lines = await self.browser.capture_and_ocr()
        main_x = self._main_content_x_range(bbox, lines)
        if main_x[0] <= bbox[0] + 50:
            return False
        side_lines = self._filter_module_card_lines(
            filter_lines(lines, y_range=(bbox[1] + 90, bbox[3] - 4), x_range=(bbox[0], main_x[0]))
        )
        side_hit = find_any_text(
            side_lines,
            [f"#Module {module_num}", f"Module {module_num} :", f"Module {module_num}"],
            min_score=82,
        )
        if not side_hit:
            return False
        await asyncio.to_thread(click_at, side_hit[1].cx, side_hit[1].cy)
        await self.browser.wait_for_page_load(
            timeout=45.0,
            max_spinner_timeout=240.0,
            http_spinner_timeout=300.0,
            reload_after=150.0,
            min_wait=1.0,
            label=f"Module {module_num}",
            ready_check=lambda _img, obbox, olines: self._is_on_module_page(module_num, obbox, olines),
        )
        _, abbox, alines = await self.browser.capture_and_ocr()
        return self._is_on_module_page(module_num, abbox, alines)

    async def _scan_module_cards(self, module_num: int) -> List[SidebarItem]:
        """Scroll through a module card page and parse topics, quizzes, assessments, feedback."""
        await self.browser.scroll_to_top()
        seen_keys = set()
        items: List[SidebarItem] = []

        last_sig = ""
        for _ in range(16):
            img, bbox, lines = await self.browser.capture_and_ocr()
            if await self.recover_if_session_locked(lines, reopen_course=True):
                break
            main_x = self._main_content_x_range(bbox, lines)
            # Cut off top header nav, left Course Menu sidebar, and bottom footer
            footer = find_text(lines, "Important Links", min_score=82)
            y_max = (footer.y - 15) if footer else (bbox[3] - 30)
            y_min = bbox[1] + 95

            body_lines = sorted(
                filter_lines(lines, y_range=(y_min, y_max), x_range=main_x),
                key=lambda l: (l.y // 35, l.x),
            )
            sig = "|".join(l.text for l in body_lines[:8] + body_lines[-4:])
            if sig == last_sig:
                break
            last_sig = sig

            for ln in body_lines:
                txt = normalize_ocr_dotted_numbers(ln.text.strip())
                if not self._looks_like_module_item(txt):
                    continue
                qnum = parse_quiz_number(txt)
                itype = Explorer._classify_type(txt)
                dedup_key = (itype, qnum or txt.lower()[:35])
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                # Check completion badge (bottom-left of card, often left of centered title)
                badge_box = (
                    max(bbox[0], ln.x - 160),
                    ln.bottom,
                    min(bbox[2], ln.right + 60),
                    min(bbox[3], ln.bottom + 125),
                )
                done = has_green_done_badge(img, bbox[0], bbox[1], badge_box, body_lines)

                items.append(
                    SidebarItem(
                        text=txt,
                        item_type=itype,
                        quiz_number=qnum,
                        is_completed=done,
                        url=None,
                        module_name=f"Module {module_num}",
                        module_number=module_num,
                    )
                )

            if footer:
                break
            await self.browser.scroll_down(notches=4)

        if not items:
            self.browser.save_image(img, f"os_module_{module_num}_empty")
        logger.info(f"Visual scan: Module {module_num} -> {len(items)} items")
        return items

    @staticmethod
    def _looks_like_module_item(text: str) -> bool:
        t = normalize_ocr_dotted_numbers(text.strip())
        if len(t) < 4:
            return False
        low = t.lower()
        if low in {"done", "to do", "todo", "done v", "todo v", "resume", "let's start", "collapse"}:
            return False
        if re.match(r"^(?:quiz\s*:?\s*)?\d+\.\d+\.\d+", low):
            return True
        if is_quiz_item(t):
            return True
        if "module assessment" in low or re.search(r"module\s+\d+\s+feedback", low):
            return True
        return False

    # ─── Card Navigation ────────────────────────────────────

    def _verify_opened_item_page(
        self,
        item: dict,
        module_num: int,
        abbox: Tuple[int, int, int, int],
        alines: List[OcrLine],
        aimg=None,
    ) -> Tuple[bool, Optional[str]]:
        """
        Verify that an opened card/tab rendered real activity/quiz content (not a load error,
        session lock, wrong module grid, or mismatched topic vs quiz type).
        """
        if detect_session_lock_error(alines):
            return False, "session_lock"
        load_err = detect_page_load_error(alines, image=aimg)
        if load_err:
            return False, f"page_load_error: {load_err}"

        target_num = item.get("quiz_number") or ""
        target_text = item.get("text", "")
        target_type = item.get("item_type", "")

        amain = self._main_content_x_range(abbox, alines)
        on_wrong_grid = self._is_on_module_page(module_num, abbox, alines)
        if on_wrong_grid:
            return False, "still_on_module_page"

        is_quiz_page = bool(
            find_any_text(
                alines,
                ["Attempt quiz", "Continue your attempt", "Re-attempt", "Summary of attempt", "Question 1"],
                min_score=82,
                x_range=amain,
            )
        )
        is_topic_page = bool(
            find_any_text(alines, ["Mark as done", "Done: View"], min_score=84, x_range=amain)
        )
        if (target_type == "quiz" and is_topic_page and not is_quiz_page) or (
            target_type == "topic" and is_quiz_page
        ):
            return False, f"wrong_item_type ({target_type})"

        activity_cues = [
            "Mark as done",
            "Done",
            "Previous Activity",
            "Next Activity",
            "Attempt quiz",
            "Continue your attempt",
            "Re-attempt",
            "Summary of attempt",
            "Question 1",
        ]
        in_activity = bool(find_any_text(alines, activity_cues, min_score=82, x_range=amain))
        title_hit = bool(
            (
                target_num
                and any(
                    re.search(rf"(?<!\d){re.escape(target_num)}(?!\d)", normalize_ocr_dotted_numbers(l.text))
                    for l in filter_lines(alines, y_range=(abbox[1] + 60, abbox[1] + 550), x_range=amain)
                )
            )
            or find_text(alines, target_text, min_score=74, y_range=(abbox[1] + 60, abbox[1] + 550), x_range=amain)
        )
        if in_activity or title_hit:
            return True, None
        return False, "missing_expected_content"

    async def _locate_card_in_safe_band(
        self,
        target_type: str,
        target_num: str,
        target_text: str,
    ) -> Optional[OcrLine]:
        """Scroll Module page cleanly until card is visible in a safe clickable Y band."""
        await self.browser.scroll_to_top()
        last_sig = ""
        for _ in range(16):
            _, bbox, lines = await self.browser.capture_and_ocr()
            if await self.recover_if_session_locked(lines, reopen_course=True):
                return None
            main_x = self._main_content_x_range(bbox, lines)
            footer = find_text(lines, "Important Links", min_score=82)
            y_max = (footer.y - 10) if footer else (bbox[3] - 25)
            body = filter_lines(lines, y_range=(bbox[1] + 95, y_max), x_range=main_x)
            sig = "|".join(l.text for l in body[:8])

            best_ln = self._match_card_line(body, target_type, target_num, target_text)
            if best_ln:
                if best_ln.y < bbox[1] + 125:
                    await self.browser.scroll_up(notches=2)
                    _, bbox, lines = await self.browser.capture_and_ocr()
                    main_x = self._main_content_x_range(bbox, lines)
                    best_ln = self._match_card_line(
                        filter_lines(lines, y_range=(bbox[1] + 95, bbox[3] - 25), x_range=main_x),
                        target_type, target_num, target_text,
                    ) or best_ln
                elif best_ln.bottom > bbox[3] - 90:
                    await self.browser.scroll_down(notches=2)
                    _, bbox, lines = await self.browser.capture_and_ocr()
                    main_x = self._main_content_x_range(bbox, lines)
                    best_ln = self._match_card_line(
                        filter_lines(lines, y_range=(bbox[1] + 95, bbox[3] - 25), x_range=main_x),
                        target_type, target_num, target_text,
                    ) or best_ln
                return best_ln

            if footer or sig == last_sig:
                break
            last_sig = sig
            await self.browser.scroll_down(notches=4)
        return None

    async def open_item(self, item: dict, module_num: int, max_retries: int = 2) -> bool:
        """Open a module item from the Main Tab, verifying page load and retrying on failure."""
        target_num = item.get("quiz_number") or ""
        target_text = item.get("text", "")
        target_type = item.get("item_type", "")
        if max_retries == 2 and getattr(getattr(self, "config", None), "get", lambda *a: False)("night.enabled", False):
            max_retries = 4

        for attempt in range(max_retries):
            if not await self.open_module_page(module_num):
                return False

            best_ln = await self._locate_card_in_safe_band(target_type, target_num, target_text)
            if not best_ln:
                logger.warning(f"Could not find card visually: {target_num} {target_text[:40]}")
                return False

            await asyncio.to_thread(click_at, best_ln.cx, best_ln.cy)
            matched, err = await self._wait_for_item_page_ready(
                module_num,
                [item],
                reload_after=75.0,
                label=f"{target_type} {target_num or target_text[:25]}",
                reject_module_page=True,
            )
            if err == "session_lock":
                await self.recover_if_session_locked(reopen_course=True)
                continue
            if matched is not None:
                return True

            self._dash_warn(
                f"Load/verification failed ({err}) for {target_num or target_text[:28]} "
                f"(attempt {attempt + 1}/{max_retries}) — returning to Main Tab"
            )
            if err != "still_on_module_page":
                await self.browser.go_back(wait_seconds=1.2)
            await asyncio.sleep(1.5)

        return False

    # ─── Multi-Tab Learning Content Batching ────────────────

    async def _ctrl_click_topic_batch(
        self,
        batch_items: List[dict],
        module_num: int,
        on_state=None,
        inline_fn=None,
    ) -> List[dict]:
        """
        From Tab 1 (Main Module page), scroll once and Ctrl+Click up to N items
        (topics or quizzes) into background tabs with gentle stagger. Detects automatically
        if card links force same-tab JS navigation and handles inline cleanly.
        """
        await self.browser.switch_to_tab(1)
        if not await self.open_module_page(module_num):
            return []

        remaining = list(batch_items)
        opened: List[dict] = []
        await self.browser.scroll_to_top()
        last_sig = ""

        for _ in range(16):
            if not remaining:
                break
            _, bbox, lines = await self.browser.capture_and_ocr()
            if await self.recover_if_session_locked(lines, reopen_course=True):
                return opened

            main_x = self._main_content_x_range(bbox, lines)
            footer = find_text(lines, "Important Links", min_score=82)
            y_max = (footer.y - 10) if footer else (bbox[3] - 25)
            body = filter_lines(lines, y_range=(bbox[1] + 95, y_max), x_range=main_x)
            sig = "|".join(l.text for l in body[:8])

            found_here: List[Tuple[dict, OcrLine]] = []
            for item in remaining:
                ln = self._match_card_line(
                    body,
                    item.get("item_type", "topic"),
                    item.get("quiz_number") or "",
                    item.get("text", ""),
                )
                if ln and (bbox[1] + 115) <= ln.cy <= (y_max - 20):
                    found_here.append((item, ln))

            for item, ln in found_here:
                remaining.remove(item)
                await asyncio.to_thread(ctrl_click_at, ln.cx, ln.cy)
                await asyncio.sleep(0.95)

                # Probe on first Ctrl+Click whether AMIGO cards actually open new tabs
                if getattr(self, "_multi_tab_supported", None) is None:
                    cimg, cbbox, clines = await self.browser.capture_and_ocr()
                    if not self._is_on_module_page(module_num, cbbox, clines):
                        self._multi_tab_supported = False
                        self._dash_warn(
                            "Card uses same-tab navigation instead of <a> new tab — completing inline"
                        )
                        ok, _ = self._verify_opened_item_page(item, module_num, cbbox, clines, cimg)
                        if ok:
                            if inline_fn is not None:
                                payload, done = await inline_fn(item)
                            else:
                                payload, done = await self.read_and_complete_topic(
                                    item.get("quiz_number") or "?", item.get("text", ""), module_num
                                )
                            self._inline_topic_results.append((item, payload, done))
                            if on_state:
                                on_state(item, "done" if done else "failed")
                        await self.browser.go_back(wait_seconds=1.2)
                        return opened
                    self._multi_tab_supported = True

                opened.append(item)

            if footer or sig == last_sig:
                break
            last_sig = sig
            await self.browser.scroll_down(notches=4)

        return opened

    async def _wait_for_item_page_ready(
        self,
        module_num: int,
        candidate_items: List[dict],
        *,
        reload_after: Optional[float],
        label: str,
        reject_module_page: bool = False,
    ) -> Tuple[Optional[dict], Optional[str]]:
        """
        Wait up to topic_load_max_wait (default 5 min) for an opened page/tab to finish
        loading content. Exits immediately only on explicit on-screen errors, session
        lock, wrong item type, or missing tab — never closing early on blank loading screens.
        """
        max_wait = float(getattr(self, "topic_load_max_wait", self.TOPIC_LOAD_MAX_WAIT_SECONDS))
        if (
            "topic_load_max_wait" not in getattr(self, "__dict__", {})
            and getattr(getattr(self, "config", None), "get", lambda *a: False)("night.enabled", False)
        ):
            max_wait = max(max_wait, 420.0)
        poll_wait = float(getattr(self, "topic_load_poll_interval", self.TOPIC_LOAD_POLL_INTERVAL))
        start_t = time.time()
        last_log_t = start_t
        last_err: Optional[str] = None

        while True:
            rem = max(0.0, max_wait - (time.time() - start_t))
            await self.browser.wait_for_page_load(
                timeout=min(45.0, max(1.0, rem)),
                max_spinner_timeout=min(max(1.0, rem), max_wait),
                http_spinner_timeout=min(max(1.0, rem), max_wait),
                reload_after=reload_after,
                min_wait=min(0.8, max(0.01, poll_wait)),
                label=label,
            )
            img, bbox, lines = await self.browser.capture_and_ocr()

            if detect_session_lock_error(lines):
                return None, "session_lock"
            if self._is_on_module_page(module_num, bbox, lines):
                return None, "still_on_module_page" if reject_module_page else "no_tab"

            explicit_err = detect_page_load_error(lines, image=img, allow_blank=True)
            if explicit_err:
                return None, f"page_load_error: {explicit_err}"

            matched: Optional[dict] = None
            if len(candidate_items) == 1:
                matched = candidate_items[0]
            else:
                main_x = self._main_content_x_range(bbox, lines)
                top_lines = filter_lines(lines, y_range=(bbox[1] + 55, bbox[1] + 560), x_range=main_x)
                joined_top = normalize_ocr_dotted_numbers(" ".join(l.text for l in top_lines))
                for cand in candidate_items:
                    qnum = cand.get("quiz_number") or ""
                    if qnum and re.search(rf"(?<!\d){re.escape(qnum)}(?!\d)", joined_top):
                        matched = cand
                        break
                if matched is None:
                    for cand in candidate_items:
                        if find_text(top_lines, cand.get("text", ""), min_score=76):
                            matched = cand
                            break

            probe_item = matched or candidate_items[0]
            ok, err = self._verify_opened_item_page(probe_item, module_num, bbox, lines, img)
            if ok:
                return probe_item, None

            last_err = err
            if err and err.startswith("wrong_item_type"):
                return None, err

            elapsed = time.time() - start_t
            if elapsed >= max_wait:
                return None, last_err or "page_load_error: timed out waiting for content"

            if time.time() - last_log_t >= 20.0:
                last_log_t = time.time()
                logger.info(
                    f"⏳ {label} still loading/blank ({elapsed:.0f}s/{max_wait:.0f}s, {last_err}) — waiting..."
                )
            await asyncio.sleep(min(poll_wait, max(0.01, max_wait - elapsed)))

    async def _inspect_topic_tab(
        self, module_num: int, remaining_items: List[dict]
    ) -> Tuple[Optional[dict], Optional[str]]:
        """
        Inspect the active background topic tab (Tab 2) without reloading it.
        Waits up to 5 min for blank/loading pages before concluding failure.
        """
        return await self._wait_for_item_page_ready(
            module_num,
            remaining_items,
            reload_after=None,
            label="topic tab",
            reject_module_page=False,
        )

    async def _run_multi_tab_batches(
        self,
        items: List[dict],
        module_num: int,
        batch_size: int = 5,
        on_state=None,
        process_fn=None,
        item_label: str = "Topic",
        retry_on_process_failure: bool = False,
    ) -> Tuple[List[Tuple[dict, Any, bool]], List[dict]]:
        """Execute one Ctrl+Click multi-tab pass over items, returning (completed, failed)."""
        results: List[Tuple[dict, Any, bool]] = []
        failed_items: List[dict] = []

        for start in range(0, len(items), max(1, batch_size)):
            batch = items[start:start + max(1, batch_size)]

            if getattr(self, "_multi_tab_supported", None) is False:
                failed_items.extend(batch)
                continue

            for it in batch:
                if on_state:
                    on_state(it, "current")

            if process_fn is not None:
                opened = await self._ctrl_click_topic_batch(
                    batch, module_num, on_state=on_state, inline_fn=process_fn
                )
            else:
                opened = await self._ctrl_click_topic_batch(batch, module_num, on_state=on_state)

            if self._inline_topic_results:
                results.extend(self._inline_topic_results)
                self._inline_topic_results.clear()

            if getattr(self, "_multi_tab_supported", None) is False:
                handled_nums = {r[0].get("quiz_number") for r in results}
                failed_items.extend(
                    it for it in batch if it not in opened and it.get("quiz_number") not in handled_nums
                )
                continue

            for it in batch:
                if it not in opened:
                    failed_items.append(it)

            if not opened:
                continue

            await asyncio.sleep(1.2)
            remaining = list(opened)
            while remaining:
                await self.browser.switch_to_tab(2)
                matched, err = await self._inspect_topic_tab(module_num, remaining)

                if err == "no_tab":
                    failed_items.extend(remaining)
                    break

                if err == "session_lock":
                    await self.recover_if_session_locked(reopen_course=True)
                    failed_items.extend(remaining)
                    break

                if err or matched is None:
                    failed_item = remaining.pop(0)
                    qnum = failed_item.get("quiz_number") or failed_item.get("text", "")[:25]
                    self._dash_warn(
                        f"⚠ {item_label} {qnum} tab failed ({err}) — closing tab and queueing retry from Main Tab"
                    )
                    # Close failed tab via Ctrl+W (NEVER reload inside failed tab), return to Main Tab
                    await self.browser.close_current_tab()
                    await self.browser.switch_to_tab(1)
                    failed_items.append(failed_item)
                    continue

                if matched in remaining:
                    remaining.remove(matched)
                else:
                    remaining.pop(0)

                qnum = matched.get("quiz_number") or "?"
                text = matched.get("text", "")
                if on_state:
                    on_state(matched, "current")
                if process_fn is not None:
                    payload, ok = await process_fn(matched)
                else:
                    payload, ok = await self.read_and_complete_topic(qnum, text, module_num)

                if ok or not retry_on_process_failure:
                    results.append((matched, payload, ok))
                    if on_state:
                        on_state(matched, "done" if ok else "failed")
                else:
                    failed_items.append(matched)
                await self.browser.close_current_tab()

            await self.browser.switch_to_tab(1)

        return results, failed_items

    async def _run_multi_tab_workflow(
        self,
        items: List[dict],
        module_num: int,
        process_fn=None,
        batch_size: int = 5,
        retry_batch_size: int = 3,
        item_label: str = "Topic",
        on_state=None,
        retry_on_process_failure: bool = False,
    ) -> List[Tuple[dict, Any, bool]]:
        """
        Unified 5 -> 3 -> 1 multi-tab runner:
        Pass 1 opens batch_size (5) tabs; Pass 2 retries failed items in retry_batch_size (3)
        tabs; Pass 3 falls back to one-by-one Main Tab opening for stubborn items.
        """
        self._inline_topic_results = []

        # Pass 1: Initial multi-tab batch (5 tabs at once)
        results, retry_items = await self._run_multi_tab_batches(
            items,
            module_num,
            batch_size=batch_size,
            on_state=on_state,
            process_fn=process_fn,
            item_label=item_label,
            retry_on_process_failure=retry_on_process_failure,
        )

        # Pass 2: Retry failed items in smaller batch (skip if Pass 1 was already 1-by-1)
        if retry_items and batch_size > 1 and getattr(self, "_multi_tab_supported", None) is not False:
            self._dash_warn(
                f"↻ Retrying {len(retry_items)} failed {item_label.lower()}(s) in batches of {retry_batch_size} via Ctrl+Click..."
            )
            retry_results, retry_items = await self._run_multi_tab_batches(
                retry_items,
                module_num,
                batch_size=retry_batch_size,
                on_state=on_state,
                process_fn=process_fn,
                item_label=item_label,
                retry_on_process_failure=retry_on_process_failure,
            )
            results.extend(retry_results)

        # Pass 3: Final one-by-one fallback from Main Tab only for stubborn remaining items
        if retry_items:
            await self.browser.switch_to_tab(1)
            await self.open_module_page(module_num)
            for item in retry_items:
                qnum = item.get("quiz_number") or "?"
                text = item.get("text", "")
                if on_state:
                    on_state(item, "current")
                if await self.open_item(item, module_num):
                    if process_fn is not None:
                        payload, ok = await process_fn(item)
                    else:
                        payload, ok = await self.read_and_complete_topic(qnum, text, module_num)
                    results.append((item, payload, ok))
                    if on_state:
                        on_state(item, "done" if ok else "failed")
                    await self.browser.go_back(wait_seconds=1.2)
                else:
                    if retry_on_process_failure:
                        results.append((item, None, False))
                    if on_state:
                        on_state(item, "failed")
                    self._dash_warn(f"✗ {item_label} {qnum} failed even after Main Tab retry")

        return results

    async def open_topics_multi_tab(
        self,
        topic_items: List[dict],
        module_num: int,
        batch_size: int = 5,
        retry_batch_size: int = 3,
        on_state=None,
    ) -> List[Tuple[dict, str, bool]]:
        """Open learning topics in batches (5 -> 3 -> 1) via Ctrl+Click multi-tab flow."""
        return await self._run_multi_tab_workflow(
            topic_items,
            module_num,
            process_fn=None,
            batch_size=batch_size,
            retry_batch_size=retry_batch_size,
            item_label="Topic",
            on_state=on_state,
            retry_on_process_failure=False,
        )

    async def _run_staged_quiz_pass(
        self,
        quiz_items: List[dict],
        module_num: int,
        batch_size: int,
        batch_runner_fn,
        on_state=None,
    ) -> Tuple[List[Tuple[dict, Any, bool]], List[dict]]:
        """
        Open N quiz tabs at once (Ctrl+Click), start Attempt on all N loaded tabs,
        then delegate Stages 3-6 (scrape->Gemini->mark->submit->grade->close) to batch_runner_fn.
        """
        results: List[Tuple[dict, Any, bool]] = []
        failed_items: List[dict] = []

        for start in range(0, len(quiz_items), max(1, batch_size)):
            batch = quiz_items[start:start + max(1, batch_size)]

            if getattr(self, "_multi_tab_supported", None) is False:
                failed_items.extend(batch)
                continue

            for it in batch:
                if on_state:
                    on_state(it, "current")

            opened = await self._ctrl_click_topic_batch(batch, module_num, on_state=on_state)

            inline_res = getattr(self, "_inline_topic_results", None)
            if inline_res:
                results.extend(inline_res)
                inline_res.clear()

            if getattr(self, "_multi_tab_supported", None) is False:
                handled_nums = {r[0].get("quiz_number") for r in results}
                failed_items.extend(
                    it for it in batch if it not in opened and it.get("quiz_number") not in handled_nums
                )
                continue

            for it in batch:
                if it not in opened:
                    failed_items.append(it)

            if not opened:
                continue

            # Stage 2: Verify each opened tab loaded and start Attempt across all tabs immediately
            await asyncio.sleep(1.2)
            remaining = list(opened)
            tab_sessions: List[dict] = []
            tab_pos = 2

            try:
                while remaining:
                    await self.browser.switch_to_tab(tab_pos)
                    matched, err = await self._inspect_topic_tab(module_num, remaining)

                    if err == "no_tab":
                        failed_items.extend(remaining)
                        break

                    if err == "session_lock":
                        await self.recover_if_session_locked(reopen_course=True)
                        failed_items.extend(remaining)
                        break

                    if err or matched is None:
                        failed_item = remaining.pop(0)
                        qnum = failed_item.get("quiz_number") or failed_item.get("text", "")[:25]
                        self._dash_warn(
                            f"⚠ Quiz {qnum} tab failed ({err}) — closing tab and queueing retry from Main Tab"
                        )
                        await self.browser.close_current_tab()
                        failed_items.append(failed_item)
                        continue

                    if matched in remaining:
                        remaining.remove(matched)
                    else:
                        remaining.pop(0)

                    if on_state:
                        on_state(matched, "current")
                    started = await self.click_attempt_quiz(wait_for_load=False)
                    tab_sessions.append({
                        "tab": tab_pos,
                        "item": matched,
                        "needs_start": not started,
                        "failed": False,
                        "passed": False,
                        "closed": False,
                    })
                    tab_pos += 1

                if tab_sessions:
                    await batch_runner_fn(tab_sessions)
                    for sess in tab_sessions:
                        if sess.get("passed"):
                            results.append((sess["item"], True, True))
                            if on_state:
                                on_state(sess["item"], "done")
                        else:
                            failed_items.append(sess["item"])
            finally:
                # Close any unclosed opened quiz tabs on exception or mid-batch abort so no orphan tabs leak
                for sess in reversed(tab_sessions):
                    if not sess.get("closed"):
                        try:
                            await self.browser.switch_to_tab(sess["tab"])
                            await self.browser.close_current_tab()
                            sess["closed"] = True
                        except Exception:
                            pass
                await self.browser.switch_to_tab(1)

        return results, failed_items

    async def open_quizzes_multi_tab(
        self,
        quiz_items: List[dict],
        module_num: int,
        process_fn=None,
        batch_runner_fn=None,
        batch_size: int = 5,
        retry_batch_size: int = 3,
        on_state=None,
    ) -> List[Tuple[dict, Any, bool]]:
        """Open and solve quizzes in batches (5 -> 3 -> 1) via Ctrl+Click multi-tab flow."""
        if batch_runner_fn is None:
            return await self._run_multi_tab_workflow(
                quiz_items,
                module_num,
                process_fn=process_fn,
                batch_size=batch_size,
                retry_batch_size=retry_batch_size,
                item_label="Quiz",
                on_state=on_state,
                retry_on_process_failure=True,
            )

        self._inline_topic_results = []

        # Pass 1: Staged 5-tab batch
        results, retry_items = await self._run_staged_quiz_pass(
            quiz_items, module_num, batch_size=batch_size, batch_runner_fn=batch_runner_fn, on_state=on_state
        )

        # Pass 2: Staged smaller-batch retry for failed items (skip if Pass 1 was already 1-by-1)
        if retry_items and batch_size > 1 and getattr(self, "_multi_tab_supported", None) is not False:
            self._dash_warn(
                f"↻ Retrying {len(retry_items)} failed quiz(s) in batches of {retry_batch_size} via Ctrl+Click..."
            )
            retry_res, retry_items = await self._run_staged_quiz_pass(
                retry_items,
                module_num,
                batch_size=retry_batch_size,
                batch_runner_fn=batch_runner_fn,
                on_state=on_state,
            )
            results.extend(retry_res)

        # Pass 3: One-by-one Main Tab fallback only for items that still failed
        if retry_items and process_fn is not None:
            await self.browser.switch_to_tab(1)
            await self.open_module_page(module_num)
            for item in retry_items:
                qnum = item.get("quiz_number") or "?"
                if on_state:
                    on_state(item, "current")
                if await self.open_item(item, module_num):
                    payload, ok = await process_fn(item)
                    results.append((item, payload, ok))
                    if on_state:
                        on_state(item, "done" if ok else "failed")
                    await self.browser.go_back(wait_seconds=1.2)
                else:
                    results.append((item, None, False))
                    if on_state:
                        on_state(item, "failed")
                    self._dash_warn(f"✗ Quiz {qnum} failed even after Main Tab retry")

        return results

    @staticmethod
    def _match_card_line(
        lines: List[OcrLine], item_type: str, target_num: str, target_text: str
    ) -> Optional[OcrLine]:
        candidates = []
        filtered = []
        clean_target = re.sub(r"^(?:quiz\s*:?\s*)?(?:\d+\.\d+\.\d+\s*)?", "", target_text, flags=re.I).strip().lower()
        for ln in lines:
            norm_txt = normalize_ocr_dotted_numbers(ln.text)
            low = norm_txt.lower().strip()
            looks_quiz = bool(re.search(r"\bquiz\b", low[:14]))
            if item_type == "quiz" and not looks_quiz:
                continue
            if item_type == "topic" and looks_quiz:
                continue
            if target_num and re.search(rf"(?<!\d){re.escape(target_num)}(?!\d)", norm_txt):
                score = fuzz.partial_ratio(clean_target, low) if clean_target else 100
                if not clean_target or len(clean_target) < 5 or score >= 50:
                    candidates.append((score, ln))
            filtered.append(ln)
        if candidates:
            candidates.sort(key=lambda pair: pair[0], reverse=True)
            return candidates[0][1]
        return find_text(filtered, target_text, min_score=80)

    # ─── Quiz Start / Attempt Button ────────────────────────

    async def click_attempt_quiz(self, wait_for_load: bool = True) -> bool:
        """Click 'Continue your attempt', 'Attempt quiz', or 'Re-attempt quiz' visually."""
        priorities = [
            "Continue your attempt",
            "Continue the last attempt",
            "Attempt quiz now",
            "Attempt quiz",
            "Re-attempt quiz",
            "Re-attempt",
        ]
        scroll_tries = 4 if wait_for_load else 1
        for s_idx in range(scroll_tries):
            img, bbox, lines = await self.browser.capture_and_ocr()
            main_x = self._main_content_x_range(bbox, lines)
            y_band = (bbox[1] + 90, bbox[3] - 30)
            if not any(find_text(lines, lbl, min_score=82, y_range=y_band, x_range=main_x) for lbl in priorities):
                fin_rev = find_text(lines, "Finish review", min_score=82, y_range=y_band, x_range=main_x)
                if fin_rev:
                    await asyncio.to_thread(click_at, fin_rev.cx, fin_rev.cy)
                    await self.browser.wait_for_page_load(min_wait=1.0)
                    img, bbox, lines = await self.browser.capture_and_ocr()
                    main_x = self._main_content_x_range(bbox, lines)
                    y_band = (bbox[1] + 90, bbox[3] - 30)
            for label in priorities:
                hit = find_text(lines, label, min_score=82, y_range=y_band, x_range=main_x)
                if hit:
                    await asyncio.to_thread(click_at, hit.cx, hit.cy)
                    if wait_for_load:
                        await self.browser.wait_for_page_load(min_wait=1.0)
                    else:
                        await asyncio.sleep(0.9)
                    await self._confirm_start_attempt_if_modal(wait_for_load=wait_for_load)
                    return True

            btn_xy = find_blue_button(img, bbox[0], bbox[1], lines, priorities, y_range=y_band, x_range=main_x)
            if btn_xy:
                await asyncio.to_thread(click_at, btn_xy[0], btn_xy[1])
                if wait_for_load:
                    await self.browser.wait_for_page_load(min_wait=1.0)
                else:
                    await asyncio.sleep(0.9)
                await self._confirm_start_attempt_if_modal(wait_for_load=wait_for_load)
                return True

            if s_idx + 1 < scroll_tries:
                await self.browser.scroll_down(notches=5)

        return False

    async def _confirm_start_attempt_if_modal(self, wait_for_load: bool = True):
        _, bbox, lines = await self.browser.capture_and_ocr()
        start_hit = find_any_text(
            lines, ["Start attempt", "Begin attempt"], min_score=82, y_range=(bbox[1] + 60, bbox[3] - 60)
        )
        if start_hit:
            await asyncio.to_thread(click_at, start_hit[1].cx, start_hit[1].cy)
            if wait_for_load:
                await self.browser.wait_for_page_load(min_wait=1.0)
            else:
                await asyncio.sleep(0.5)

    # ─── Learning Content Reading + Completion ──────────────

    async def read_and_complete_topic(
        self, item_num: str, item_text: str, module_num: int
    ) -> Tuple[str, bool]:
        """Scroll through a topic page, extract clean study text via OCR, and click Mark as done."""
        await self.browser.scroll_to_top()
        collected_lines: List[str] = []
        seen_recent = set()
        marked_done = False

        for _ in range(10):
            img, bbox, lines = await self.browser.capture_and_ocr()
            footer = find_any_text(lines, ["Important Links", "Previous Activity", "Next Activity"], min_score=82)
            y_max = (footer[1].y - 10) if footer else (bbox[3] - 25)
            body = filter_lines(lines, y_range=(bbox[1] + 100, y_max))

            for ln in body:
                t = ln.text.strip()
                if t and t not in seen_recent:
                    collected_lines.append(t)
                    seen_recent.add(t)

            if not marked_done:
                if find_any_text(body, ["Done: View", "Done"], min_score=88):
                    marked_done = True
                else:
                    mark_btn = find_text(body, "Mark as done", min_score=82)
                    if mark_btn:
                        await asyncio.to_thread(click_at, mark_btn.cx, mark_btn.cy)
                        await self.browser.wait_for_page_load(min_wait=0.8, reload_after=None, label="mark as done")
                        marked_done = True

            if footer:
                break
            await self.browser.scroll_down(notches=4)

        cleaned = self.content_cleaner._clean_text("\n".join(collected_lines))
        if cleaned and len(cleaned) > 20:
            self.content_cleaner._append_to_file(module_num, item_num, item_text, cleaned)

        if not marked_done:
            logger.warning(f"Topic {item_num} ('{item_text[:40]}') could not verify 'Mark as done'")
        return cleaned, marked_done

    # ─── 3-Phase Summary, Modal, and Grade ──────────────────

    async def is_summary_page(self) -> bool:
        _, _, lines = await self.browser.capture_and_ocr()
        return bool(find_text(lines, "Summary of attempt", min_score=82))

    async def check_summary_page(self) -> dict:
        """Read all summary table rows (scrolling if needed) for 'Not yet answered'."""
        await self.browser.scroll_to_top()
        unanswered: List[int] = []
        has_unanswered_row = False
        for s_idx in range(4):
            _, bbox, lines = await self.browser.capture_and_ocr(
                label="os_summary_page" if s_idx == 0 else None
            )
            main_x = self._main_content_x_range(bbox, lines)
            sum_hdr = find_text(lines, "Summary of attempt", min_score=80, x_range=main_x)
            q_hdr = find_text(lines, "Question", min_score=85, x_range=main_x)
            table_x_min = max(
                main_x[0],
                (sum_hdr.x - 40) if sum_hdr else 0,
                (q_hdr.x - 30) if q_hdr else 0,
            )
            for ln in filter_lines(lines, y_range=(bbox[1] + 120, bbox[3] - 40), x_range=(table_x_min, main_x[1])):
                low = ln.text.lower()
                if "not yet answered" in low or "no answer" in low:
                    if ln.x > table_x_min + int((main_x[1] - table_x_min) * 0.25):
                        has_unanswered_row = True
                    row_left = filter_lines(
                        lines,
                        y_range=(ln.y - 15, ln.bottom + 15),
                        x_range=(table_x_min, ln.x - 10),
                    )
                    for rl in row_left:
                        m = re.search(r"\b(\d+)\b", rl.text)
                        if m:
                            qn = int(m.group(1))
                            if qn not in unanswered:
                                unanswered.append(qn)
                            break
            if find_text(lines, "Submit all and finish", min_score=80):
                break
            await self.browser.scroll_down(notches=4)
        return {
            "all_answered": len(unanswered) == 0 and not has_unanswered_row,
            "unanswered_count": len(unanswered) or (1 if has_unanswered_row else 0),
            "unanswered_numbers": unanswered,
        }

    async def click_return_to_attempt(self) -> bool:
        _, bbox, lines = await self.browser.capture_and_ocr()
        # Dismiss lingering confirmation modal if 'without a response' warning is still on top
        joined = " ".join(l.text.lower() for l in lines)
        if "without a response" in joined or "submit all your answers" in joined:
            modal_y = (bbox[1] + 60, bbox[1] + int((bbox[3] - bbox[1]) * 0.6))
            cancel_hit = find_text(lines, "Cancel", min_score=85, y_range=modal_y)
            if cancel_hit:
                await asyncio.to_thread(click_at, cancel_hit.cx, cancel_hit.cy)
                await asyncio.sleep(0.8)
                _, bbox, lines = await self.browser.capture_and_ocr()
        hit = find_text(lines, "Return to attempt", min_score=80)
        if hit:
            await asyncio.to_thread(click_at, hit.cx, hit.cy)
            await self.browser.wait_for_page_load(min_wait=1.0)
            return True
        return False

    async def click_submit_all(self) -> bool:
        for _ in range(3):
            img, bbox, lines = await self.browser.capture_and_ocr()
            hit = find_text(lines, "Submit all and finish", min_score=80, prefer_last=True)
            if hit:
                await asyncio.to_thread(click_at, hit.cx, hit.cy)
                await asyncio.sleep(1.5)
                return True
            btn_xy = find_blue_button(img, bbox[0], bbox[1], lines, ["Submit all and finish", "Submit all"])
            if btn_xy:
                await asyncio.to_thread(click_at, btn_xy[0], btn_xy[1])
                await asyncio.sleep(1.5)
                return True
            await self.browser.scroll_down(notches=5)
        return False

    async def handle_confirmation_modal(
        self, force_submit: bool = False, wait_for_result: bool = True
    ) -> str:
        """Inspect confirmation dialog via OCR and submit or cancel if warning."""
        await asyncio.sleep(0.8)
        img, bbox, lines = await self.browser.capture_and_ocr(label="os_confirmation_modal")
        joined = " ".join(l.text.lower() for l in lines)

        if "your attempt" in joined and ("highest grade" in joined or "review not permitted" in joined):
            return "submitted"

        modal_y_range = (bbox[1] + 60, bbox[1] + int((bbox[3] - bbox[1]) * 0.6))
        if not force_submit and ("without a response" in joined or "questions without" in joined):
            cancel_hit = find_text(lines, "Cancel", min_score=85, y_range=modal_y_range)
            if cancel_hit:
                await asyncio.to_thread(click_at, cancel_hit.cx, cancel_hit.cy)
                await asyncio.sleep(1.2)
                return "warning"

        # Confirm submit button inside top modal area
        confirm_hit = find_text(lines, "Submit all and finish", min_score=80, y_range=modal_y_range)
        if confirm_hit:
            await asyncio.to_thread(click_at, confirm_hit.cx, confirm_hit.cy)
            if wait_for_result:
                await self.browser.wait_for_page_load(min_wait=1.2)
            else:
                await asyncio.sleep(0.9)
            return "submitted"

        btn_xy = find_blue_button(img, bbox[0], bbox[1], lines, ["Submit all"], y_range=modal_y_range)
        if btn_xy:
            await asyncio.to_thread(click_at, btn_xy[0], btn_xy[1])
            if wait_for_result:
                await self.browser.wait_for_page_load(min_wait=1.2)
            else:
                await asyncio.sleep(0.9)
            return "submitted"

        return "error"

    async def extract_grade(self) -> dict:
        """Read grade percentage and marks from the results page via OCR."""
        _, _, lines = await self.browser.capture_and_ocr(label="os_results_page")
        page_text = "\n".join(l.text for l in lines)
        grade = extract_grade_percentage(page_text)
        marks = extract_marks(page_text)
        min_grade = self.config.get("quiz.min_pass_grade", 50)
        return {
            "grade_percentage": grade,
            "marks": marks,
            "passed": (grade >= min_grade) if grade is not None else False,
        }
