"""
═══════════════════════════════════════════════════════════════
  auto_login.py — Automatic Login Handler
  Detects login pages and auto-fills credentials for both
  the quiz platform (AMIGO/Moodle) and Gemini (Google).
  Handles session expiry by re-logging automatically.
═══════════════════════════════════════════════════════════════
"""

import asyncio
import logging
import yaml
from pathlib import Path
from typing import Optional

from playwright.async_api import Page

from src.utils import Config, take_screenshot, human_delay, CONFIG_DIR, PERSISTENT_DIR

logger = logging.getLogger("quiz_solver")


class AutoLogin:
    """
    Detects and handles login pages automatically.
    
    Supports:
    - AMIGO / Moodle login page (username + password + "Log in" button)
    - Google account login (for Gemini)
    - Generic Moodle login pages
    - Session expiry detection mid-run
    
    Usage:
        login = AutoLogin(config)
        # After navigating to any page:
        if await login.is_login_page(page, "quiz"):
            await login.perform_login(page, "quiz")
    """

    def __init__(self, config: Config):
        self.config = config
        self._credentials = self._load_credentials()
        self._login_attempts = {"quiz": 0, "gemini": 0}
        self._max_login_attempts = 3

    # ─── Credential Loading ─────────────────────────────────

    def _load_credentials(self) -> dict:
        """Load credentials from credentials.yaml."""
        cred_path = PERSISTENT_DIR / "config" / "credentials.yaml"
        if not cred_path.exists():
            logger.warning("credentials.yaml not found — auto-login disabled")
            return {}
        try:
            with open(cred_path, "r", encoding="utf-8") as f:
                creds = yaml.safe_load(f) or {}
            # Validate
            quiz_creds = creds.get("quiz", {})
            gemini_creds = creds.get("gemini", {})
            if quiz_creds.get("username") and quiz_creds.get("password"):
                logger.info("✓ Quiz credentials loaded")
            else:
                logger.warning("Quiz credentials empty in credentials.yaml")
            if gemini_creds.get("email") and gemini_creds.get("password"):
                logger.info("✓ Gemini credentials loaded")
            else:
                logger.info("Gemini credentials empty — will rely on saved session")
            return creds
        except Exception as e:
            logger.error(f"Failed to load credentials: {e}")
            return {}

    def has_credentials(self, account_type: str) -> bool:
        """Check if credentials are available for the given account type."""
        creds = self._credentials.get(account_type, {})
        if account_type == "quiz":
            return bool(creds.get("username") and creds.get("password"))
        elif account_type == "gemini":
            return bool(creds.get("email") and creds.get("password"))
        return False

    # ─── Login Page Detection ───────────────────────────────

    async def is_login_page(self, page: Page, account_type: str = "quiz") -> bool:
        """
        Detect if the current page is a login page.
        
        Args:
            page: The browser page to check
            account_type: "quiz" or "gemini"
            
        Returns:
            True if a login page is detected
        """
        try:
            url = page.url.lower()
            page_text = ""
            try:
                page_text = (await page.inner_text("body")).lower()
            except Exception:
                pass

            if account_type == "quiz":
                return await self._detect_quiz_login(page, url, page_text)
            elif account_type == "gemini":
                return await self._detect_gemini_login(page, url, page_text)

        except Exception as e:
            logger.debug(f"Login detection error: {e}")

        return False

    async def _detect_quiz_login(self, page: Page, url: str, page_text: str) -> bool:
        """Detect AMIGO / Moodle login page."""
        # URL-based detection — must be specifically a login URL
        login_url_patterns = [
            "login/index.php",      # Moodle login page specifically
            "/login/",              # Generic login path
            "amigo",                # AMIGO platform
            "/signin",              # Sign-in page
            "/authenticate",        # Auth page
        ]
        # NOTE: "/index.php" alone is NOT a login indicator
        # (most Moodle pages contain /index.php)
        url_match = any(pattern in url for pattern in login_url_patterns)

        # Content-based detection
        content_indicators = [
            "log in", "sign in", "welcome to amigo",
            "enter your details", "forgot your password",
        ]
        # "login" and "username" alone are too common on Moodle pages
        # so we don't count them individually
        content_match = sum(1 for ind in content_indicators if ind in page_text)

        # Element-based detection — look for login form elements
        has_username_field = False
        has_password_field = False
        has_login_button = False

        username_selectors = [
            "input[name='username']", "input[id='username']",
            "input[type='text'][name*='user']", "input[type='email']",
            "#username", "input[placeholder*='username' i]",
            "input[placeholder*='email' i]",
        ]
        for sel in username_selectors:
            try:
                el = await page.query_selector(sel)
                if el and await el.is_visible():
                    has_username_field = True
                    break
            except Exception:
                continue

        password_selectors = [
            "input[name='password']", "input[id='password']",
            "input[type='password']", "#password",
        ]
        for sel in password_selectors:
            try:
                el = await page.query_selector(sel)
                if el and await el.is_visible():
                    has_password_field = True
                    break
            except Exception:
                continue

        login_button_selectors = [
            "button[id='loginbtn']", "input[id='loginbtn']",
            "button:has-text('Log in')", "button:has-text('Login')",
            "button:has-text('Sign in')", "input[type='submit']",
            "button[type='submit']",
        ]
        for sel in login_button_selectors:
            try:
                el = await page.query_selector(sel)
                if el and await el.is_visible():
                    has_login_button = True
                    break
            except Exception:
                continue

        # Decision: STRICT — need BOTH form fields visible
        if has_username_field and has_password_field:
            logger.info("🔐 Quiz login page detected (form fields)")
            return True

        # URL-based: only if URL is specifically a login URL AND content matches
        if url_match and content_match >= 2:
            logger.info("🔐 Quiz login page detected (login URL + content)")
            return True

        return False

    async def _detect_gemini_login(self, page: Page, url: str, page_text: str) -> bool:
        """Detect if user needs to log in to Gemini/Google."""
        google_login_indicators = [
            "accounts.google.com", "signin", "sign in with google",
            "sign in to continue", "one account. all of google",
            "create account", "use your google account",
        ]

        if "accounts.google.com" in url:
            logger.info("🔐 Google sign-in page detected")
            return True

        if sum(1 for ind in google_login_indicators if ind in page_text.lower()) >= 2:
            logger.info("🔐 Google sign-in page detected (content)")
            return True

        # Check if on Gemini page but NOT logged in
        # (Gemini shows "Sign in" button and "Sign in to connect..." when not logged in)
        if "gemini.google.com" in url:
            try:
                # Wait a bit for the SPA to render the UI elements
                await page.wait_for_timeout(3000)
                
                body_text = page_text if page_text else (await page.inner_text("body")).lower()
                
                # Check for "Sign in to try tools" from the screenshot dropdown
                if "sign in to try tools" in body_text:
                    logger.info("🔐 Gemini page detected WITHOUT login (promo text visible)")
                    return True

                # JS fallback to check for any element exactly matching "Sign in"
                needs_login = await page.evaluate("""
                    () => {
                        const elements = document.querySelectorAll('a, button, span');
                        for (const el of elements) {
                            const text = el.textContent ? el.textContent.trim() : '';
                            if (text === 'Sign in' || text === 'Sign In') {
                                return true;
                            }
                        }
                        return false;
                    }
                """)
                
                if needs_login:
                    logger.info("🔐 Gemini page detected WITHOUT login (Sign in button visible)")
                    return True
            except Exception as e:
                logger.debug(f"Gemini sign-in check error: {e}")

        return False

    # ─── Auto Login Execution ───────────────────────────────

    async def perform_login(self, page: Page, account_type: str) -> bool:
        """
        Perform automatic login on the detected login page.
        
        Args:
            page: The browser page with the login form
            account_type: "quiz" or "gemini"
            
        Returns:
            True if login was successful
        """
        # Safety: prevent infinite login loops
        self._login_attempts[account_type] = self._login_attempts.get(account_type, 0) + 1
        if self._login_attempts[account_type] > self._max_login_attempts:
            logger.error(
                f"Max login attempts ({self._max_login_attempts}) reached for {account_type}. "
                "Credentials may be wrong or the page has changed."
            )
            return False

        if not self.has_credentials(account_type):
            logger.error(
                f"No credentials for {account_type} in credentials.yaml. "
                "Please fill in your credentials and try again."
            )
            return False

        logger.info(f"🔐 Attempting auto-login for {account_type}...")
        await take_screenshot(page, f"login_page_{account_type}")

        if account_type == "quiz":
            return await self._login_quiz(page)
        elif account_type == "gemini":
            return await self._login_gemini(page)

        return False

    async def _login_quiz(self, page: Page) -> bool:
        """Auto-login for AMIGO / Moodle."""
        creds = self._credentials.get("quiz", {})
        username = creds.get("username", "")
        password = creds.get("password", "")

        if not username or not password:
            logger.error("Quiz credentials are empty")
            return False

        try:
            # ── Find and fill username field ──
            username_filled = False
            username_selectors = [
                "input[name='username']", "input[id='username']",
                "#username", "input[type='text'][name*='user']",
                "input[type='email']", "input[placeholder*='username' i]",
                "input[placeholder*='email' i]",
            ]
            for sel in username_selectors:
                try:
                    field = await page.wait_for_selector(sel, timeout=3000, state="visible")
                    if field:
                        await field.click()
                        await field.fill("")  # Clear first
                        await field.fill(username)
                        username_filled = True
                        logger.debug(f"Username filled using: {sel}")
                        break
                except Exception:
                    continue

            if not username_filled:
                logger.error("Could not find username field")
                await take_screenshot(page, "login_no_username_field")
                return False

            await human_delay(0.5, 0.2)

            # ── Find and fill password field ──
            password_filled = False
            password_selectors = [
                "input[name='password']", "input[id='password']",
                "#password", "input[type='password']",
            ]
            for sel in password_selectors:
                try:
                    field = await page.wait_for_selector(sel, timeout=3000, state="visible")
                    if field:
                        await field.click()
                        await field.fill("")
                        await field.fill(password)
                        password_filled = True
                        logger.debug(f"Password filled using: {sel}")
                        break
                except Exception:
                    continue

            if not password_filled:
                logger.error("Could not find password field")
                await take_screenshot(page, "login_no_password_field")
                return False

            await human_delay(0.5, 0.2)

            # ── Click login button ──
            login_clicked = False
            login_selectors = [
                "button[id='loginbtn']", "input[id='loginbtn']",
                "button:has-text('Log in')", "button:has-text('Login')",
                "button:has-text('Sign in')", "input[type='submit']",
                "button[type='submit']", "input[value='Log in']",
                "#loginbtn",
            ]
            for sel in login_selectors:
                try:
                    btn = await page.wait_for_selector(sel, timeout=3000, state="visible")
                    if btn:
                        await btn.click()
                        login_clicked = True
                        logger.debug(f"Login button clicked: {sel}")
                        break
                except Exception:
                    continue

            if not login_clicked:
                # Fallback: press Enter
                logger.debug("No login button found, pressing Enter")
                await page.keyboard.press("Enter")

            # ── Wait for page to load after login ──
            await page.wait_for_load_state("domcontentloaded", timeout=20000)
            await human_delay(2.0, 0.5)

            # ── Verify login success ──
            # Check if we're still on the login page
            still_login = await self.is_login_page(page, "quiz")
            if still_login:
                logger.error("Login failed — still on login page. Check credentials.")
                await take_screenshot(page, "login_failed")
                
                # Check for error messages
                error_selectors = [
                    ".alert-danger", ".loginerrors", ".error",
                    "#loginerrormessage", ".login-error",
                ]
                for sel in error_selectors:
                    try:
                        err = await page.query_selector(sel)
                        if err:
                            err_text = await err.inner_text()
                            logger.error(f"Login error message: {err_text}")
                            break
                    except Exception:
                        continue
                return False

            # Reset attempt counter on success
            self._login_attempts["quiz"] = 0
            logger.info("✅ Quiz login successful!")
            await take_screenshot(page, "login_success_quiz")
            return True

        except Exception as e:
            logger.error(f"Quiz login error: {e}")
            await take_screenshot(page, "login_exception")
            return False

    async def _login_gemini(self, page: Page) -> bool:
        """
        Auto-login for Google (Gemini).
        Google's login is multi-step: email first, then password.
        """
        creds = self._credentials.get("gemini", {})
        email = creds.get("email", "")
        password = creds.get("password", "")

        if not email or not password:
            logger.warning(
                "Gemini credentials empty — cannot auto-login. "
                "Please run 'python setup.py' to manually log in."
            )
            return False

        try:
            # ── Step 0: If on Gemini page, navigate directly to Google login ──
            if "gemini.google.com" in page.url:
                logger.info("On Gemini page (not logged in) — navigating to Google login...")
                google_login_url = (
                    "https://accounts.google.com/v3/signin/identifier"
                    "?continue=https://gemini.google.com/signin"
                    "?continue%3Dhttps://gemini.google.com/app"
                    "&followup=https://gemini.google.com/signin"
                    "?continue%3Dhttps://gemini.google.com/app"
                    "&passive=1209600"
                    "&flowName=GlifWebSignIn&flowEntry=ServiceLogin"
                )
                await page.goto(google_login_url, wait_until="domcontentloaded", timeout=15000)
                await human_delay(2.0, 0.5)
                logger.info(f"Now on: {page.url}")

            # ── Step 1: Enter email ──
            email_selectors = [
                "input[type='email']", "input[name='identifier']",
                "#identifierId",
            ]
            email_filled = False
            for sel in email_selectors:
                try:
                    field = await page.wait_for_selector(sel, timeout=5000, state="visible")
                    if field:
                        await field.fill(email)
                        email_filled = True
                        break
                except Exception:
                    continue

            if not email_filled:
                logger.error("Could not find Google email field")
                return False

            # Click Next
            await human_delay(0.5, 0.2)
            next_selectors = [
                "button:has-text('Next')", "#identifierNext",
                "button[type='submit']",
            ]
            for sel in next_selectors:
                try:
                    btn = await page.wait_for_selector(sel, timeout=3000, state="visible")
                    if btn:
                        await btn.click()
                        break
                except Exception:
                    continue

            await human_delay(2.0, 0.5)

            # ── Step 2: Enter password ──
            pw_selectors = [
                "input[type='password']", "input[name='Passwd']",
                "#password input[type='password']",
            ]
            pw_filled = False
            for sel in pw_selectors:
                try:
                    field = await page.wait_for_selector(sel, timeout=8000, state="visible")
                    if field:
                        await field.fill(password)
                        pw_filled = True
                        break
                except Exception:
                    continue

            if not pw_filled:
                logger.warning("Could not find Google password field — may need 2FA or manual login")
                return False

            # Click Next
            await human_delay(0.5, 0.2)
            next_selectors2 = [
                "#passwordNext", "button:has-text('Next')",
                "button[type='submit']",
            ]
            for sel in next_selectors2:
                try:
                    btn = await page.wait_for_selector(sel, timeout=3000, state="visible")
                    if btn:
                        await btn.click()
                        break
                except Exception:
                    continue

            await page.wait_for_load_state("domcontentloaded", timeout=20000)
            await human_delay(3.0, 1.0)

            # Check if 2FA prompt appears
            page_text = (await page.inner_text("body")).lower()
            if "2-step" in page_text or "verify" in page_text or "confirm" in page_text:
                logger.warning(
                    "⚠️ Google 2FA detected! Please complete verification manually. "
                    "Run 'python setup.py' to log in with 2FA."
                )
                return False

            self._login_attempts["gemini"] = 0
            logger.info("✅ Gemini (Google) login successful!")
            return True

        except Exception as e:
            logger.error(f"Gemini login error: {e}")
            return False

    # ─── Session Check + Auto-Recovery ──────────────────────

    async def ensure_logged_in(self, page: Page, account_type: str,
                                target_url: str = None) -> bool:
        """
        Ensure the page is logged in. If on a login page, auto-login.
        If target_url is provided, navigate there after login.
        
        This is the main method called by the orchestrator.
        
        Returns:
            True if logged in (either already or after auto-login)
        """
        if await self.is_login_page(page, account_type):
            logger.info(f"Session expired for {account_type} — attempting auto-login")
            success = await self.perform_login(page, account_type)

            if success and target_url:
                # Navigate to the intended page after login
                try:
                    await page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
                    await human_delay(1.5, 0.5)

                    # Check again — some sites redirect back to login
                    if await self.is_login_page(page, account_type):
                        logger.error("Still on login page after login — session not sticking")
                        return False
                except Exception as e:
                    logger.error(f"Navigation after login failed: {e}")
                    return False

            return success

        return True  # Already logged in
