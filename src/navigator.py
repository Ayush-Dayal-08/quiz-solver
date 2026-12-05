"""
═══════════════════════════════════════════════════════════════
  navigator.py — Sidebar Navigation Engine
  Navigates between quizzes using the Moodle sidebar.
  Filters by module and quiz range, handles errors when
  clicking non-quiz items, and manages the quiz work queue.
═══════════════════════════════════════════════════════════════
"""

import logging
import re
from typing import Optional

from playwright.async_api import Page

from src.utils import (
    Config,
    take_screenshot, human_delay, is_quiz_item,
    parse_quiz_spec, matches_quiz_spec, format_quiz_spec,
)
from src.memory_manager import MemoryManager
from src.explorer import Explorer

logger = logging.getLogger("quiz_solver")


class Navigator:
    """
    Sidebar navigation engine.
    
    Builds a work queue of quizzes to solve based on:
    - Target module(s)
    - Quiz number range (start → end)
    - Completion status (skip completed with grade ≥ 50%)
    
    Provides methods to:
    - Navigate to the next quiz in the queue
    - Handle navigation errors (wrong page → back → skip)
    - Open/close the sidebar
    - Track progress through the queue
    """

    def __init__(self, config: Config, memory: MemoryManager, explorer: Explorer):
        self.config = config
        self.memory = memory
        self.explorer = explorer

        # Selectors
        self.sel_toggle = config.selector("sidebar.toggle_button")
        self.sel_drawer = config.selector("sidebar.drawer")
        self.sel_item = config.selector("sidebar.item")
        self.sel_item_text = config.selector("sidebar.item_text")
        self.sel_item_link = config.selector("sidebar.item_link")
        self.sel_attempt_button = config.selector("landing_page.attempt_button")

        # Work queue
        self._queue: list = []  # list of item dicts
        self._current_index: int = -1
        self._total: int = 0
        self.course_url: str = ""  # Set by orchestrator before navigation starts

    # ─── Queue Building ─────────────────────────────────────

    def build_queue(self, target_modules: list, quiz_selection: str = "all",
                    include_content: bool = True) -> list:
        """
        Build the work queue from the site map.
        Includes both quizzes and content/topic items.
        
        Args:
            target_modules: List of module numbers [1, 2, 3]
            quiz_selection: Flexible quiz spec string, e.g.:
                - "1.1.1-1.4.4" (range)
                - "1.2.3" (single)
                - "1.1.1-1.4.4, 1.5.3" (mix)
                - "all" (everything)
            include_content: Whether to include content/topic items
            
        Returns:
            List of item dicts (quizzes + content) that need to be completed
        """
        self._queue = []
        min_grade = self.config.get("quiz.min_pass_grade", 50)

        # Parse the quiz selection spec
        spec = parse_quiz_spec(quiz_selection)
        spec_display = format_quiz_spec(spec)

        skipped_passed = 0
        skipped_completed = 0

        for module_num in target_modules:
            module_key = f"module_{module_num}"
            module_data = self.memory.get_site_map(module_key)

            if not module_data:
                logger.warning(f"No site map data for {module_key}")
                continue

            items = module_data.get("items", [])

            for item in items:
                item_type = item.get("item_type", "unknown")
                item_num = item.get("quiz_number")

                # Feedback forms don't need quiz_number — include by module
                if item_type == "feedback" and include_content:
                    if item.get("is_completed", False):
                        logger.debug(f"Skipping feedback — already done")
                        skipped_completed += 1
                        continue
                    self._queue.append(item)
                    continue

                # Skip items without numbers (quizzes/topics need them)
                if not item_num:
                    continue

                # Check if matches the selection spec
                if not matches_quiz_spec(item_num, spec):
                    continue

                if item_type == "quiz":
                    # Skip completed quizzes with passing grade
                    if item.get("is_completed", False):
                        if self.memory.is_quiz_passed(module_num, item_num, min_grade):
                            logger.debug(f"Skipping quiz {item_num} — already passed")
                            skipped_passed += 1
                            continue
                    self._queue.append(item)

                elif item_type == "topic" and include_content:
                    # Skip already-completed content items
                    if item.get("is_completed", False):
                        logger.debug(f"Skipping content {item_num} — already completed")
                        skipped_completed += 1
                        continue
                    self._queue.append(item)

                # assessments handled separately in _process_assessments

        self._total = len(self._queue)
        self._current_index = -1

        quiz_count = sum(1 for i in self._queue if i.get("item_type") == "quiz")
        content_count = sum(1 for i in self._queue if i.get("item_type") == "topic")
        feedback_count = sum(1 for i in self._queue if i.get("item_type") == "feedback")

        skip_info = ""
        if skipped_passed:
            skip_info += f", {skipped_passed} already passed"
        if skipped_completed:
            skip_info += f", {skipped_completed} already done"

        logger.info(
            f"Work queue built: {self._total} task(s) "
            f"({quiz_count} quizzes, {content_count} content, {feedback_count} feedback"
            f"{skip_info}) "
            f"(modules: {target_modules}, selection: {spec_display})"
        )

        type_emojis = {"quiz": "📝", "topic": "📖", "feedback": "📋"}
        for i, item in enumerate(self._queue):
            itype = type_emojis.get(item.get("item_type", ""), "❓")
            logger.debug(f"  [{i+1}] {itype} {item.get('quiz_number', '-')} — {item.get('text', '?')[:50]}")

        return self._queue

    # ─── Navigation ─────────────────────────────────────────

    async def navigate_to_next_quiz(self, page: Page) -> Optional[dict]:
        """
        Navigate to the next item (quiz or content) in the work queue.
        
        CRITICAL: We must navigate back to the course page first,
        because after submitting a quiz, we're on the results page
        and sidebar clicks from there often fail silently.
        
        Returns:
            The item dict if navigation was successful, None if queue is empty.
        """
        self._current_index += 1

        if self._current_index >= self._total:
            logger.info("All items in the queue have been processed")
            return None

        item = self._queue[self._current_index]
        item_num = item.get("quiz_number", "?")
        item_text = item.get("text", "Unknown")
        item_type = item.get("item_type", "unknown")
        type_label = "quiz" if item_type == "quiz" else "content"

        logger.info(
            f"Navigating to {type_label} {self._current_index + 1}/{self._total}: "
            f"{item_num} — {item_text[:50]}"
        )

        # ── STEP 0: Go back to course page first ──
        course_url = self.course_url
        if course_url and "course/view.php" in course_url:
            current_url = page.url
            if "course/view.php" not in current_url:
                logger.debug(f"Returning to course page before navigating to {item_num}")
                try:
                    await page.goto(course_url, wait_until="domcontentloaded", timeout=20000)
                    await human_delay(1.0, 0.3)
                except Exception as e:
                    logger.warning(f"Could not return to course page: {e}")

        # Strategy 1: Use the stored URL (direct navigation — most reliable)
        url = item.get("url")
        if url:
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=20000)
                await human_delay(1.0, 0.3)

                # For content items, URL navigation is sufficient
                if item_type == "topic":
                    logger.info(f"✓ Navigated to content {item_num} via URL")
                    return item

                # For quizzes, verify we're on a quiz-related page
                if await self._is_quiz_or_landing_page(page):
                    logger.info(f"✓ Navigated to quiz {item_num} via URL")
                    return item
                else:
                    logger.warning(f"URL navigation landed on unexpected page for {item_num}")
            except Exception as e:
                logger.warning(f"URL navigation failed for {item_num}: {e}")

        # Strategy 2: Navigate via sidebar click
        success = await self._navigate_via_sidebar(page, item)
        if success:
            return item

        # Strategy 3: Try searching the page for the item link
        success = await self._navigate_via_page_search(page, item)
        if success:
            return item

        # All strategies failed
        logger.error(f"Could not navigate to {type_label} {item_num}")
        self.memory.log_error(
            "navigation_failed",
            f"Could not navigate to {type_label} {item_num}",
            recovery_action="skipped",
            context={"item": item}
        )
        return item  # Return it anyway, let the orchestrator handle the error

    async def _navigate_via_sidebar(self, page: Page, item: dict) -> bool:
        """Navigate to a quiz by clicking its sidebar item."""
        try:
            # Record the current URL BEFORE clicking — we need this to verify navigation
            url_before = page.url

            # Open sidebar
            await self._ensure_sidebar_open(page)
            await human_delay(0.5, 0.2)

            quiz_text = item.get("text", "")
            quiz_num = item.get("quiz_number", "")

            # Find the item in the sidebar by text match
            for sel in self.sel_item:
                try:
                    elements = await page.query_selector_all(sel)
                    for el in elements:
                        el_text = ""
                        for text_sel in self.sel_item_text:
                            try:
                                text_el = await el.query_selector(text_sel)
                                if text_el:
                                    el_text = await text_el.inner_text()
                                    break
                            except Exception:
                                continue
                        if not el_text:
                            el_text = await el.inner_text()

                        el_text = el_text.strip()

                        # Match by quiz number with digit boundaries so 1.1.1 cannot match 1.1.10
                        num_match = bool(
                            quiz_num and re.search(rf"(?<!\d){re.escape(quiz_num)}(?!\d)", el_text)
                        )
                        if (num_match and is_quiz_item(el_text)):
                            logger.info(f"Found sidebar match for {quiz_num}: '{el_text[:60]}'")

                            # ── Strategy A: Extract href and navigate directly ──
                            # This is more reliable than clicking sidebar JS elements
                            href = None
                            for link_sel in self.sel_item_link:
                                try:
                                    link = await el.query_selector(link_sel)
                                    if link:
                                        href = await link.get_attribute("href")
                                        if href:
                                            break
                                except Exception:
                                    continue

                            # Fallback: any <a> tag inside the element
                            if not href:
                                try:
                                    any_link = await el.query_selector("a[href]")
                                    if any_link:
                                        href = await any_link.get_attribute("href")
                                except Exception:
                                    pass

                            if href:
                                logger.info(f"Navigating to quiz {quiz_num} via URL: {href[:80]}")
                                await page.goto(href, wait_until="domcontentloaded", timeout=20000)
                                await human_delay(0.5, 0.2)

                                # Verify navigation succeeded
                                url_after = page.url
                                if url_after != url_before:
                                    if await self._is_quiz_or_landing_page(page):
                                        logger.info(f"✓ Navigated via sidebar href to {quiz_num}")
                                        return True
                                    else:
                                        logger.warning(f"Sidebar href landed on non-quiz page: {url_after[:80]}")
                                else:
                                    logger.warning(f"URL didn't change after goto for {quiz_num}")

                            # ── Strategy B: Click the element directly ──
                            link = None
                            for link_sel in self.sel_item_link:
                                try:
                                    link = await el.query_selector(link_sel)
                                    if link:
                                        break
                                except Exception:
                                    continue

                            click_target = link or el
                            try:
                                await click_target.click()
                            except Exception:
                                await el.click()

                            await page.wait_for_load_state("domcontentloaded", timeout=15000)
                            await human_delay(0.5, 0.2)

                            # Verify the URL actually changed
                            url_after = page.url
                            if url_after == url_before:
                                logger.warning(
                                    f"Sidebar click for {quiz_num} did NOT change URL! "
                                    f"Still at: {url_before[:80]}"
                                )
                                # Don't return True — the click failed silently
                                continue

                            if await self._is_quiz_or_landing_page(page):
                                logger.info(f"✓ Navigated via sidebar click to {quiz_num}")
                                return True
                            else:
                                logger.warning(f"Sidebar click landed on wrong page for {quiz_num}")
                                await page.go_back(wait_until="domcontentloaded", timeout=10000)
                                return False

                except Exception:
                    continue

        except Exception as e:
            logger.error(f"Sidebar navigation error: {e}")

        return False

    async def _navigate_via_page_search(self, page: Page, item: dict) -> bool:
        """Last resort: search the entire page for a link to the quiz."""
        try:
            quiz_num = item.get("quiz_number", "")
            quiz_text = item.get("text", "")

            # Look for links containing the quiz number
            links = await page.query_selector_all("a")
            for link in links:
                try:
                    text = await link.inner_text()
                    if quiz_num in text and is_quiz_item(text):
                        await link.click()
                        await page.wait_for_load_state("domcontentloaded", timeout=15000)

                        if await self._is_quiz_or_landing_page(page):
                            logger.info(f"✓ Navigated via page search to {quiz_num}")
                            return True
                        else:
                            await page.go_back(wait_until="domcontentloaded", timeout=10000)
                except Exception:
                    continue

        except Exception as e:
            logger.debug(f"Page search navigation error: {e}")

        return False

    # ─── Landing Page Handling ──────────────────────────────

    async def click_attempt_quiz(self, page: Page) -> bool:
        """
        Click the 'Attempt quiz', 'Continue your attempt', or 'Re-attempt quiz'
        button on the quiz landing page. Returns True if successful.
        
        AMIGO/Moodle can show different button text depending on state:
        - Fresh quiz: "Attempt quiz" or "Attempt quiz now"
        - In-progress: "Continue your attempt"
        - Completed: "Re-attempt quiz"
        """
        logger.info("Looking for quiz start button...")
        await human_delay(0.5, 0.2)

        # ── Priority 1: Try direct text-matching selectors (most reliable) ──
        text_selectors = [
            "button:has-text('Continue your attempt')",
            "a:has-text('Continue your attempt')",
            "button:has-text('Continue')",
            "a:has-text('Continue')",
            "button:has-text('Attempt quiz')",
            "a:has-text('Attempt quiz')",
            "button:has-text('Re-attempt quiz')",
            "a:has-text('Re-attempt quiz')",
            "button:has-text('Re-attempt')",
            "a:has-text('Re-attempt')",
            "input[value*='Continue']",
            "input[value*='Attempt']",
            "input[value*='Re-attempt']",
        ]

        for sel in text_selectors:
            try:
                btn = await page.wait_for_selector(sel, timeout=2000, state="visible")
                if btn:
                    btn_text = (await btn.inner_text() or
                                await btn.get_attribute("value") or "button")
                    await btn.click()
                    await page.wait_for_load_state("domcontentloaded", timeout=15000)
                    logger.info(f"✓ Clicked: {btn_text.strip()}")
                    return True
            except Exception:
                continue

        # ── Priority 2: Try CSS selectors from config ──
        for selector in self.sel_attempt_button:
            try:
                btn = await page.wait_for_selector(selector, timeout=3000, state="visible")
                if btn:
                    btn_text = (await btn.inner_text() or
                                await btn.get_attribute("value") or "")
                    text_lower = btn_text.lower()
                    # Accept any button with relevant keywords
                    if any(kw in text_lower for kw in
                           ["attempt", "continue", "start", "begin", "re-attempt"]):
                        await btn.click()
                        await page.wait_for_load_state("domcontentloaded", timeout=15000)
                        logger.info(f"✓ Clicked: {btn_text.strip()}")
                        return True
            except Exception:
                continue

        # ── Priority 3: Try re-attempt selectors from config ──
        reattempt_sels = self.config.selector("landing_page.reattempt_button")
        for selector in reattempt_sels:
            try:
                btn = await page.wait_for_selector(selector, timeout=2000, state="visible")
                if btn:
                    await btn.click()
                    await page.wait_for_load_state("domcontentloaded", timeout=15000)
                    logger.info("✓ Clicked 'Re-attempt quiz'")
                    return True
            except Exception:
                continue

        # ── Priority 4: Last resort — only on verified quiz landing page ──
        try:
            body_text = (await page.inner_text("body")).lower()
            forbidden = ("summary of attempt", "submit all and finish", "re-attempt quiz")
            if any(word in body_text for word in forbidden):
                logger.warning("Refusing blind primary-button click on a summary/results page")
            else:
                primary_btn = await page.query_selector("button.btn-primary, a.btn-primary")
                if primary_btn:
                    btn_text = (await primary_btn.inner_text() or "primary button").lower()
                    if any(kw in btn_text for kw in ("attempt", "start", "continue", "begin")):
                        logger.warning(f"Last resort: clicking primary button: {btn_text.strip()}")
                        await primary_btn.click()
                        await page.wait_for_load_state("domcontentloaded", timeout=15000)
                        return True
                    logger.warning(f"Primary button '{btn_text.strip()}' is not a start button — skipped")
        except Exception:
            pass

        logger.error("Could not find any quiz start button")
        await take_screenshot(page, "no_attempt_button")
        return False

    # ─── Sidebar Helpers ────────────────────────────────────

    async def _ensure_sidebar_open(self, page: Page):
        """
        Make sure the sidebar/course index drawer is open.
        
        Moodle's Boost theme uses a drawer with CSS classes to show/hide.
        The drawer element exists in DOM always, but is toggled via
        'show' class or aria-expanded attribute. We need to detect
        whether it's ACTUALLY visible (not just in DOM).
        """
        max_attempts = 3

        for attempt in range(max_attempts):
            # ── Check if drawer is already visible ──
            if await self._is_sidebar_visible(page):
                logger.debug("Sidebar is already open")
                return

            logger.info(f"Sidebar not visible — attempting to open (attempt {attempt + 1}/{max_attempts})")

            # ── Strategy 1: Click toggle button via configured selectors ──
            clicked = False
            for selector in self.sel_toggle:
                try:
                    btn = await page.query_selector(selector)
                    if btn:
                        # Check if visible
                        is_visible = await btn.is_visible()
                        if is_visible:
                            await btn.click()
                            await human_delay(1.0, 0.3)
                            clicked = True
                            logger.info(f"Clicked sidebar toggle: {selector}")
                            break
                except Exception:
                    continue

            # ── Strategy 2: Find any button that toggles the course index ──
            if not clicked:
                try:
                    # Moodle Boost theme uses buttons with specific data attributes
                    toggle_selectors = [
                        "button[data-toggler='drawers']",
                        "button[aria-controls*='courseindex']",
                        "button[aria-controls*='course-index']",
                        ".btn-drawer-toggle",
                        "button.drawer-toggler",
                        "[data-action='toggle-drawer']",
                        "button[data-drawer='courseindex']",
                        # Left-side drawer toggle (Moodle 4.x)
                        "#courseindexbtn",
                        "button[id*='courseindex']",
                    ]
                    for sel in toggle_selectors:
                        try:
                            btn = await page.query_selector(sel)
                            if btn:
                                await btn.click(force=True)
                                await human_delay(1.0, 0.3)
                                clicked = True
                                logger.info(f"Clicked sidebar toggle (fallback): {sel}")
                                break
                        except Exception:
                            continue
                except Exception:
                    pass

            # ── Strategy 3: JavaScript — find and click toggle ──
            if not clicked:
                try:
                    result = await page.evaluate("""
                        () => {
                            // Try common toggle buttons
                            const selectors = [
                                'button[data-toggler="drawers"]',
                                'button[aria-controls*="courseindex"]',
                                '.btn-drawer-toggle',
                                'button.drawer-toggler',
                                '[data-action="toggle-drawer"]',
                                '#courseindexbtn',
                            ];
                            for (const sel of selectors) {
                                const btn = document.querySelector(sel);
                                if (btn) {
                                    btn.click();
                                    return sel;
                                }
                            }
                            // Try finding by icon/aria-label
                            const btns = document.querySelectorAll('button');
                            for (const btn of btns) {
                                const label = btn.getAttribute('aria-label') || '';
                                const title = btn.getAttribute('title') || '';
                                if (label.toLowerCase().includes('course index') ||
                                    label.toLowerCase().includes('open drawer') ||
                                    title.toLowerCase().includes('course index')) {
                                    btn.click();
                                    return 'aria-label: ' + label;
                                }
                            }
                            return null;
                        }
                    """)
                    if result:
                        await human_delay(1.0, 0.3)
                        clicked = True
                        logger.info(f"Clicked sidebar toggle (JS): {result}")
                except Exception as e:
                    logger.debug(f"JS toggle click failed: {e}")

            # ── Verify after clicking ──
            if clicked:
                await page.wait_for_timeout(500)
                if await self._is_sidebar_visible(page):
                    logger.info("✓ Sidebar opened successfully")
                    return
                else:
                    logger.warning("Clicked toggle but sidebar still not visible")

        # All attempts failed — take screenshot for debugging
        logger.error("Could not open sidebar after all attempts")
        await take_screenshot(page, "sidebar_open_failed")

    async def _is_sidebar_visible(self, page: Page) -> bool:
        """Check if the sidebar drawer is actually visible and has content."""
        try:
            # Check each drawer selector
            for selector in self.sel_drawer:
                try:
                    drawer = await page.query_selector(selector)
                    if not drawer:
                        continue

                    # Method 1: Playwright is_visible()
                    is_visible = await drawer.is_visible()
                    if not is_visible:
                        continue

                    # Method 2: Check if it has the 'show' class (Moodle 4.x Boost)
                    classes = await drawer.get_attribute("class") or ""
                    # In Moodle, drawer is hidden when it doesn't have 'show' class
                    # But also check it has width > 0
                    box = await drawer.bounding_box()
                    if box and box["width"] > 50:
                        # Check if there are actual items inside
                        items = await drawer.query_selector_all(
                            self.sel_item[0] if self.sel_item else ".courseindex-item"
                        )
                        if items and len(items) > 0:
                            return True

                except Exception:
                    continue

            # Method 3: JS check
            result = await page.evaluate("""
                () => {
                    const selectors = [
                        '#theme_boost-drawers-courseindex',
                        '.drawer-courseindex',
                        '[data-region="course-index"]',
                    ];
                    for (const sel of selectors) {
                        const el = document.querySelector(sel);
                        if (el) {
                            const rect = el.getBoundingClientRect();
                            const style = window.getComputedStyle(el);
                            if (rect.width > 50 && 
                                style.display !== 'none' && 
                                style.visibility !== 'hidden') {
                                return true;
                            }
                        }
                    }
                    return false;
                }
            """)
            return result

        except Exception:
            pass
        return False

    # ─── Page Detection ─────────────────────────────────────

    async def _is_quiz_or_landing_page(self, page: Page) -> bool:
        """Check if the current page is a quiz page or quiz landing page."""
        try:
            page_text = (await page.inner_text("body")).lower()

            # Quiz landing page indicators
            landing_indicators = [
                "attempt quiz", "re-attempt quiz", "assessment instructions",
                "grading method", "marked out of", "attempts allowed",
            ]
            for indicator in landing_indicators:
                if indicator in page_text:
                    return True

            # Quiz question page indicators
            quiz_indicators = [
                "question 1", "not yet answered", "finish attempt",
            ]
            for indicator in quiz_indicators:
                if indicator in page_text:
                    return True

            # Check for quiz-specific elements
            quiz_elements = [
                ".que", ".qtext", "#responseform",
                "input[value='Attempt quiz']",
                "button:has-text('Attempt quiz')",
            ]
            for sel in quiz_elements:
                try:
                    el = await page.query_selector(sel)
                    if el:
                        return True
                except Exception:
                    continue

        except Exception:
            pass

        return False

    # ─── Progress Tracking ──────────────────────────────────

    @property
    def current_index(self) -> int:
        return self._current_index

    @property
    def total_quizzes(self) -> int:
        return self._total

    @property
    def remaining(self) -> int:
        return max(0, self._total - self._current_index - 1)

    @property
    def progress_str(self) -> str:
        return f"{self._current_index + 1}/{self._total}"

    def get_current_item(self) -> Optional[dict]:
        """Get the current quiz item being processed."""
        if 0 <= self._current_index < self._total:
            return self._queue[self._current_index]
        return None
