"""
═══════════════════════════════════════════════════════════════
  explorer.py — Exploration Phase
  Scans the Moodle sidebar to build a complete site map.
  Classifies each item as quiz/topic/assessment and records
  completion status. Saves to persistent memory.
═══════════════════════════════════════════════════════════════
"""

import re
import logging
from typing import Optional
from urllib.parse import urljoin

from playwright.async_api import Page

from src.utils import (
    Config, SidebarItem, parse_quiz_number, is_quiz_item,
    take_screenshot, human_delay,
)
from src.memory_manager import MemoryManager

logger = logging.getLogger("quiz_solver")


class Explorer:
    """
    Exploration Phase — Free roam to build a site map.
    
    1. Opens the sidebar (☰ hamburger button)
    2. Finds and expands the target module(s)
    3. Scans all items inside each module
    4. Classifies each item (quiz / topic / assessment / unknown)
    5. Records completion status
    6. Saves the structured map to memory
    
    On subsequent runs, loads from memory instead of re-scanning.
    """

    def __init__(self, config: Config, memory: MemoryManager):
        self.config = config
        self.memory = memory

        # Selectors
        self.sel_toggle = config.selector("sidebar.toggle_button")
        self.sel_drawer = config.selector("sidebar.drawer")
        self.sel_module_section = config.selector("sidebar.module_section")
        self.sel_module_title = config.selector("sidebar.module_title")
        self.sel_item = config.selector("sidebar.item")
        self.sel_item_link = config.selector("sidebar.item_link")
        self.sel_item_text = config.selector("sidebar.item_text")
        self.sel_completed = config.selector("sidebar.completed_icon")
        self.sel_not_completed = config.selector("sidebar.not_completed_icon")

    # ─── Main Exploration ───────────────────────────────────

    async def explore(self, page: Page, target_modules: list = None,
                      force: bool = False) -> dict:
        """
        Explore the sidebar and build a site map.
        
        Args:
            page: The quiz browser page (should be on the course page)
            target_modules: List of module numbers to explore [1, 2, 3]
                           If None, explores all modules
            force: If True, re-explore even if site map exists in memory
            
        Returns:
            dict of module_key → list of SidebarItem dicts
        """
        # Check if we can skip exploration
        if not force and not self.config.get("exploration.force_re_explore", False):
            if target_modules:
                all_cached = all(
                    self.memory.has_site_map(f"module_{m}") for m in target_modules
                )
                if all_cached:
                    # Validate cache isn't stale (topics must have quiz_number)
                    cache_valid = True
                    for m in target_modules:
                        cached = self.memory.get_site_map(f"module_{m}")
                        items = cached.get("items", [])
                        for item in items:
                            itype = item.get("item_type", "")
                            if itype == "topic" and not item.get("quiz_number"):
                                cache_valid = False
                                break
                        if cache_valid:
                            for item in items:
                                if item.get("item_type") in ("quiz", "topic") and not item.get("url"):
                                    cache_valid = False
                                    break
                        if not cache_valid:
                            break

                    if cache_valid:
                        logger.info("Site map found in memory — skipping exploration")
                        result = {}
                        for m in target_modules:
                            result[f"module_{m}"] = self.memory.get_site_map(f"module_{m}")
                        return result
                    else:
                        logger.info("Cached site map is stale — re-exploring...")

        logger.info("🔍 Starting EXPLORATION PHASE...")

        # Step 1: Open the sidebar
        await self._open_sidebar(page)

        # Step 2: Find all modules
        modules = await self._find_modules(page)

        if not modules:
            logger.warning("No modules found in sidebar")
            # Try alternative exploration
            modules = await self._find_modules_fallback(page)

        if not modules:
            logger.error("Could not find any modules in the sidebar")
            return {}

        logger.info(f"Found {len(modules)} module(s)")

        # Step 3: Pre-extract card URLs for tile/card layouts
        # (Done upfront because page navigation makes elements stale)
        module_card_urls = {}
        for module_num, module_element, module_name in modules:
            if target_modules and module_num not in target_modules:
                continue
            try:
                for sel in ["a.btn-primary", "a.btn", "a[href*='section']", "a[href]"]:
                    link = await module_element.query_selector(sel)
                    if link:
                        href = await link.get_attribute("href")
                        if href and not href.startswith("#"):
                            module_card_urls[module_num] = href
                            break
            except Exception:
                pass

        # Step 4: Explore each target module
        result = {}
        for module_num, module_element, module_name in modules:
            # Filter to target modules if specified
            if target_modules and module_num not in target_modules:
                continue

            module_key = f"module_{module_num}"
            logger.info(f"Exploring {module_key}: {module_name}")

            # Expand the module section (may fail if element is stale)
            try:
                await self._expand_module(page, module_element, module_name)
                await human_delay(0.5, 0.2)
            except Exception:
                logger.debug(f"Could not expand module (element may be stale)")

            # Scan items inside this module
            card_url = module_card_urls.get(module_num)
            items = await self._scan_module_items(
                page, module_element, module_num, module_name, card_url
            )

            # Save to memory
            items_dicts = [self._item_to_dict(item) for item in items]
            self.memory.set_site_map(module_key, items_dicts, module_name=module_name)
            result[module_key] = {"items": items_dicts, "module_name": module_name}

            quiz_count = sum(1 for i in items if i.is_quiz)
            logger.info(
                f"✓ Module {module_num}: {len(items)} items total, "
                f"{quiz_count} quizzes"
            )

        await take_screenshot(page, "exploration_complete")
        logger.info("🔍 Exploration complete!")
        return result

    # ─── Sidebar Toggle ─────────────────────────────────────

    async def _open_sidebar(self, page: Page):
        """Open the sidebar by clicking the hamburger (☰) button."""
        try:
            # Check if sidebar is already open
            for selector in self.sel_drawer:
                try:
                    drawer = await page.query_selector(selector)
                    if drawer and await drawer.is_visible():
                        logger.debug("Sidebar already open")
                        return
                except Exception:
                    continue

            # Click the toggle button
            logger.info("Opening sidebar...")
            for selector in self.sel_toggle:
                try:
                    btn = await page.wait_for_selector(selector, timeout=2000, state="visible")
                    if btn:
                        await btn.click()
                        await human_delay(1.0, 0.3)
                        logger.info("✓ Sidebar opened")
                        return
                except Exception:
                    continue

            # Fallback: JS-based search for any drawer/menu toggle button
            try:
                clicked = await page.evaluate("""
                    () => {
                        const btns = document.querySelectorAll('button, a.btn');
                        for (const btn of btns) {
                            const label = (btn.getAttribute('aria-label') || '').toLowerCase();
                            const title = (btn.getAttribute('title') || '').toLowerCase();
                            const cls = (btn.className || '').toLowerCase();
                            const text = btn.textContent.trim();
                            if (label.includes('drawer') || label.includes('course menu') ||
                                label.includes('sidebar') || label.includes('course index') ||
                                title.includes('drawer') || title.includes('menu') ||
                                cls.includes('drawer-toggler') || cls.includes('drawer-toggle') ||
                                cls.includes('sidebar-toggle') ||
                                text === '☰' || text === '≡') {
                                btn.click();
                                return true;
                            }
                        }
                        return false;
                    }
                """)
                if clicked:
                    await human_delay(1.0, 0.3)
                    logger.info("✓ Sidebar opened (JS fallback)")
                    return
            except Exception:
                pass

            logger.warning("Could not find sidebar toggle button — sidebar may already be open")

        except Exception as e:
            logger.error(f"Error opening sidebar: {e}")

    # ─── Module Finding ─────────────────────────────────────

    async def _find_modules(self, page: Page) -> list:
        """
        Find all module sections in the sidebar.
        Returns list of (module_number, element, module_name) tuples.
        """
        modules = []

        for selector in self.sel_module_section:
            try:
                sections = await page.query_selector_all(selector)
                if not sections:
                    continue

                for section in sections:
                    # Get the module title
                    title_text = ""
                    for title_sel in self.sel_module_title:
                        try:
                            title_el = await section.query_selector(title_sel)
                            if title_el:
                                title_text = await title_el.inner_text()
                                break
                        except Exception:
                            continue

                    if not title_text:
                        try:
                            title_text = await section.inner_text()
                            # Get just the first line
                            title_text = title_text.split("\n")[0].strip()
                        except Exception:
                            continue

                    # Extract module number from title
                    # e.g., "#Module 1 : FUNDAMENTALS" → 1
                    module_num = self._extract_module_number(title_text)

                    if module_num is not None:
                        modules.append((module_num, section, title_text.strip()))

                if modules:
                    break

            except Exception:
                continue

        return sorted(modules, key=lambda x: x[0])

    async def _find_modules_fallback(self, page: Page) -> list:
        """Fallback module finding — search page text directly."""
        modules = []
        try:
            # Look for elements containing "Module" text
            elements = await page.query_selector_all(
                "[class*='section'], [data-for='section'], .course-section-header"
            )
            for el in elements:
                try:
                    text = await el.inner_text()
                    first_line = text.split("\n")[0].strip()
                    if "module" in first_line.lower():
                        num = self._extract_module_number(first_line)
                        if num is not None:
                            modules.append((num, el, first_line))
                except Exception:
                    continue
        except Exception:
            pass
        return sorted(modules, key=lambda x: x[0])

    # ─── Module Expansion ───────────────────────────────────

    async def _expand_module(self, page: Page, module_element, module_name: str):
        """Expand a collapsed module section to reveal its items."""
        try:
            # Check if the module is collapsed (look for collapse/expand toggle)
            toggle = await module_element.query_selector(
                "[data-toggle='collapse'], "
                "[aria-expanded='false'], "
                ".collapsed, "
                "button, a"
            )

            if toggle:
                # Check if it's collapsed
                expanded = await toggle.get_attribute("aria-expanded")
                if expanded == "false":
                    await toggle.click()
                    await human_delay(0.5, 0.2)
                    logger.debug(f"Expanded module: {module_name}")

            # Also try clicking the module title directly
            for title_sel in self.sel_module_title:
                try:
                    title_el = await module_element.query_selector(title_sel)
                    if title_el:
                        # Check if module content is visible
                        items = await module_element.query_selector_all(
                            self.sel_item[0] if self.sel_item else ".courseindex-item"
                        )
                        if not items:
                            await title_el.click()
                            await human_delay(0.5, 0.2)
                        break
                except Exception:
                    continue

        except Exception as e:
            logger.debug(f"Error expanding module: {e}")

    # ─── Item Scanning ──────────────────────────────────────

    async def _scan_module_items(
        self, page: Page, module_element, module_num: int, module_name: str,
        card_url: str = None
    ) -> list:
        """
        Scan all items inside a module and classify them.
        Handles both sidebar-based and card/tile-based course layouts.
        """
        items = []

        # ── Strategy 1: Sidebar/course-index scan ──
        item_elements = []
        try:
            for selector in self.sel_item:
                try:
                    item_elements = await module_element.query_selector_all(selector)
                    if item_elements:
                        break
                except Exception:
                    continue
        except Exception:
            pass  # module_element may be stale from prior navigation

        if item_elements:
            for element in item_elements:
                try:
                    item = await self._classify_item(page, element, module_num, module_name)
                    if item:
                        items.append(item)
                except Exception as e:
                    logger.debug(f"Error classifying item: {e}")
                    continue
            return items

        # ── Strategy 2: Card/tile layout fallback ──
        # Navigate into the module page via its card link to find items
        if card_url:
            logger.info(f"No sidebar items — trying card-based scan for module {module_num}...")
            items = await self._scan_module_via_card(page, card_url, module_num, module_name)

        if not items:
            logger.warning(f"No items found in module {module_num}")

        return items

    async def _classify_item(
        self, page: Page, element, module_num: int, module_name: str
    ) -> Optional[SidebarItem]:
        """
        Classify a single sidebar item.
        """
        # Get the item text
        text = ""
        for sel in self.sel_item_text:
            try:
                text_el = await element.query_selector(sel)
                if text_el:
                    text = await text_el.inner_text()
                    break
            except Exception:
                continue

        if not text:
            try:
                text = await element.inner_text()
            except Exception:
                return None

        text = text.strip()
        if not text:
            return None

        # Get the URL — try multiple strategies
        url = None
        # Strategy 1: Use configured selectors
        for sel in self.sel_item_link:
            try:
                link = await element.query_selector(sel)
                if link:
                    url = await link.get_attribute("href")
                    if url:
                        break
            except Exception:
                continue

        # Strategy 2: Find any <a> tag with href inside the element
        if not url:
            try:
                any_link = await element.query_selector("a[href]")
                if any_link:
                    url = await any_link.get_attribute("href")
            except Exception:
                pass

        # Strategy 3: Check if the element itself is an <a> tag
        if not url:
            try:
                tag = await element.evaluate("el => el.tagName.toLowerCase()")
                if tag == "a":
                    url = await element.get_attribute("href")
            except Exception:
                pass

        # Strategy 4: Check data-* attributes
        if not url:
            try:
                url = await element.get_attribute("data-href")
                if not url:
                    url = await element.get_attribute("data-url")
            except Exception:
                pass

        # Log URL capture result for debugging
        if url:
            url = urljoin(page.url, url)
            logger.debug(f"  URL captured: {url[:80]}")
        else:
            logger.debug(f"  No URL found for: {text[:50]}")

        # Classify the item type
        item_type = self._classify_type(text)

        # Get item number (for quizzes AND content/topics like "1.1.1 Effect of...")
        quiz_number = parse_quiz_number(text)

        # Check completion status
        is_completed = await self._check_completion(element)

        item = SidebarItem(
            text=text,
            item_type=item_type,
            quiz_number=quiz_number,
            is_completed=is_completed,
            url=url,
            module_name=module_name,
            module_number=module_num,
        )

        logger.debug(
            f"  {'✓' if is_completed else '○'} [{item_type:10s}] "
            f"{quiz_number or '—':8s} {text[:50]}"
        )

        return item

    async def _check_completion(self, element) -> bool:
        """
        Check if an item has a completion/checkmark icon.
        
        IMPORTANT: Must be strict — returning True incorrectly causes the
        queue builder to skip the quiz entirely. Better to return False
        (will re-attempt an already-done quiz) than True (will skip a quiz
        that hasn't been done).
        """
        # Check for NOT-completed icon first (takes priority)
        for selector in self.sel_not_completed:
            try:
                icon = await element.query_selector(selector)
                if icon:
                    return False  # Explicitly marked as not completed
            except Exception:
                continue

        # Check for completed icon
        for selector in self.sel_completed:
            try:
                icon = await element.query_selector(selector)
                if icon:
                    return True
            except Exception:
                continue

        # Check for green checkmark SVG or img with specific title
        try:
            completed_el = await element.query_selector(
                "img[title*='Completed'], svg[title*='Completed'], "
                ".icon[title*='Completed'], .icon[title*='Done'], "
                "[aria-label*='Completed'], [aria-label*='Done']"
            )
            if completed_el:
                return True
        except Exception:
            pass

        # Default to False — better to re-attempt than skip
        return False

    # ─── Card/Tile Layout Fallback ──────────────────────────

    async def _scan_module_via_card(
        self, page: Page, card_url: str, module_num: int, module_name: str
    ) -> list:
        """
        Navigate into a module page via its card link,
        scan for activity items, then navigate back.
        Used for tile/card-based course layouts ("Let's Start" cards).
        """
        course_url = page.url  # Save to navigate back

        # Navigate to the module page
        logger.info(f"Navigating to module {module_num} page: {card_url[:80]}")
        try:
            await page.goto(card_url, wait_until="domcontentloaded", timeout=30000)
            await human_delay(2.0, 0.5)
        except Exception as e:
            logger.error(f"Failed to navigate to module page: {e}")
            return []

        # Scan items from the module page
        items = await self._scan_page_for_items(page, module_num, module_name)

        await take_screenshot(page, f"module_{module_num}_card_scan")

        # Navigate back to course page
        try:
            await page.goto(course_url, wait_until="domcontentloaded", timeout=30000)
            await human_delay(1.0, 0.3)
        except Exception as e:
            logger.warning(f"Failed to navigate back to course page: {e}")

        return items

    async def _scan_page_for_items(
        self, page: Page, module_num: int, module_name: str
    ) -> list:
        """
        Extract quiz/topic/activity items from a module page.
        Scans for links to Moodle activities (mod/quiz, mod/resource, etc.).
        """
        items = []
        links_found = []

        # Strategy 1: Structured activity elements
        activity_selectors = [
            ".activity-item .activityname a",
            ".activityname a",
            ".activity-instance a",
            ".section li.activity a[href*='mod/']",
            "#region-main li.activity a[href*='mod/']",
            "[data-for='cmitem'] a",
            ".courseindex-item a",
        ]

        for sel in activity_selectors:
            try:
                links = await page.query_selector_all(sel)
                if links:
                    for link in links:
                        try:
                            text = (await link.inner_text()).strip()
                            href = await link.get_attribute("href")
                            if text and href and len(text) > 2:
                                links_found.append((text, href))
                        except Exception:
                            continue
                    if links_found:
                        break
            except Exception:
                continue

        # Strategy 2: All mod/ links on page (broader)
        if not links_found:
            try:
                all_links = await page.query_selector_all("a[href*='mod/']")
                for link in all_links:
                    try:
                        text = (await link.inner_text()).strip()
                        href = await link.get_attribute("href")
                        if text and href and len(text) > 2:
                            skip_words = [
                                "skip", "navigation", "turn editing",
                                "settings", "log out", "dashboard",
                            ]
                            if any(w in text.lower() for w in skip_words):
                                continue
                            links_found.append((text, href))
                    except Exception:
                        continue
            except Exception:
                pass

        # Strategy 3: JS extraction (most thorough)
        if not links_found:
            try:
                result = await page.evaluate("""
                    () => {
                        const items = [];
                        const links = document.querySelectorAll('a[href*="mod/"]');
                        const seen = new Set();
                        for (const link of links) {
                            const href = link.href;
                            const text = link.textContent.trim();
                            if (text && text.length > 2 && !seen.has(href)) {
                                const parent = link.closest('nav, header, footer, .navbar');
                                if (parent) continue;
                                seen.add(href);
                                items.push({ text: text, url: href });
                            }
                        }
                        return items;
                    }
                """)
                if result:
                    links_found = [(r["text"], r["url"]) for r in result]
            except Exception:
                pass

        # Deduplicate by URL
        seen_urls = set()
        unique_links = []
        for text, href in links_found:
            if href not in seen_urls:
                seen_urls.add(href)
                unique_links.append((text, href))

        # Build SidebarItem objects
        for text, url in unique_links:
            item_type = self._classify_type(text)
            quiz_number = parse_quiz_number(text)

            item = SidebarItem(
                text=text,
                item_type=item_type,
                quiz_number=quiz_number,
                is_completed=False,
                url=url,
                module_name=module_name,
                module_number=module_num,
            )
            items.append(item)
            logger.debug(
                f"  ○ [{item_type:10s}] {quiz_number or '—':8s} {text[:50]}"
            )

        logger.info(f"Card scan: found {len(items)} items in module {module_num}")
        return items

    # ─── Classification Helpers ─────────────────────────────

    @staticmethod
    def _classify_type(text: str) -> str:
        """
        Classify sidebar item type from its text.
        """
        text_lower = text.strip().lower()

        # Quiz items start with "Quiz :" or "Quiz:"
        if is_quiz_item(text):
            return "quiz"

        # Assessment items
        if "assessment" in text_lower:
            return "assessment"

        # Feedback forms
        if "feedback" in text_lower:
            return "feedback"

        # Everything else is a topic
        return "topic"

    @staticmethod
    def _extract_module_number(text: str) -> Optional[int]:
        """
        Extract module number from text like:
        "#Module 1 : FUNDAMENTALS" → 1
        "Module 2 : GREEN A..." → 2
        """
        match = re.search(r'[Mm]odule\s*(\d+)', text)
        if match:
            return int(match.group(1))
        return None

    @staticmethod
    def _item_to_dict(item: SidebarItem) -> dict:
        """Convert a SidebarItem to a dict for JSON serialization."""
        return {
            "text": item.text,
            "item_type": item.item_type,
            "quiz_number": item.quiz_number,
            "is_completed": item.is_completed,
            "url": item.url,
            "module_name": item.module_name,
            "module_number": item.module_number,
        }
