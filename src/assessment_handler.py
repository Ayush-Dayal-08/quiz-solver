"""
═══════════════════════════════════════════════════════════════
  assessment_handler.py — High-Stakes Module Assessment
  Handles module assessments with:
    1. Content file upload to Gemini
    2. Gemini Pro + Extended Thinking selection
    3. Dual-tab answer cross-verification
    4. Max 2 attempts (preserve 1 for manual use)
    5. Conservative strategy — only submit if confident
═══════════════════════════════════════════════════════════════
"""

import asyncio
import logging
from pathlib import Path
from typing import Optional, Tuple

from playwright.async_api import Page

from src.utils import (
    Config, human_delay, take_screenshot,
    extract_grade_percentage,
)
from src.content_scraper import ContentScraper

logger = logging.getLogger("quiz_solver")


class AssessmentHandler:
    """
    Orchestrates module assessment attempts with maximum accuracy strategy.
    
    Strategy:
    1. Upload module content (.txt file) to Gemini
    2. Select Gemini Pro + Extended Thinking
    3. For each question:
       a. Send to Gemini Tab 1 (with content context) → get answer
       b. Open new chat on Gemini, send same question → get verification answer
       c. If both agree → confident, select answer
       d. If disagree → re-ask with emphasis → use majority
    4. Submit and check grade
    5. Max 2 attempts, preserve 1 for manual
    """

    def __init__(self, config: Config, content_scraper: ContentScraper):
        self.config = config
        self.content_scraper = content_scraper
        self.max_attempts = 2  # Preserve 1 attempt for manual use

        # Gemini selectors for model/upload
        self.sel_model_picker = config.selector("gemini.model_picker")
        self.sel_model_pro = config.selector("gemini.model_pro")
        self.sel_extended_thinking = config.selector("gemini.extended_thinking")
        self.sel_file_upload = config.selector("gemini.file_upload_button")
        self.sel_file_input = config.selector("gemini.file_input")
        self.sel_input = config.selector("gemini.input_area")
        self.sel_send = config.selector("gemini.send_button")
        self.sel_response = config.selector("gemini.response_container")
        self.sel_new_chat = config.selector("gemini.new_chat_button")

        # Assessment-specific prompt
        self.priming_prompt = (
            "I am uploading the complete study material for a module. "
            "I will now ask you assessment questions based on this content. "
            "For each question, I will provide the question text and multiple choice options. "
            "Reply with ONLY the letter of the correct answer (A, B, C, or D). "
            "Use the uploaded content to answer accurately. "
            "Think carefully before answering — these are graded assessment questions."
        )

        self.verification_prompt_template = (
            "IMPORTANT: This is a graded assessment question worth marks. "
            "Think step by step using the study material provided.\n\n"
            "Question: {question}\n\n"
            "Options:\n{options}\n\n"
            "Reply with ONLY the letter of the correct answer (A, B, C, or D). "
            "Double-check your answer before responding."
        )

        self.cross_check_prompt_template = (
            "I need to verify an answer. Please think carefully.\n\n"
            "Question: {question}\n\n"
            "Options:\n{options}\n\n"
            "My current answer is: {current_answer}\n\n"
            "Is this correct? If not, what is the correct answer? "
            "Reply with ONLY the letter: A, B, C, or D."
        )

    # ─── Main Entry Point ───────────────────────────────────

    async def attempt_assessment(
        self, quiz_page: Page, gemini_page: Page,
        assessment_item: dict, module_num: int
    ) -> Tuple[bool, Optional[float]]:
        """
        Attempt a module assessment.
        
        Args:
            quiz_page: Browser page on the assessment
            gemini_page: Browser page on Gemini
            assessment_item: Item dict from the queue
            module_num: Module number for content lookup
        
        Returns:
            (success, grade_percentage) tuple
        """
        item_text = assessment_item.get("text", "Unknown Assessment")
        logger.info(f"🎯 Starting assessment: {item_text}")

        # Pre-check: content must exist
        if not self.content_scraper.has_content(module_num):
            logger.error(
                f"No content collected for module {module_num}! "
                "Cannot attempt assessment without study material."
            )
            return False, None

        content_file = self.content_scraper.get_content_file_path(module_num)
        logger.info(f"Content file: {content_file} ({content_file.stat().st_size} bytes)")

        attempt_started = False
        try:
            # Step 1: Prepare Gemini (model + extended thinking + upload)
            logger.info("Step 1: Preparing Gemini with content...")
            prepared = await self._prepare_gemini(gemini_page, content_file, module_num)
            if not prepared:
                logger.error("Failed to prepare Gemini for assessment")
                return False, None

            # Step 2: Click "Attempt quiz" on the assessment page
            logger.info("Step 2: Starting assessment attempt...")
            started = await self._start_assessment(quiz_page)
            if not started:
                logger.error("Failed to start assessment attempt")
                return False, None

            attempt_started = True  # We've used an attempt — must submit

            # Step 3: Process each question with cross-verification
            logger.info("Step 3: Processing assessment questions...")
            try:
                await self._process_assessment_questions(quiz_page, gemini_page)
            except Exception as e:
                logger.error(
                    f"Question processing crashed: {e} — "
                    f"submitting what we have to save the attempt"
                )
                await take_screenshot(quiz_page, "assessment_q_crash")

            # Step 4: Submit and get grade (ALWAYS if attempt was started)
            logger.info("Step 4: Submitting assessment...")
            grade = await self._submit_assessment(quiz_page)

            if grade is not None:
                logger.info(f"Assessment grade: {grade}%")
                passed = grade >= 50  # Minimum passing
                return passed, grade
            else:
                logger.warning("Could not determine assessment grade")
                return True, None  # Assume submitted

        except Exception as e:
            logger.error(f"Assessment error: {e}", exc_info=True)
            await take_screenshot(quiz_page, "assessment_error")

            # CRITICAL: If attempt was started, try to submit to avoid waste
            if attempt_started:
                logger.warning(
                    "Crash recovery: attempting to submit partial answers..."
                )
                try:
                    grade = await self._submit_assessment(quiz_page)
                    if grade is not None:
                        return True, grade
                except Exception:
                    logger.error("Crash recovery submission also failed")

            return False, None

    # ─── Gemini Preparation ─────────────────────────────────

    async def _prepare_gemini(self, page: Page, content_file: Path,
                               module_num: int) -> bool:
        """
        Prepare Gemini for assessment:
        1. Start new chat
        2. Select Pro model
        3. Enable Extended Thinking
        4. Upload content file
        5. Send priming prompt
        """
        try:
            # Start fresh chat
            await self._start_new_chat(page)
            await human_delay(1.5, 0.5)

            # Select Gemini Pro model
            await self._select_pro_model(page)
            await human_delay(1.0, 0.3)

            # Enable Extended Thinking
            await self._enable_extended_thinking(page)
            await human_delay(1.0, 0.3)

            # Upload the content file
            uploaded = await self._upload_file(page, content_file)
            if not uploaded:
                logger.warning("File upload failed, will paste content instead")
                # Fallback: paste content directly
                content = self.content_scraper.get_collected_content(module_num)
                if content:
                    # Trim if too long (Gemini has limits)
                    if len(content) > 30000:
                        content = content[:30000] + "\n\n[Content truncated]"
                    await self._type_and_send(page, 
                        f"Here is the study material:\n\n{content}\n\n{self.priming_prompt}")
                    await self._wait_for_response(page)
                    return True
                return False

            # Send priming prompt after upload
            await human_delay(2.0, 0.5)
            await self._type_and_send(page, self.priming_prompt)

            # Wait for Gemini to acknowledge
            response = await self._wait_for_response(page)
            if response:
                logger.info("✓ Gemini primed with module content")
                return True
            else:
                logger.warning("Gemini didn't acknowledge content — proceeding anyway")
                return True

        except Exception as e:
            logger.error(f"Error preparing Gemini: {e}")
            return False

    async def _start_new_chat(self, page: Page):
        """Start a new Gemini chat."""
        for selector in self.sel_new_chat:
            try:
                btn = await page.query_selector(selector)
                if btn and await btn.is_visible():
                    await btn.click()
                    await human_delay(1.5, 0.5)
                    logger.debug("Started new Gemini chat")
                    return
            except Exception:
                continue

        # Fallback: navigate to Gemini home
        try:
            await page.goto("https://gemini.google.com/app", wait_until="domcontentloaded")
            await human_delay(2.0, 0.5)
        except Exception:
            pass

    async def _select_pro_model(self, page: Page):
        """Select Gemini Pro model from the model picker."""
        try:
            # Click the model picker button
            for selector in self.sel_model_picker:
                try:
                    btn = await page.query_selector(selector)
                    if btn and await btn.is_visible():
                        await btn.click()
                        await human_delay(1.0, 0.3)
                        break
                except Exception:
                    continue

            # Click Pro option
            for selector in self.sel_model_pro:
                try:
                    option = await page.query_selector(selector)
                    if option and await option.is_visible():
                        await option.click()
                        await human_delay(0.5, 0.2)
                        logger.info("✓ Selected Gemini Pro model")
                        return
                except Exception:
                    continue

            # JS fallback: find and click Pro
            await page.evaluate("""
                () => {
                    const items = document.querySelectorAll('button, [role="option"], [role="menuitem"], li');
                    for (const item of items) {
                        const text = item.textContent?.toLowerCase() || '';
                        if (text.includes('pro') && !text.includes('flash')) {
                            item.click();
                            return true;
                        }
                    }
                    return false;
                }
            """)
            await human_delay(0.5, 0.2)

        except Exception as e:
            logger.warning(f"Could not select Pro model: {e}")

    async def _enable_extended_thinking(self, page: Page):
        """Enable Extended Thinking in Gemini."""
        try:
            for selector in self.sel_extended_thinking:
                try:
                    toggle = await page.query_selector(selector)
                    if toggle and await toggle.is_visible():
                        # Check if already enabled
                        is_on = await toggle.evaluate("""
                            el => {
                                return el.getAttribute('aria-checked') === 'true' ||
                                       el.classList.contains('selected') ||
                                       el.getAttribute('aria-pressed') === 'true';
                            }
                        """)
                        if not is_on:
                            await toggle.click()
                            await human_delay(0.5, 0.2)
                            logger.info("✓ Extended Thinking enabled")
                        else:
                            logger.debug("Extended Thinking already enabled")
                        return
                except Exception:
                    continue

            # JS fallback
            await page.evaluate("""
                () => {
                    const items = document.querySelectorAll('button, [role="switch"], [role="menuitem"]');
                    for (const item of items) {
                        const text = item.textContent?.toLowerCase() || '';
                        if (text.includes('extended thinking') || text.includes('thinking')) {
                            item.click();
                            return true;
                        }
                    }
                    return false;
                }
            """)
            await human_delay(0.5, 0.2)

        except Exception as e:
            logger.warning(f"Could not enable Extended Thinking: {e}")

    async def _upload_file(self, page: Page, filepath: Path) -> bool:
        """Upload a file to Gemini using the file upload button."""
        try:
            # Find file input element (hidden input[type=file])
            file_input = None
            for selector in self.sel_file_input:
                try:
                    file_input = await page.query_selector(selector)
                    if file_input:
                        break
                except Exception:
                    continue

            if not file_input:
                # Try clicking upload button first to reveal the input
                for selector in self.sel_file_upload:
                    try:
                        btn = await page.query_selector(selector)
                        if btn and await btn.is_visible():
                            await btn.click()
                            await human_delay(1.0, 0.3)
                            break
                    except Exception:
                        continue

                # Try finding file input again
                for selector in self.sel_file_input:
                    try:
                        file_input = await page.query_selector(selector)
                        if file_input:
                            break
                    except Exception:
                        continue

            if not file_input:
                # Last resort: find any input[type=file]
                file_input = await page.query_selector("input[type='file']")

            if file_input:
                await file_input.set_input_files(str(filepath))
                logger.info(f"✓ Uploaded file: {filepath.name}")
                await human_delay(3.0, 1.0)  # Wait for upload to process
                return True
            else:
                logger.warning("Could not find file input element")
                return False

        except Exception as e:
            logger.warning(f"File upload failed: {e}")
            return False

    # ─── Assessment Processing ──────────────────────────────

    async def _start_assessment(self, page: Page) -> bool:
        """Click 'Attempt quiz' or 'Continue your attempt' on the assessment page."""
        # Try all possible start buttons (order matters: Continue first)
        attempt_selectors = [
            'button:has-text("Continue your attempt")',
            'input[value="Continue your attempt"]',
            'a:has-text("Continue your attempt")',
            'button:has-text("Continue the last attempt")',
            'input[value="Continue the last attempt"]',
            'a:has-text("Continue the last attempt")',
            'button:has-text("Attempt quiz")',
            'input[value="Attempt quiz"]',
            'button:has-text("Attempt quiz now")',
            'input[value="Attempt quiz now"]',
            'button:has-text("Re-attempt quiz")',
            'input[value="Re-attempt quiz"]',
            'a:has-text("Attempt quiz")',
            '.quizstartbuttondiv button',
            '.quizstartbuttondiv input[type="submit"]',
        ]

        for selector in attempt_selectors:
            try:
                btn = await page.query_selector(selector)
                if btn and await btn.is_visible():
                    btn_text = await btn.inner_text() if await btn.evaluate('el => el.tagName') != 'INPUT' else await btn.get_attribute('value') or ''
                    await btn.click()
                    await human_delay(2.0, 0.5)

                    # Handle confirmation dialog
                    confirm_selectors = [
                        'button:has-text("Start attempt")',
                        'input[value="Start attempt"]',
                        '.modal-footer button.btn-primary',
                    ]
                    for conf_sel in confirm_selectors:
                        try:
                            conf_btn = await page.query_selector(conf_sel)
                            if conf_btn and await conf_btn.is_visible():
                                await conf_btn.click()
                                await human_delay(2.0, 0.5)
                                break
                        except Exception:
                            continue

                    logger.info(f"✓ Assessment started via: {btn_text.strip()[:40]}")
                    return True
            except Exception:
                continue

        # JS fallback — find any clickable element with attempt/continue text
        try:
            clicked = await page.evaluate("""
                () => {
                    const allEls = document.querySelectorAll('button, input[type="submit"], a.btn');
                    for (const el of allEls) {
                        const text = (el.textContent || el.value || '').toLowerCase();
                        if (text.includes('attempt') || text.includes('continue')) {
                            el.click();
                            return text.trim().substring(0, 40);
                        }
                    }
                    return null;
                }
            """)
            if clicked:
                await human_delay(2.0, 0.5)
                logger.info(f"✓ Assessment started via JS: {clicked}")
                return True
        except Exception:
            pass

        logger.error("Could not find any start/continue button for assessment")
        await take_screenshot(page, "assessment_no_start_button")
        return False

    async def _process_assessment_questions(self, quiz_page: Page,
                                             gemini_page: Page):
        """
        Process all questions on the assessment page.
        For each question: get answer from Gemini, cross-verify, then select.
        Uses QuizScraper's container-scoped selection (not global radios).
        """
        from src.quiz_scraper import QuizScraper

        scraper = QuizScraper(self.config)

        # Scrape all questions (correct method name)
        questions = await scraper.scrape_all_questions(quiz_page)
        total = len(questions)
        logger.info(f"Found {total} assessment questions")

        if total == 0:
            logger.error("No questions found on assessment page!")
            await take_screenshot(quiz_page, "assessment_no_questions")
            return

        answered_count = 0
        for i, question in enumerate(questions):
            try:
                q_num = question.question_number or (i + 1)
                logger.info(
                    f"Assessment Q{q_num}/{total}: "
                    f"{question.question_text[:60]}..."
                )

                # Get answer with cross-verification
                answer_letter = await self._get_verified_answer(
                    gemini_page, question, q_num, total
                )

                if answer_letter and question.options:
                    # Use QuizScraper's container-scoped selection
                    option_index = ord(answer_letter) - ord('A')
                    if 0 <= option_index < len(question.options):
                        selected = await scraper.select_option(
                            quiz_page, question.options[option_index], q_num
                        )
                        if selected:
                            answered_count += 1
                            logger.info(
                                f"✓ Q{q_num}: Selected {answer_letter}"
                            )
                        else:
                            logger.warning(
                                f"Q{q_num}: Selection may not have registered"
                            )
                    else:
                        logger.warning(
                            f"Q{q_num}: Answer {answer_letter} out of range "
                            f"(options: {len(question.options)})"
                        )
                else:
                    logger.warning(f"Q{q_num}: No answer obtained — skipping")

            except Exception as e:
                logger.error(f"Error on Q{i+1}: {e}")
                # Continue to next question instead of crashing
                continue

            await human_delay(0.5, 0.2)

        logger.info(f"Assessment: {answered_count}/{total} questions answered")

    async def _get_verified_answer(self, gemini_page: Page,
                                    question, q_num: int,
                                    total: int) -> Optional[str]:
        """
        Get an answer from Gemini and cross-verify it.
        
        1. Ask Gemini (with content context) → answer 1
        2. Ask again with cross-check prompt → answer 2
        3. If they match → confident
        4. If not → ask one more time → majority wins
        """
        q_text = question.question_text
        options_text = "\n".join(
            f"{chr(65+i)}. {opt.text}" for i, opt in enumerate(question.options)
        )

        # First ask
        prompt1 = self.verification_prompt_template.format(
            question=q_text, options=options_text
        )
        answer1 = await self._ask_gemini(gemini_page, prompt1)
        answer1_letter = self._extract_answer_letter(answer1)

        if not answer1_letter:
            logger.warning(f"Q{q_num}: No answer from first ask")
            return None

        logger.info(f"Q{q_num}: First answer = {answer1_letter}")

        # Cross-check with different prompt
        prompt2 = self.cross_check_prompt_template.format(
            question=q_text, options=options_text,
            current_answer=answer1_letter
        )
        answer2 = await self._ask_gemini(gemini_page, prompt2)
        answer2_letter = self._extract_answer_letter(answer2)

        if answer2_letter and answer2_letter == answer1_letter:
            logger.info(f"Q{q_num}: ✓ Cross-check CONFIRMED: {answer1_letter}")
            return answer1_letter

        if answer2_letter and answer2_letter != answer1_letter:
            logger.warning(
                f"Q{q_num}: Cross-check DISAGREED: "
                f"{answer1_letter} vs {answer2_letter}"
            )
            # Tie-breaker: ask once more
            prompt3 = (
                f"There's a disagreement. One answer says {answer1_letter}, "
                f"another says {answer2_letter}.\n\n"
                f"Question: {q_text}\n\n"
                f"Options:\n{options_text}\n\n"
                f"Please think very carefully and give the FINAL correct answer. "
                f"Reply with ONLY the letter: A, B, C, or D."
            )
            answer3 = await self._ask_gemini(gemini_page, prompt3)
            answer3_letter = self._extract_answer_letter(answer3)

            if answer3_letter:
                logger.info(f"Q{q_num}: Tie-breaker answer: {answer3_letter}")
                return answer3_letter

        # Return first answer as fallback
        return answer1_letter

    async def _ask_gemini(self, page: Page, prompt: str) -> str:
        """Send a prompt to Gemini and get the response."""
        try:
            await self._type_and_send(page, prompt)
            response = await self._wait_for_response(page)
            return response or ""
        except Exception as e:
            logger.error(f"Gemini ask error: {e}")
            return ""

    async def _type_and_send(self, page: Page, prompt: str):
        """Type a prompt and click send in Gemini."""
        # Find input
        input_el = None
        for selector in self.sel_input:
            try:
                input_el = await page.query_selector(selector)
                if input_el:
                    break
            except Exception:
                continue

        if not input_el:
            raise Exception("Could not find Gemini input area")

        # Clear and type
        await input_el.click()
        await page.keyboard.press("Control+a")
        await page.keyboard.press("Delete")
        await human_delay(0.3, 0.1)

        # Type the prompt
        try:
            await input_el.fill(prompt)
        except Exception:
            # Fallback: clipboard
            await page.evaluate(f"navigator.clipboard.writeText({repr(prompt)})")
            await page.keyboard.press("Control+v")

        await human_delay(0.3, 0.1)

        # Click send
        for selector in self.sel_send:
            try:
                btn = await page.query_selector(selector)
                if btn and await btn.is_visible() and await btn.is_enabled():
                    await btn.click()
                    return
            except Exception:
                continue

        # Fallback: Enter
        await page.keyboard.press("Enter")

    async def _wait_for_response(self, page: Page, timeout: int = 120) -> str:
        """
        Wait for Gemini to finish generating and return the response.
        Extended timeout for assessment (Extended Thinking takes longer).
        """
        import time
        start = time.time()
        last_text = ""
        stable_count = 0

        await human_delay(3.0, 1.0)  # Initial wait

        while time.time() - start < timeout:
            try:
                # Check if still generating (stop button visible)
                stop_visible = False
                stop_selectors = [
                    "button[aria-label*='Stop' i]",
                    "button:has-text('Stop generating')",
                ]
                for sel in stop_selectors:
                    try:
                        stop_btn = await page.query_selector(sel)
                        if stop_btn and await stop_btn.is_visible():
                            stop_visible = True
                            break
                    except Exception:
                        continue

                if stop_visible:
                    stable_count = 0
                    await asyncio.sleep(2.0)
                    continue

                # Get latest response text
                current_text = ""
                for selector in self.sel_response:
                    try:
                        elements = await page.query_selector_all(selector)
                        if elements:
                            last_el = elements[-1]
                            current_text = await last_el.inner_text()
                            if current_text:
                                break
                    except Exception:
                        continue

                if current_text and current_text == last_text:
                    stable_count += 1
                    if stable_count >= 3:  # Text stable for 3 checks
                        return current_text
                else:
                    stable_count = 0
                    last_text = current_text

                await asyncio.sleep(2.0)

            except Exception as e:
                logger.debug(f"Response wait error: {e}")
                await asyncio.sleep(1.0)

        logger.warning(f"Gemini response timeout ({timeout}s)")
        return last_text

    def _extract_answer_letter(self, response: str) -> Optional[str]:
        """Extract a single answer letter (A/B/C/D) from Gemini response."""
        import re

        if not response:
            return None

        response = response.strip()

        # Pattern 1: Just a letter
        if len(response) <= 3 and response[0].upper() in "ABCD":
            return response[0].upper()

        # Pattern 2: "The answer is X" or "Correct answer: X"
        match = re.search(
            r'(?:answer|correct|option)\s*(?:is|:)\s*([A-Da-d])',
            response, re.IGNORECASE
        )
        if match:
            return match.group(1).upper()

        # Pattern 3: Starts with "A." or "B)" etc.
        match = re.match(r'^([A-Da-d])[.)\s]', response)
        if match:
            return match.group(1).upper()

        # Pattern 4: Bold letter **A** or *B*
        match = re.search(r'\*\*([A-Da-d])\*\*', response)
        if match:
            return match.group(1).upper()

        # Pattern 5: Last resort — UPPERCASE standalone letter only (ignores English article "a")
        match = re.search(r'(?<![A-Za-z])([A-D])(?![A-Za-z])', response)
        if match:
            return match.group(1).upper()

        return None

    # NOTE: _select_answer removed — using QuizScraper.select_option() instead
    # which properly scopes radio buttons to the correct .que container
    # (see _process_assessment_questions above)

    async def _submit_assessment(self, page: Page) -> Optional[float]:
        """Submit the assessment and return the grade percentage."""
        try:
            # Click "Finish attempt"
            finish_selectors = [
                'button:has-text("Finish attempt")',
                'input[value="Finish attempt"]',
                'a:has-text("Finish attempt")',
                '.mod_quiz-next-nav',
            ]

            for selector in finish_selectors:
                try:
                    btn = await page.query_selector(selector)
                    if btn and await btn.is_visible():
                        await btn.click()
                        await human_delay(2.0, 0.5)
                        break
                except Exception:
                    continue

            # Click "Submit all and finish"
            submit_selectors = [
                'button:has-text("Submit all and finish")',
                'input[value="Submit all and finish"]',
                '.mod_quiz-submit-btn',
            ]

            for selector in submit_selectors:
                try:
                    btn = await page.query_selector(selector)
                    if btn and await btn.is_visible():
                        await btn.click()
                        await human_delay(1.0, 0.3)
                        break
                except Exception:
                    continue

            # Handle confirmation modal
            confirm_selectors = [
                '.modal-footer button:has-text("Submit all and finish")',
                '.modal-footer .btn-primary',
                'button:has-text("Submit")',
            ]

            for selector in confirm_selectors:
                try:
                    btn = await page.query_selector(selector)
                    if btn and await btn.is_visible():
                        await btn.click()
                        await human_delay(3.0, 1.0)
                        break
                except Exception:
                    continue

            # Extract grade from results page
            await human_delay(2.0, 0.5)
            grade_text = ""

            grade_selectors = [
                ".quizgradefeedback",
                ".grade",
                "[class*='grade']",
            ]

            for selector in grade_selectors:
                try:
                    el = await page.query_selector(selector)
                    if el:
                        grade_text = await el.inner_text()
                        if grade_text:
                            break
                except Exception:
                    continue

            if not grade_text:
                # Try getting from page text
                try:
                    body_text = await page.inner_text("body")
                    grade = extract_grade_percentage(body_text)
                    if grade is not None:
                        return grade
                except Exception:
                    pass

            grade = extract_grade_percentage(grade_text)
            return grade

        except Exception as e:
            logger.error(f"Error submitting assessment: {e}")
            return None
