"""
═══════════════════════════════════════════════════════════════
  submission_handler.py — 3-Phase Quiz Submission Flow
  Handles the complete submission process:
    Phase 1: Click "Finish attempt"
    Phase 2: Summary page — check for unanswered questions
    Phase 3: Modal confirmation dialog — handle warnings
═══════════════════════════════════════════════════════════════
"""

import logging

from playwright.async_api import Page

from src.utils import (
    Config, take_screenshot, human_delay,
    extract_grade_percentage, extract_marks,
)

logger = logging.getLogger("quiz_solver")


class SubmissionHandler:
    """
    Manages the complete quiz submission flow.
    
    Flow:
    1. Click "Finish attempt" → goes to Summary page
    2. Summary page: Check if all questions are answered
       - If "Not yet answered" exists → "Return to attempt" → caller re-answers
       - If all answered → Click "Submit all and finish"
    3. Modal dialog appears:
       - If warning "Questions without a response" → Cancel → go back
       - If clean (no warning) → Click "Submit all and finish"
    4. Results page — extract grade and marks
    """

    def __init__(self, config: Config):
        self.config = config

        # Selectors
        self.sel_summary_table = config.selector("summary_page.summary_table")
        self.sel_table_rows = config.selector("summary_page.table_rows")
        self.sel_status_cell = config.selector("summary_page.status_cell")
        self.sel_return_button = config.selector("summary_page.return_button")
        self.sel_submit_button = config.selector("summary_page.submit_button")

        self.sel_modal_dialog = config.selector("modal.dialog")
        self.sel_warning_box = config.selector("modal.warning_box")
        self.sel_confirm_submit = config.selector("modal.confirm_submit")
        self.sel_cancel_button = config.selector("modal.cancel_button")

        self.sel_grade_display = config.selector("landing_page.grade_display")
        self.sel_grade_value = config.selector("results_page.grade_value")
        self.sel_reattempt_button = config.selector("landing_page.reattempt_button")

    # ─── Phase 1: Summary Page Check ───────────────────────

    async def check_summary_page(self, page: Page) -> dict:
        """
        Check the Summary of Attempt page.
        
        Returns:
            {
                "all_answered": bool,
                "total_questions": int,
                "unanswered_count": int,
                "unanswered_numbers": list[int]
            }
        """
        result = {
            "all_answered": True,
            "total_questions": 0,
            "unanswered_count": 0,
            "unanswered_numbers": [],
        }

        try:
            # Wait for the summary table to load
            await page.wait_for_load_state("domcontentloaded", timeout=15000)
            await human_delay(1.0, 0.3)

            # Take a screenshot for debugging
            await take_screenshot(page, "summary_page")

            # Find all table rows
            rows = []
            for selector in self.sel_table_rows:
                try:
                    rows = await page.query_selector_all(selector)
                    if rows:
                        break
                except Exception:
                    continue

            if not rows:
                # Try alternative: look for any table rows
                try:
                    rows = await page.query_selector_all("table tbody tr")
                except Exception:
                    pass

            for row in rows:
                try:
                    # Only count table rows that actually contain a status cell
                    status_text = ""
                    has_status_cell = False

                    for sel in self.sel_status_cell:
                        try:
                            cell = await row.query_selector(sel)
                            if cell:
                                status_text = (await cell.inner_text() or "").strip()
                                has_status_cell = True
                                break
                        except Exception:
                            continue

                    if not has_status_cell:
                        row_text = (await row.inner_text() or "").lower()
                        if any(kw in row_text for kw in ("not yet answered", "no answer", "answer saved", "answered")):
                            status_text = row_text
                        else:
                            continue

                    status_lower = status_text.lower().strip()
                    if not status_lower or status_lower in ("state", "status"):
                        continue

                    result["total_questions"] += 1
                    q_num = result["total_questions"]

                    if "not yet answered" in status_lower or "no answer" in status_lower:
                        result["all_answered"] = False
                        result["unanswered_count"] += 1
                        result["unanswered_numbers"].append(q_num)

                except Exception as e:
                    logger.debug(f"Error checking summary row: {e}")
                    continue

            logger.info(
                f"Summary: {result['total_questions']} questions, "
                f"{result['unanswered_count']} unanswered"
            )

        except Exception as e:
            logger.error(f"Error checking summary page: {e}")

        return result

    async def click_return_to_attempt(self, page: Page) -> bool:
        """Click 'Return to attempt' to go back and answer remaining questions."""
        logger.info("Clicking 'Return to attempt'...")
        for selector in self.sel_return_button:
            try:
                btn = await page.wait_for_selector(selector, timeout=5000, state="visible")
                if btn:
                    await btn.click()
                    await page.wait_for_load_state("domcontentloaded", timeout=15000)
                    logger.info("✓ Returned to attempt")
                    return True
            except Exception:
                continue

        logger.error("Could not click 'Return to attempt'")
        return False

    async def click_submit_all(self, page: Page) -> bool:
        """Click 'Submit all and finish' on the summary page."""
        logger.info("Clicking 'Submit all and finish'...")
        for selector in self.sel_submit_button:
            try:
                btn = await page.wait_for_selector(selector, timeout=5000, state="visible")
                if btn:
                    await btn.click()
                    await human_delay(1.0, 0.3)
                    logger.info("✓ Clicked 'Submit all and finish'")
                    return True
            except Exception:
                continue

        logger.error("Could not click 'Submit all and finish'")
        return False

    # ─── Phase 2: Modal Dialog Handling ─────────────────────

    async def handle_confirmation_modal(self, page: Page) -> str:
        """
        Handle the confirmation modal dialog.
        
        Returns:
            "submitted" — successfully confirmed submission
            "warning"   — warning detected (unanswered questions), cancelled
            "error"     — could not handle the modal
        """
        try:
            # Wait for the modal to appear
            await human_delay(1.5, 0.5)

            # Check if a modal dialog is visible
            modal_visible = False
            for selector in self.sel_modal_dialog:
                try:
                    modal = await page.wait_for_selector(selector, timeout=5000, state="visible")
                    if modal:
                        modal_visible = True
                        break
                except Exception:
                    continue

            if not modal_visible:
                # No modal — maybe auto-submitted or different flow
                logger.warning("No confirmation modal detected")
                # Check if we're already on the results page
                page_text = await page.inner_text("body")
                if "your attempt" in page_text.lower() or "grade" in page_text.lower():
                    return "submitted"
                return "error"

            await take_screenshot(page, "confirmation_modal")

            # Check for warning box ("Questions without a response: X")
            has_warning = False
            for selector in self.sel_warning_box:
                try:
                    warning = await page.query_selector(selector)
                    if warning and await warning.is_visible():
                        warning_text = await warning.inner_text()
                        if "without" in warning_text.lower() or "response" in warning_text.lower():
                            has_warning = True
                            logger.warning(f"Modal warning detected: {warning_text.strip()}")
                            break
                except Exception:
                    continue

            if has_warning:
                # Cancel and go back to answer remaining questions
                logger.info("Warning present — cancelling submission")
                for selector in self.sel_cancel_button:
                    try:
                        cancel = await page.query_selector(selector)
                        if cancel and await cancel.is_visible():
                            await cancel.click()
                            await human_delay(1.0, 0.3)
                            logger.info("✓ Cancelled submission — returning to answer remaining")
                            return "warning"
                    except Exception:
                        continue
                logger.error("Could not click cancel button")
                return "error"

            else:
                # No warning — safe to submit
                logger.info("No warning — confirming submission")
                for selector in self.sel_confirm_submit:
                    try:
                        submit = await page.query_selector(selector)
                        if submit and await submit.is_visible():
                            await submit.click()
                            await page.wait_for_load_state("domcontentloaded", timeout=15000)
                            logger.info("✓ Submission confirmed!")
                            return "submitted"
                    except Exception:
                        continue

                # Fallback: try any button with "Submit" text
                try:
                    submit_btn = await page.query_selector("button:has-text('Submit all and finish')")
                    if submit_btn:
                        await submit_btn.click()
                        await page.wait_for_load_state("domcontentloaded", timeout=15000)
                        return "submitted"
                except Exception:
                    pass

                logger.error("Could not click confirm submit button")
                return "error"

        except Exception as e:
            logger.error(f"Error handling confirmation modal: {e}")
            return "error"

    # ─── Phase 3: Results Page ──────────────────────────────

    async def extract_grade(self, page: Page) -> dict:
        """
        Extract grade information from the results page.
        
        Returns:
            {
                "grade_percentage": float or None,
                "marks": str or None (e.g., "1.00/2.00"),
                "passed": bool
            }
        """
        result = {
            "grade_percentage": None,
            "marks": None,
            "passed": False,
        }

        try:
            await page.wait_for_load_state("domcontentloaded", timeout=15000)
            await human_delay(1.0, 0.3)
            await take_screenshot(page, "results_page")

            # Get the full page text to search for grade info
            page_text = await page.inner_text("body")

            # Extract grade percentage
            grade = extract_grade_percentage(page_text)
            if grade is not None:
                result["grade_percentage"] = grade
                result["passed"] = grade >= self.config.get("quiz.min_pass_grade", 50)
                logger.info(f"Grade extracted: {grade}%")

            # Extract marks
            marks = extract_marks(page_text)
            if marks:
                result["marks"] = marks
                logger.info(f"Marks extracted: {marks}")

            # If we couldn't get the grade from text, try specific selectors
            if result["grade_percentage"] is None:
                for selector in self.sel_grade_value:
                    try:
                        elements = await page.query_selector_all(selector)
                        for el in elements:
                            el_text = await el.inner_text()
                            grade = extract_grade_percentage(el_text)
                            if grade is not None:
                                result["grade_percentage"] = grade
                                result["passed"] = grade >= self.config.get("quiz.min_pass_grade", 50)
                                break
                    except Exception:
                        continue

        except Exception as e:
            logger.error(f"Error extracting grade: {e}")

        return result

    async def click_reattempt(self, page: Page) -> bool:
        """Click the 'Re-attempt quiz' button on the results page."""
        logger.info("Clicking 'Re-attempt quiz'...")
        for selector in self.sel_reattempt_button:
            try:
                btn = await page.wait_for_selector(selector, timeout=5000, state="visible")
                if btn:
                    await btn.click()
                    await page.wait_for_load_state("domcontentloaded", timeout=15000)
                    logger.info("✓ Clicked 'Re-attempt quiz'")
                    return True
            except Exception:
                continue

        logger.error("Could not click 'Re-attempt quiz'")
        return False

    # ─── Full Submission Flow ───────────────────────────────

    async def run_submission_flow(self, page: Page) -> dict:
        """
        Execute the complete 3-phase submission flow.
        
        Returns:
            {
                "status": "submitted" | "needs_answers" | "error",
                "grade": float or None,
                "marks": str or None,
                "passed": bool
            }
        """
        max_attempts = 3

        for attempt in range(max_attempts):
            logger.info(f"Submission flow attempt {attempt + 1}/{max_attempts}")

            # Phase 1: Check summary page
            summary = await self.check_summary_page(page)

            if not summary["all_answered"]:
                logger.info(
                    f"{summary['unanswered_count']} questions still unanswered. "
                    "Returning to attempt."
                )
                return {
                    "status": "needs_answers",
                    "unanswered": summary["unanswered_numbers"],
                    "grade": None,
                    "marks": None,
                    "passed": False,
                }

            # Phase 2: Click "Submit all and finish"
            clicked = await self.click_submit_all(page)
            if not clicked:
                logger.error("Failed to click 'Submit all and finish'")
                return {"status": "error", "grade": None, "marks": None, "passed": False}

            # Phase 3: Handle confirmation modal
            modal_result = await self.handle_confirmation_modal(page)

            if modal_result == "submitted":
                # Extract grade from results page
                grade_info = await self.extract_grade(page)
                return {
                    "status": "submitted",
                    "grade": grade_info["grade_percentage"],
                    "marks": grade_info["marks"],
                    "passed": grade_info["passed"],
                }

            elif modal_result == "warning":
                # Warning means unanswered questions — need to go back
                logger.info("Modal showed warning — returning to answer remaining")
                return {
                    "status": "needs_answers",
                    "unanswered": [],
                    "grade": None,
                    "marks": None,
                    "passed": False,
                }

            else:
                # Error — try again
                logger.warning(f"Modal handling failed (attempt {attempt + 1})")
                await human_delay(2.0)

        return {"status": "error", "grade": None, "marks": None, "passed": False}

    # ─── Page Detection ─────────────────────────────────────

    async def is_summary_page(self, page: Page) -> bool:
        """Detect if the current page is the Summary of Attempt page."""
        try:
            page_text = (await page.inner_text("body")).lower()
            if "summary of attempt" in page_text or "summary of your attempt" in page_text:
                return True
            # Check for the summary table
            for selector in self.sel_summary_table:
                el = await page.query_selector(selector)
                if el:
                    return True
        except Exception:
            pass
        return False

    async def is_results_page(self, page: Page) -> bool:
        """Detect if the current page is the quiz Results page."""
        try:
            page_text = (await page.inner_text("body")).lower()
            if "highest grade" in page_text or "overall grade" in page_text:
                return True
            if ("your attempt" in page_text and "grade" in page_text
                    and "summary of attempt" not in page_text):
                return True
        except Exception:
            pass
        return False
