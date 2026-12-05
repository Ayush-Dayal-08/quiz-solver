"""
═══════════════════════════════════════════════════════════════
  content_scraper.py — Learning Content Text Extractor
  Opens each content/topic page, extracts the E-Content text,
  and saves it all to a single .txt file per module.
  This content is later uploaded to Gemini for assessments.
═══════════════════════════════════════════════════════════════
"""

import logging
import re
from pathlib import Path
from typing import Optional

from playwright.async_api import Page

from src.utils import human_delay, take_screenshot

logger = logging.getLogger("quiz_solver")

# Directory to save collected content
DATA_DIR = Path(__file__).parent.parent / "data"


class ContentScraper:
    """
    Extracts text content from Moodle learning/topic pages.
    
    For each content page (e.g., "1.1.1 Effect of Green Computing..."):
    1. Navigates to the page (already done by navigator)
    2. Waits for full load
    3. Extracts the E-Content text (below the video section)
    4. Appends to a module-level .txt file
    
    The collected .txt file is later uploaded to Gemini
    for assessment context.
    """

    def __init__(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._collected = {}  # module_num -> list of text chunks

    def get_content_file_path(self, module_num: int) -> Path:
        """Get the path to the content file for a module."""
        return DATA_DIR / f"module_{module_num}_content.txt"

    def has_content(self, module_num: int) -> bool:
        """Check if content has been collected for a module."""
        path = self.get_content_file_path(module_num)
        return path.exists() and path.stat().st_size > 100

    def get_collected_content(self, module_num: int) -> str:
        """Get the full collected content for a module."""
        path = self.get_content_file_path(module_num)
        if path.exists():
            return path.read_text(encoding="utf-8")
        return ""

    async def scrape_and_save(self, page: Page, item_num: str,
                               item_text: str, module_num: int) -> bool:
        """
        Scrape text content from the current content page and save it.
        
        Args:
            page: The browser page (already navigated to the content)
            item_num: Item number like "1.1.1"
            item_text: Item title like "Effect of Green Computing..."
            module_num: Module number (1, 2, etc.)
        
        Returns:
            True if text was extracted and saved
        """
        logger.info(f"📄 Scraping content from {item_num}: {item_text[:50]}")

        try:
            # Wait for content to load
            await human_delay(2.0, 0.5)

            # Extract text from the page
            text = await self._extract_content_text(page)

            if not text or len(text.strip()) < 50:
                logger.warning(f"Very little text found on {item_num} ({len(text)} chars)")
                # Still save what we got
                if not text:
                    text = ""

            # Clean the text
            cleaned = self._clean_text(text)

            # Append to module file
            self._append_to_file(module_num, item_num, item_text, cleaned)

            # Track in memory
            if module_num not in self._collected:
                self._collected[module_num] = []
            self._collected[module_num].append(item_num)

            logger.info(
                f"✓ Scraped {len(cleaned)} chars from {item_num}"
            )
            return True

        except Exception as e:
            logger.warning(f"Error scraping content {item_num}: {e}")
            return False

    async def _extract_content_text(self, page: Page) -> str:
        """
        Extract ONLY the actual E-Content/learning text from a Moodle topic page.
        Aggressively removes navigation, sidebar, quiz listings, and UI elements.
        """
        # Strategy 1: JS-based precision extraction (best)
        try:
            text = await page.evaluate("""
                () => {
                    // Get the main content area
                    const main = document.querySelector('#region-main') 
                              || document.querySelector('[role="main"]')
                              || document.querySelector('.course-content');
                    
                    if (!main) return '';
                    
                    // Clone to avoid modifying the page
                    const clone = main.cloneNode(true);
                    
                    // AGGRESSIVELY remove everything that's NOT learning content
                    const removeSelectors = [
                        // Navigation & UI
                        'nav', 'header', 'footer', 'script', 'style', 'noscript',
                        '.activity-navigation', '.course-section-header',
                        '.section-navigation', '.activity-completion',
                        '.breadcrumb', '.breadcrumbs', '[role="navigation"]',
                        
                        // Sidebar & course listings
                        '#nav-drawer', '.drawer', '.courseindex',
                        '.course-index', '[data-for="course_sectionlist"]',
                        '.courseindex-section', '.courseindex-item',
                        
                        // Activity items (quiz links, topic links, etc.)
                        '.activity-item', '.activityinstance',
                        '.activity-name-area', '.activity-basis',
                        '[data-activityname]', '.section .activity',
                        
                        // Buttons, forms, media
                        '.btn', 'button', 'video', 'iframe', 
                        '.video-container', 'form',
                        '.modchooser', '.editing_move',
                        
                        // Completion & status indicators
                        '.completion-info', '.badge',
                        '.automatic-completion-conditions',
                        
                        // Page headers and titles that duplicate
                        '.page-header-headings', '.page-context-header',
                        
                        // Jump/skip links
                        '.sr-only', '.skiplinks', '.skip-block',
                    ];
                    
                    removeSelectors.forEach(sel => {
                        try {
                            clone.querySelectorAll(sel).forEach(el => el.remove());
                        } catch(e) {}
                    });
                    
                    // Also remove any elements that look like course item listings
                    clone.querySelectorAll('li, a, span, div').forEach(el => {
                        const text = (el.textContent || '').trim();
                        // Remove lines that are quiz/topic/assessment titles
                        if (/^Quiz\\s*:\\s*\\d/.test(text) || 
                            /^\\d+\\.\\d+\\.\\d+\\s+\\w/.test(text) && text.length < 100 ||
                            /Module\\s+\\d+\\s+Feedback/i.test(text) ||
                            /Module Assessment/i.test(text) ||
                            /^(Syllabus|Glossary|Announcements|Discussion Forum)/i.test(text) ||
                            /^(Live Class|Audio SLM|Interactive SLM|Study Material)/i.test(text) ||
                            /^(Student Feedback|Next Activity|Prev Section)/i.test(text) ||
                            /^(Jump to activity)/i.test(text) ||
                            /^(Completion requirements)/i.test(text)) {
                            el.remove();
                        }
                    });
                    
                    return clone.innerText;
                }
            """)
            
            if text and len(text.strip()) > 50:
                return text
                
        except Exception as e:
            logger.debug(f"JS precision extraction failed: {e}")

        # Strategy 2: Look for specific E-Content containers
        econtent_selectors = [
            ".no-overflow",          # Common Moodle content wrapper
            ".course-description",
            "#intro",
            ".activity-description",
            ".box.generalbox",
            ".content .no-overflow",
        ]

        for selector in econtent_selectors:
            try:
                el = await page.query_selector(selector)
                if el:
                    text = await el.inner_text()
                    if text and len(text.strip()) > 50:
                        return text
            except Exception:
                continue

        # Strategy 3: Fallback — get #region-main but will clean heavily
        try:
            el = await page.query_selector("#region-main")
            if el:
                return await el.inner_text()
        except Exception:
            pass

        return ""

    def _clean_text(self, text: str) -> str:
        """
        Aggressively clean extracted text.
        Removes ALL Moodle UI noise, sidebar items, quiz titles, navigation.
        Only keeps actual learning content paragraphs.
        """
        if not text:
            return ""

        lines = text.split('\n')
        cleaned_lines = []

        # Patterns to REMOVE entirely (line-level)
        skip_patterns = [
            # Moodle UI elements
            r'^Skip to main content',
            r'^Toggle sidebar',
            r'^Navigation$',
            r'^Home.*Dashboard',
            r'^You are logged in as',
            r'^Log out$',
            r'^Mark as done$',
            r'^Done:?\s*(View)?',
            r'^E-Tutorial$',
            r'^Collapse all$',
            r'^Expand all$',
            r'^Completion requirements',
            r'^Jump to activity',
            r'^Prev Section$',
            r'^Next Activity$',
            r'^Page$',
            
            # Sidebar / course listing items
            r'^Live Class',
            r'^Syllabus$',
            r'^Glossary$',
            r'^Announcements$',
            r'^Discussion Forum',
            r'^Interactive SLM',
            r'^Audio SLM',
            r'^Study Material\b',
            r'^Student Feedback',
            r'^Module\s*-?\s*[IVX]+$',
            r'^Module \d+ Feedback',
            
            # Quiz/Assessment titles in listings
            r'^Quiz\s*:\s*\d',
            r'^1st Module Assessment',
            r'^\d+\w* Module Assessment',
            
            # Short numbered items that are just titles (< 80 chars)
            # like "1.1.2 Objectives of Green Computing" as a nav item
            # but NOT actual content paragraphs
        ]

        # Compile patterns
        compiled_skip = [re.compile(p, re.IGNORECASE) for p in skip_patterns]

        for line in lines:
            stripped = line.strip()

            # Skip empty lines (will add back later)
            if not stripped:
                if cleaned_lines and cleaned_lines[-1] != '':
                    cleaned_lines.append('')
                continue

            # Skip lines matching noise patterns
            skip = False
            for pattern in compiled_skip:
                if pattern.search(stripped):
                    skip = True
                    break

            if skip:
                continue

            # Skip very short lines that look like navigation items
            # (numbered items under ~60 chars without sentence structure)
            if (len(stripped) < 60 and 
                re.match(r'^\d+\.\d+\.\d+\s+\w', stripped) and
                not stripped.endswith('.')):
                continue

            # Keep everything else (actual content)
            cleaned_lines.append(stripped)

        text = '\n'.join(cleaned_lines)

        # Final cleanup
        text = re.sub(r'\n{3,}', '\n\n', text)  # Collapse blank lines
        text = re.sub(r' {2,}', ' ', text)        # Collapse spaces

        return text.strip()


    def _append_to_file(self, module_num: int, item_num: str,
                        item_text: str, content: str):
        """Append extracted content to the module's text file."""
        filepath = self.get_content_file_path(module_num)

        separator = f"\n{'=' * 60}\n"
        header = f"TOPIC {item_num}: {item_text}\n{'=' * 60}\n\n"

        with open(filepath, "a", encoding="utf-8") as f:
            f.write(separator)
            f.write(header)
            f.write(content)
            f.write("\n\n")

        logger.debug(f"Appended to {filepath.name} ({len(content)} chars)")

    def clear_module_content(self, module_num: int):
        """Clear/reset the content file for a module."""
        filepath = self.get_content_file_path(module_num)
        if filepath.exists():
            filepath.unlink()
        if module_num in self._collected:
            del self._collected[module_num]

    def get_stats(self, module_num: int) -> dict:
        """Get stats about collected content for a module."""
        filepath = self.get_content_file_path(module_num)
        return {
            "file_exists": filepath.exists(),
            "file_size": filepath.stat().st_size if filepath.exists() else 0,
            "topics_scraped": len(self._collected.get(module_num, [])),
            "file_path": str(filepath),
        }
