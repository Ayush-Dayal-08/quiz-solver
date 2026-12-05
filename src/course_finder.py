"""
═══════════════════════════════════════════════════════════════
  course_finder.py — Course Finder from Dashboard
  Navigates to the Moodle "My courses" dashboard, finds a
  course by its code (e.g., CSIT120, CSE433), and clicks into it.
  Returns the course URL for the quiz solver to use.
═══════════════════════════════════════════════════════════════
"""

import logging
from typing import Optional

from playwright.async_api import Page

from src.utils import Config, take_screenshot, human_delay

logger = logging.getLogger("quiz_solver")

# Dashboard URL (fixed)
DASHBOARD_URL = "https://amigo.amityonline.com/my/courses.php"


class CourseFinder:
    """
    Finds and navigates to a course from the Moodle dashboard
    using a course code like 'CSIT120' or 'CSE433'.
    """

    def __init__(self, config: Config):
        self.config = config

    async def find_course(self, page: Page, course_code: str) -> Optional[str]:
        """
        Navigate to the dashboard, find the course matching the code,
        click 'View Course', and return the resulting course URL.

        Args:
            page: The quiz browser page
            course_code: Course code to search for (e.g., 'CSIT120')

        Returns:
            The course URL (course/view.php?id=...) or None if not found.
        """
        course_code_upper = course_code.strip().upper()
        logger.info(f"Looking for course with code: {course_code_upper}")

        # ── Step 1: Navigate to the dashboard ──
        dashboard_url = str(
            self.config.get("quiz.dashboard_url", DASHBOARD_URL) or DASHBOARD_URL
        ).strip()
        logger.info(f"Navigating to dashboard: {dashboard_url}")
        await page.goto(dashboard_url, wait_until="domcontentloaded", timeout=30000)
        await human_delay(2.0, 0.5)

        # ── Step 2: Scroll to load all course cards ──
        await self._scroll_to_load_all(page)

        # ── Step 3: Find the course card matching the code ──
        course_url = await self._find_course_by_code(page, course_code_upper)

        if course_url:
            logger.info(f"✓ Found course {course_code_upper}: {course_url}")
            return course_url

        # ── Step 4: Fallback — try the search box ──
        logger.info("Course not found by scanning cards. Trying search...")
        course_url = await self._search_and_find(page, course_code_upper)

        if course_url:
            logger.info(f"✓ Found course via search {course_code_upper}: {course_url}")
            return course_url

        # ── Not found ──
        logger.error(f"Could not find course with code: {course_code_upper}")
        await take_screenshot(page, f"course_not_found_{course_code_upper}")
        return None

    async def _find_course_by_code(self, page: Page, code: str) -> Optional[str]:
        """
        Scan all course cards on the dashboard for the matching course code.
        Returns the course URL or None.
        """
        try:
            # Strategy 1: Find all course card links containing the code
            # Course names look like: "Object Oriented Programming Using Java (CSIT120)-Semester III"
            # The code is in parentheses: (CSIT120)
            course_links = await page.evaluate("""
                (code) => {
                    // Find all course cards/links
                    const selectors = [
                        '.coursename a',
                        '.course-info-container a',
                        '.card-title a',
                        'a[href*="course/view.php"]',
                        '.multiline a[href*="course/view.php"]',
                        '.course-listitem a[href*="course/view.php"]',
                    ];

                    for (const sel of selectors) {
                        const links = document.querySelectorAll(sel);
                        for (const link of links) {
                            const text = link.textContent || '';
                            if (text.toUpperCase().includes(code)) {
                                return {
                                    url: link.href,
                                    text: text.trim()
                                };
                            }
                        }
                    }

                    // Broader: scan ALL links on the page
                    const allLinks = document.querySelectorAll('a[href*="course/view.php"]');
                    for (const link of allLinks) {
                        const text = (link.textContent || '').toUpperCase();
                        const parent = link.closest('.card, .course-listitem, [data-region="course-content"]');
                        const parentText = parent ? (parent.textContent || '').toUpperCase() : text;
                        if (parentText.includes(code)) {
                            return {
                                url: link.href,
                                text: (link.textContent || '').trim()
                            };
                        }
                    }

                    return null;
                }
            """, code)

            if course_links:
                url = course_links["url"]
                text = course_links["text"]
                logger.info(f"Found course: '{text}' → {url}")
                # Navigate to the course
                await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                await human_delay(2.0, 0.5)
                return page.url

        except Exception as e:
            logger.warning(f"Error scanning course cards: {e}")

        # Strategy 2: Find "View Course" buttons and check their parent card text
        try:
            view_buttons = await page.query_selector_all(
                'a:has-text("View Course"), button:has-text("View Course"), '
                'a:has-text("View course"), button:has-text("View course")'
            )

            for btn in view_buttons:
                try:
                    # Get the parent card element
                    parent = await btn.evaluate_handle("""
                        el => el.closest('.card, .course-listitem, .coursebox, [data-courseid]') || el.parentElement.parentElement
                    """)
                    parent_text = await parent.inner_text()

                    if code in parent_text.upper():
                        logger.info(f"Found course card with code {code}")
                        href = await btn.get_attribute("href")
                        if href:
                            await page.goto(href, wait_until="domcontentloaded", timeout=30000)
                        else:
                            await btn.click()
                        await human_delay(2.0, 0.5)
                        return page.url
                except Exception:
                    continue

        except Exception as e:
            logger.warning(f"Error searching View Course buttons: {e}")

        return None

    async def _search_and_find(self, page: Page, code: str) -> Optional[str]:
        """
        Use the search box on the dashboard to find the course.
        """
        try:
            # Find the search box
            search_selectors = [
                'input[placeholder*="Search"]',
                'input[placeholder*="search"]',
                'input[name="search"]',
                '.search-input input',
                '#coursesearchbox',
            ]

            search_input = None
            for sel in search_selectors:
                search_input = await page.query_selector(sel)
                if search_input and await search_input.is_visible():
                    break
                search_input = None

            if not search_input:
                logger.info("No search box found on dashboard")
                return None

            # Type the course code
            await search_input.click()
            await search_input.fill("")
            await human_delay(0.3, 0.1)
            await search_input.type(code, delay=50)
            await human_delay(1.0, 0.3)

            # Press Enter or wait for results
            await search_input.press("Enter")
            await human_delay(2.0, 0.5)

            # Now look for the course in the filtered results
            return await self._find_course_by_code(page, code)

        except Exception as e:
            logger.warning(f"Search failed: {e}")
            return None

    async def _scroll_to_load_all(self, page: Page):
        """Scroll down dynamically until course card container height stops growing."""
        try:
            prev_height = -1
            stable_passes = 0
            for _ in range(20):
                cur_height = await page.evaluate(
                    "() => { window.scrollBy(0, 600); return document.body ? document.body.scrollHeight : 0; }"
                )
                await human_delay(0.5, 0.2)
                if cur_height == prev_height:
                    stable_passes += 1
                    if stable_passes >= 2:
                        break
                else:
                    stable_passes = 0
                    prev_height = cur_height
            # Scroll back to top
            await page.evaluate("window.scrollTo(0, 0)")
            await human_delay(0.5, 0.2)
        except Exception:
            pass
