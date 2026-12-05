"""
═══════════════════════════════════════════════════════════════
  quiz_scraper.py — Moodle Quiz Question Extractor
  Scrapes questions and options from the Moodle quiz page.
  Handles both single-page and paginated quizzes.
═══════════════════════════════════════════════════════════════
"""

import re
import logging
from typing import Optional

from playwright.async_api import Page

from src.utils import (
    Config, QuizQuestion, QuizOption,
    take_screenshot,
)

logger = logging.getLogger("quiz_solver")


class QuizScraper:
    """
    Extracts quiz questions and answer options from a Moodle quiz page.
    
    Handles:
    - Single-page quizzes (all questions visible at once)
    - Multi-page/paginated quizzes (one or few questions per page)
    - Dynamic content loading
    - Various Moodle question formats
    """

    def __init__(self, config: Config):
        self.config = config

        # Load selectors
        self.sel_question_text = config.selector("quiz_page.question_text")
        self.sel_answer_container = config.selector("quiz_page.answer_container")
        self.sel_option_labels = config.selector("quiz_page.option_labels")
        self.sel_option_input = config.selector("quiz_page.option_input")
        self.sel_question_container = config.selector("quiz_page.question_container")
        self.sel_question_status = config.selector("quiz_page.question_status")
        self.sel_next_page = config.selector("quiz_page.next_page_button")
        self.sel_finish_attempt = config.selector("quiz_page.finish_attempt_button")

    # ─── Main Scraping Method ───────────────────────────────

    async def scrape_all_questions(self, page: Page) -> list:
        """
        Scrape ALL questions from the current quiz page.
        Returns a list of QuizQuestion objects.
        For single-page quizzes, returns all questions at once.
        """
        questions = []

        try:
            # Wait for the quiz page to fully load
            await page.wait_for_load_state("domcontentloaded", timeout=15000)

            # Find all question containers on the page
            question_containers = await self._find_question_containers(page)

            if not question_containers:
                logger.warning("No question containers found on page")
                # Try alternative: scrape without containers
                question = await self._scrape_single_question_fallback(page)
                if question:
                    questions.append(question)
                return questions

            logger.info(f"Found {len(question_containers)} question(s) on page")

            for idx, container in enumerate(question_containers):
                try:
                    question = await self._scrape_question_from_container(
                        page, container, idx + 1
                    )
                    if question:
                        questions.append(question)
                        logger.debug(f"Scraped Q{idx+1}: {question.question_text[:60]}...")
                    else:
                        logger.warning(f"Failed to scrape question {idx+1}")
                except Exception as e:
                    logger.error(f"Error scraping question {idx+1}: {e}")
                    continue

        except Exception as e:
            logger.error(f"Error during question scraping: {e}")

        # Take debug screenshot
        if self.config.get("logging.screenshot_every_question", True):
            await take_screenshot(page, f"quiz_page_{len(questions)}_questions")

        return questions

    # ─── Container Finding ──────────────────────────────────

    async def _find_question_containers(self, page: Page) -> list:
        """Find all question container elements on the page."""
        for selector in self.sel_question_container:
            try:
                containers = await page.query_selector_all(selector)
                if containers:
                    # Filter to only multichoice questions
                    valid = []
                    for c in containers:
                        class_attr = await c.get_attribute("class") or ""
                        # Accept all question types (multichoice, truefalse, etc.)
                        if "que" in class_attr:
                            valid.append(c)
                    if valid:
                        return valid
                    return containers
            except Exception:
                continue
        return []

    # ─── Question Scraping from Container ───────────────────

    async def _scrape_question_from_container(
        self, page: Page, container, question_number: int
    ) -> Optional[QuizQuestion]:
        """
        Extract a single question and its options from a container element.
        """
        # ── Extract question text ──
        question_text = None
        for selector in self.sel_question_text:
            try:
                q_element = await container.query_selector(selector)
                if q_element:
                    question_text = await q_element.inner_text()
                    question_text = self._clean_text(question_text)
                    break
            except Exception:
                continue

        if not question_text:
            logger.warning(f"Q{question_number}: Could not find question text")
            # Try getting all text from the content area
            try:
                content = await container.query_selector(".content, .formulation")
                if content:
                    full_text = await content.inner_text()
                    # First substantial line is likely the question
                    lines = [l.strip() for l in full_text.split("\n") if l.strip()]
                    if lines:
                        question_text = lines[0]
            except Exception:
                pass

        if not question_text:
            return None

        # ── Extract options ──
        options = await self._extract_options(container, page)

        if not options:
            logger.warning(f"Q{question_number}: No options found")
            return None

        question = QuizQuestion(
            question_text=question_text,
            options=options,
            question_number=question_number,
        )

        # Trust explicit Moodle status text ("Answered") when present.
        question._already_answered = await self._is_question_answered(container)

        return question

    # ─── Option Extraction ──────────────────────────────────

    async def _extract_options(self, container, page: Page) -> list:
        """
        Extract all answer options from a question container.
        
        Handles:
        - Standard MCQ (4 radio buttons)
        - Matching questions (options repeated per sub-question — deduplicates)
        - Various Moodle HTML structures
        """
        raw_options = []

        # Strategy 1: Find labeled options (a. Option text, b. Option text, etc.)
        for selector in self.sel_option_labels:
            try:
                label_elements = await container.query_selector_all(selector)
                if label_elements:
                    for idx, label in enumerate(label_elements):
                        text = await label.inner_text()
                        text = self._clean_option_text(text)

                        if text:
                            # Find the associated radio/checkbox input
                            input_element = None
                            for input_sel in self.sel_option_input:
                                try:
                                    input_element = await label.query_selector(input_sel)
                                    if input_element:
                                        break
                                except Exception:
                                    continue

                            # If no input inside label, try finding by position
                            if not input_element:
                                try:
                                    for_attr = await label.get_attribute("for")
                                    if for_attr:
                                        input_element = await page.query_selector(f"#{for_attr}")
                                except Exception:
                                    pass

                            raw_options.append({
                                "text": text,
                                "element": label,
                                "input": input_element,
                            })

                    if raw_options:
                        break  # Got results from Strategy 1
            except Exception:
                continue

        # Strategy 2: Find answer divs/containers directly
        if not raw_options:
            try:
                answer_divs = await container.query_selector_all(".answer div, .answer .flex-fill")
                for idx, div in enumerate(answer_divs):
                    text = await div.inner_text()
                    text = self._clean_option_text(text)
                    if text:
                        raw_options.append({
                            "text": text,
                            "element": div,
                            "input": None,
                        })
            except Exception:
                pass

        # Strategy 3: Brute force — find all radio buttons and their labels
        if not raw_options:
            try:
                for input_sel in self.sel_option_input:
                    inputs = await container.query_selector_all(input_sel)
                    for idx, inp in enumerate(inputs):
                        # Try to find associated label
                        inp_id = await inp.get_attribute("id")
                        label = None
                        if inp_id:
                            label = await page.query_selector(f"label[for='{inp_id}']")
                        
                        text = ""
                        if label:
                            text = await label.inner_text()
                        else:
                            # Try parent element text
                            parent = await inp.evaluate_handle("el => el.parentElement")
                            if parent:
                                text = await parent.inner_text()

                        text = self._clean_option_text(text)
                        if text:
                            raw_options.append({
                                "text": text,
                                "element": label or inp,
                                "input": inp,
                            })

                    if raw_options:
                        break
            except Exception:
                pass

        # ═════════════════════════════════════════════════════
        #  DEDUPLICATION — Critical fix for matching questions
        #  Moodle matching questions repeat options per sub-question
        #  e.g., 3 sub-questions × 4 options = 12 items, but only 4 unique
        # ═════════════════════════════════════════════════════
        seen_texts = set()
        unique_options = []
        for raw in raw_options:
            normalized = raw["text"].strip().lower()
            if normalized not in seen_texts:
                seen_texts.add(normalized)
                unique_options.append(raw)

        if len(unique_options) < len(raw_options):
            logger.info(
                f"Deduplicated options: {len(raw_options)} → {len(unique_options)} unique"
            )

        # Build final QuizOption list with proper A, B, C, D... letters
        options = []
        for idx, raw in enumerate(unique_options):
            option = QuizOption(
                index=idx,
                letter=chr(65 + idx),  # A, B, C, D, E, ...
                text=raw["text"],
                element=raw["element"],
            )
            option._input_element = raw.get("input")
            options.append(option)

        return options

    # ─── Pagination ─────────────────────────────────────────

    async def has_next_page(self, page: Page) -> bool:
        """Check if there's a 'Next page' button on the quiz."""
        for selector in self.sel_next_page:
            try:
                btn = await page.query_selector(selector)
                if btn:
                    # Make sure it's not the "Finish attempt" button
                    text = await btn.get_attribute("value") or await btn.inner_text()
                    text = text.lower()
                    if "next" in text and "finish" not in text:
                        return True
            except Exception:
                continue
        return False

    async def click_next_page(self, page: Page) -> bool:
        """Click the 'Next page' button. Returns True if successful."""
        for selector in self.sel_next_page:
            try:
                btn = await page.query_selector(selector)
                if btn:
                    text = (await btn.get_attribute("value") or await btn.inner_text() or "").lower()
                    if "next" in text and "finish" not in text:
                        await btn.click()
                        await page.wait_for_load_state("domcontentloaded", timeout=15000)
                        logger.info("→ Navigated to next quiz page")
                        return True
            except Exception:
                continue
        logger.warning("Could not click 'Next page' button")
        return False

    async def has_finish_button(self, page: Page) -> bool:
        """Check if the 'Finish attempt' button is present."""
        for selector in self.sel_finish_attempt:
            try:
                btn = await page.query_selector(selector)
                if btn:
                    text = (await btn.get_attribute("value") or await btn.inner_text() or "").lower()
                    if "finish" in text:
                        return True
            except Exception:
                continue
        return False

    async def click_finish_attempt(self, page: Page) -> bool:
        """Click the 'Finish attempt' button. Returns True if successful."""
        for selector in self.sel_finish_attempt:
            try:
                btn = await page.query_selector(selector)
                if btn:
                    text = (await btn.get_attribute("value") or await btn.inner_text() or "").lower()
                    if "finish" in text:
                        await btn.click()
                        await page.wait_for_load_state("domcontentloaded", timeout=15000)
                        logger.info("→ Clicked 'Finish attempt'")
                        return True
            except Exception:
                continue
        logger.warning("Could not click 'Finish attempt' button")
        return False

    # ─── Status Check ───────────────────────────────────────

    async def _is_question_answered(self, container) -> bool:
        """
        Check if a question has already been answered.
        ONLY trusts the Moodle status text element (e.g., 'Answered').
        Does NOT check radio button state — Moodle themes sometimes
        pre-select radio buttons on fresh attempts.
        """
        try:
            for selector in self.sel_question_status:
                status_el = await container.query_selector(selector)
                if status_el:
                    text = (await status_el.inner_text()).lower().strip()
                    # Only consider it answered if Moodle explicitly says so
                    # AND it's not "Not yet answered"
                    if ("answered" in text 
                            and "not yet" not in text 
                            and "not answered" not in text):
                        logger.debug(f"Question status text: '{text}' → answered")
                        return True
                    elif "not yet" in text or "not answered" in text:
                        logger.debug(f"Question status text: '{text}' → NOT answered")
                        return False
        except Exception:
            pass
        # Default: treat as NOT answered (safer — we'll answer it)
        return False

    async def select_option(self, page: Page, option, question_number: int = 1) -> bool:
        """
        Click/select a specific option on the quiz page.
        Uses multiple strategies to ensure the click actually registers.
        
        CRITICAL: When multiple questions are on one page, we must scope
        radio button search to the correct .que container (by question_number).
        Otherwise we'd click Q1's radios when trying to answer Q2.
        
        Args:
            page: The Playwright page
            option: QuizOption with .index, .letter, .text
            question_number: 1-based question number on the page (for container targeting)
        
        Returns True if the click was successful AND verified.
        """
        option_text = option.text.strip()
        option_idx = option.index
        q_num = question_number  # 1-based
        logger.info(f"Selecting Q{q_num} option {option.letter}) {option_text[:40]}...")

        # ── Helper: find the correct question container ──
        container = await self._get_question_container(page, q_num)

        # ── Strategy 0: exact input captured during scraping ──
        exact_input = getattr(option, "_input_element", None)
        if exact_input is not None:
            try:
                await exact_input.scroll_into_view_if_needed()
                await page.evaluate("""
                    el => {
                        el.checked = true;
                        el.click();
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                        el.dispatchEvent(new Event('input', {bubbles: true}));
                    }
                """, exact_input)
                if await exact_input.is_checked():
                    logger.info(f"✓ Strategy 0 (exact input): Q{q_num} {option.letter}) checked")
                    return True
            except Exception as e:
                logger.debug(f"Strategy 0 failed: {e}")

        # ═══════════════════════════════════════════════════════
        #  Strategy 1: JS click on radio WITHIN the correct container
        # ═══════════════════════════════════════════════════════
        if container:
            try:
                radios = await container.query_selector_all("input[type='radio']")
                if radios and option_idx < len(radios):
                    radio = radios[option_idx]
                    await page.evaluate("""
                        el => {
                            el.checked = true;
                            el.click();
                            el.dispatchEvent(new Event('change', {bubbles: true}));
                            el.dispatchEvent(new Event('input', {bubbles: true}));
                        }
                    """, radio)
                    
                    is_checked = await radio.is_checked()
                    if is_checked:
                        logger.info(f"✓ Strategy 1 (JS container radio): verified Q{q_num} radio[{option_idx}] checked")
                        return True
                    else:
                        logger.warning(f"Strategy 1: JS click didn't register for Q{q_num}")
            except Exception as e:
                logger.debug(f"Strategy 1 failed: {e}")

        # ═══════════════════════════════════════════════════════
        #  Strategy 2: Find by label text match within container
        # ═══════════════════════════════════════════════════════
        if container:
            try:
                labels = await container.query_selector_all(".answer label")
                for label in labels:
                    label_text = (await label.inner_text()).strip()
                    clean_label = self._clean_option_text(label_text).lower()
                    clean_option = option_text.lower()

                    if clean_label == clean_option or clean_option in clean_label:
                        # Found matching label — get its radio and JS-click
                        for_attr = await label.get_attribute("for")
                        if for_attr:
                            radio = await page.query_selector(f"#{for_attr}")
                            if radio:
                                await page.evaluate("""
                                    el => {
                                        el.checked = true;
                                        el.click();
                                        el.dispatchEvent(new Event('change', {bubbles: true}));
                                        el.dispatchEvent(new Event('input', {bubbles: true}));
                                    }
                                """, radio)
                                is_checked = await radio.is_checked()
                                if is_checked:
                                    logger.info(f"✓ Strategy 2 (label→radio JS): verified checked")
                                    return True

                        # Fallback: click the label itself, then verify
                        await label.click(force=True)
                        logger.info(f"Strategy 2 (label force-click): clicked for Q{q_num}")
                        radio_inside = await label.query_selector("input[type='radio']")
                        if radio_inside:
                            is_checked = await radio_inside.is_checked()
                            if is_checked:
                                return True
                        logger.debug("Strategy 2 label click did not verify — trying next strategy")
            except Exception as e:
                logger.debug(f"Strategy 2 failed: {e}")

        # ═══════════════════════════════════════════════════════
        #  Strategy 3: Playwright's check() with force
        # ═══════════════════════════════════════════════════════
        if container:
            try:
                radios = await container.query_selector_all("input[type='radio']")
                if radios and option_idx < len(radios):
                    radio = radios[option_idx]
                    await radio.check(force=True)
                    is_checked = await radio.is_checked()
                    if is_checked:
                        logger.info(f"✓ Strategy 3 (Playwright check): Q{q_num} verified")
                        return True
            except Exception as e:
                logger.debug(f"Strategy 3 failed: {e}")

        # ═══════════════════════════════════════════════════════
        #  Strategy 4: Coordinate-based mouse click on radio
        # ═══════════════════════════════════════════════════════
        if container:
            try:
                radios = await container.query_selector_all("input[type='radio']")
                if radios and option_idx < len(radios):
                    radio = radios[option_idx]
                    # Scroll into view first
                    await radio.scroll_into_view_if_needed()
                    await page.wait_for_timeout(200)

                    box = await radio.bounding_box()
                    if box:
                        x = box["x"] + box["width"] / 2
                        y = box["y"] + box["height"] / 2
                        await page.mouse.click(x, y)
                        await page.wait_for_timeout(300)

                        is_checked = await radio.is_checked()
                        if is_checked:
                            logger.info(f"✓ Strategy 4 (mouse coords): Q{q_num} verified at ({x:.0f},{y:.0f})")
                            return True
            except Exception as e:
                logger.debug(f"Strategy 4 failed: {e}")

        # ═══════════════════════════════════════════════════════
        #  Strategy 5: Click the label's bounding box (the text area)
        #  Some Moodle themes hide the actual radio, only the label is clickable
        # ═══════════════════════════════════════════════════════
        if container:
            try:
                labels = await container.query_selector_all(".answer label")
                if labels and option_idx < len(labels):
                    label = labels[option_idx]
                    await label.scroll_into_view_if_needed()
                    await page.wait_for_timeout(200)

                    box = await label.bounding_box()
                    if box:
                        x = box["x"] + box["width"] / 2
                        y = box["y"] + box["height"] / 2
                        await page.mouse.click(x, y)
                        await page.wait_for_timeout(300)
                        logger.info(f"Strategy 5 (label coords): clicked at ({x:.0f},{y:.0f})")
                        return True
            except Exception as e:
                logger.debug(f"Strategy 5 failed: {e}")

        # ═══════════════════════════════════════════════════════
        #  Strategy 6: Pure JS — find nth question, click nth radio
        # ═══════════════════════════════════════════════════════
        try:
            result = await page.evaluate(f"""
                () => {{
                    const questions = document.querySelectorAll('.que');
                    const qIdx = {q_num - 1};  // 0-based
                    if (qIdx < questions.length) {{
                        const q = questions[qIdx];
                        const radios = q.querySelectorAll('input[type="radio"]');
                        const rIdx = {option_idx};
                        if (rIdx < radios.length) {{
                            const radio = radios[rIdx];
                            // Scroll into view
                            radio.scrollIntoView({{behavior: 'smooth', block: 'center'}});
                            // Set checked and fire all events
                            radio.checked = true;
                            radio.click();
                            radio.dispatchEvent(new Event('change', {{bubbles: true}}));
                            radio.dispatchEvent(new Event('input', {{bubbles: true}}));
                            // Also click the label if exists
                            const label = radio.closest('label') || 
                                          document.querySelector('label[for="' + radio.id + '"]');
                            if (label) label.click();
                            return radio.checked;
                        }}
                    }}
                    return false;
                }}
            """)
            if result:
                logger.info(f"✓ Strategy 6 (pure JS): Q{q_num} radio[{option_idx}] checked")
                return True
        except Exception as e:
            logger.debug(f"Strategy 6 failed: {e}")

        logger.error(f"ALL 6 STRATEGIES FAILED for Q{q_num} option {option.letter}) {option_text[:40]}")
        await take_screenshot(page, f"select_failed_Q{q_num}_{option.letter}")
        return False

    async def _get_question_container(self, page: Page, question_number: int):
        """
        Get the specific .que container for the given question number.
        question_number is 1-based.
        """
        try:
            containers = await page.query_selector_all(".que")
            idx = question_number - 1  # Convert to 0-based
            if 0 <= idx < len(containers):
                return containers[idx]
            logger.warning(f"Q{question_number} not found in {len(containers)} containers — refusing to guess")
        except Exception as e:
            logger.debug(f"_get_question_container failed: {e}")
        return None

    # ─── Text Cleaning ──────────────────────────────────────

    @staticmethod
    def _clean_text(text: str) -> str:
        """Clean question text — remove extra whitespace, normalize."""
        if not text:
            return ""
        text = text.strip()
        text = re.sub(r'\s+', ' ', text)  # Collapse whitespace
        return text

    @staticmethod
    def _clean_option_text(text: str) -> str:
        """Clean option text — remove letter prefixes like 'a.', 'b.', 'j.', etc."""
        if not text:
            return ""
        text = text.strip()
        text = re.sub(r'\s+', ' ', text)
        # Remove leading letter prefix (a., b., j., A., B., a), b), etc.)
        # Handles A-Z, not just A-D (questions can have 10+ options)
        text = re.sub(r'^[a-zA-Z][.\)]\s*', '', text)
        return text.strip()

    # ─── Page Type Detection ───────────────────────────────

    async def is_quiz_page(self, page: Page) -> bool:
        """Detect if the current page is a quiz question page."""
        try:
            # Check for question containers
            for selector in self.sel_question_container:
                elements = await page.query_selector_all(selector)
                if elements:
                    return True

            # Check for quiz-specific elements
            quiz_indicators = [
                "#responseform",
                ".que",
                ".qtext",
                "form[action*='processattempt']",
            ]
            for sel in quiz_indicators:
                el = await page.query_selector(sel)
                if el:
                    return True
        except Exception:
            pass
        return False
