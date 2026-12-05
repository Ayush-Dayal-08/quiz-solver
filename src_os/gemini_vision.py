"""
Gemini Vision helper wrapping src/gemini_helper.py.
Keeps existing Gemini Web UI automation intact while adding screenshot upload
and multi-question / multi-select response parsing.
"""

import asyncio
import logging
from pathlib import Path
import re
from typing import Dict, List

from playwright.async_api import Page

from src.gemini_helper import GeminiHelper
from src.utils import Config, human_delay

logger = logging.getLogger("quiz_solver")


class GeminiVisionHelper(GeminiHelper):
    """Extends GeminiHelper with screenshot image upload and multi-select parsing."""

    def __init__(self, config: Config):
        super().__init__(config)

    async def upload_image(self, page: Page, image_path: str) -> bool:
        """Upload a .png screenshot to the current Gemini chat."""
        resolved = str(Path(image_path).resolve())

        # Strategy 1: active visible/hidden input[type="file"]
        uploaded = False
        try:
            for fi in await page.query_selector_all('input[type="file"]'):
                try:
                    await fi.set_input_files(resolved)
                    uploaded = True
                    break
                except Exception:
                    continue
        except Exception as e:
            logger.debug(f"Image upload strategy 1 failed: {e}")

        # Strategy 2: "+" button -> menu "Upload file"
        if not uploaded:
            try:
                plus_clicked = False
                for sel in [
                    'button[aria-label*="Add" i]',
                    'button[aria-label*="more options" i]',
                    'button[aria-label*="Insert" i]',
                    'button[aria-label*="Attach" i]',
                    'button[data-test-id="add-button"]',
                    'button:has(> .material-symbols-outlined)',
                ]:
                    btn = await page.query_selector(sel)
                    if btn and await btn.is_visible():
                        await btn.click()
                        await human_delay(0.8, 0.2)
                        plus_clicked = True
                        break

                if plus_clicked:
                    for sel in [
                        '[role="menuitem"]:has-text("Upload")',
                        'button:has-text("Upload file")',
                        '[data-value="upload"]',
                        'span:has-text("Upload file")',
                    ]:
                        opt = await page.query_selector(sel)
                        if opt and await opt.is_visible():
                            async with page.expect_file_chooser(timeout=5000) as fc_info:
                                await opt.click()
                            fc = await fc_info.value
                            await fc.set_files(resolved)
                            uploaded = True
                            break
            except Exception as e:
                logger.debug(f"Image upload strategy 2 failed: {e}")

        # Strategy 3: direct upload button selectors
        if not uploaded:
            for sel in self.sel_file_upload:
                try:
                    btn = await page.query_selector(sel)
                    if btn and await btn.is_visible():
                        async with page.expect_file_chooser(timeout=5000) as fc_info:
                            await btn.click()
                        fc = await fc_info.value
                        await fc.set_files(resolved)
                        uploaded = True
                        break
                except Exception:
                    continue

        if not uploaded:
            logger.warning("Failed to upload screenshot to Gemini")
            return False

        # Wait briefly for image preview thumbnail/chip to finish attaching before Send
        for _ in range(8):
            await asyncio.sleep(0.5)
            try:
                preview = await page.query_selector(
                    'img[src^="blob:"], img[src^="data:"], '
                    'button[aria-label*="Remove" i], .file-preview, .attachment-preview'
                )
                if preview:
                    await asyncio.sleep(0.6)
                    break
            except Exception:
                pass
        return True

    @staticmethod
    def _is_gemini_error_text(text: str) -> bool:
        """Return True when Gemini output is a UI/backend error or stopped-response banner with no answers."""
        if not text:
            return False
        low = re.sub(r"^(gemini said|show thinking)\s*", "", text.lower()).strip()
        if re.search(r"(?:^|\n)\s*q\s*\d+\s*[:\)\.\-]", low):
            return False
        error_phrases = (
            "you stopped this response",
            "i seem to be encountering an error",
            "i encountered an error doing what you asked",
            "i'm having a hard time fulfilling your request",
            "sorry, something went wrong",
            "can i try something else for you",
            "can i help you with something else instead",
            "please try your request again",
        )
        return any(p in low for p in error_phrases)

    async def _wait_until_not_generating(self, page: Page, timeout: float = 15.0):
        """Wait for any active Gemini Stop button to disappear so Send does not click Stop."""
        elapsed = 0.0
        while elapsed < timeout:
            busy = False
            for sel in getattr(self, "sel_stop", []):
                try:
                    btn = await page.query_selector(sel)
                    if btn and await btn.is_visible():
                        busy = True
                        break
                except Exception:
                    pass
            if not busy:
                return
            await asyncio.sleep(0.6)
            elapsed += 0.6

    async def _click_send(self, page: Page) -> bool:
        """Click Send while strictly skipping any button currently acting as Stop."""
        try:
            await human_delay(0.3, 0.1)
            for selector in self.sel_send:
                try:
                    btn = await page.wait_for_selector(selector, timeout=3000, state="visible")
                    if not btn or not await btn.is_enabled():
                        continue
                    label = (await btn.get_attribute("aria-label") or "").lower()
                    txt = (await btn.inner_text() or "").lower()
                    if "stop" in label or "stop" in txt:
                        continue
                    await btn.click()
                    return True
                except Exception:
                    continue
            await page.keyboard.press("Enter")
            return True
        except Exception as e:
            logger.error(f"Error clicking send: {e}")
            return False

    @staticmethod
    def _is_transient_gemini_text(text: str) -> bool:
        """Return True if Gemini text is only an acknowledgement/loading/filename indicator."""
        if not text:
            return True
        low = re.sub(r"^(gemini said|show thinking)\s*", "", text.lower()).strip()
        if not low:
            return True
        if re.search(r"(?:^|\n)\s*q\s*\d+\s*[:\)\.\-]", low):
            return False
        if re.fullmatch(r"[\w.\-]+\.png", low):
            return True
        transient_starts = (
            "searching the web",
            "searching",
            "just a sec",
            "one moment",
            "thinking",
            "show thinking",
            "analyzing",
            "reading",
            "loading",
            "understood.",
            "ready.",
            "ready whenever you are",
            "send the first question",
            "send your first question",
            "send your multiple-choice",
        )
        return any(low.startswith(p) for p in transient_starts) and len(low) < 120

    async def _count_response_nodes(self, page: Page) -> int:
        """Count visible model response bubbles to distinguish a new turn from prior replies."""
        for sel in (
            "[data-message-author-role='MODEL'], [data-message-author-role='model']",
            ".markdown.markdown-main-panel, .response-content, .model-response-text",
        ):
            try:
                els = await page.query_selector_all(sel)
                if els:
                    return len(els)
            except Exception:
                continue
        return 0

    async def start_new_chat(self, page: Page):
        """Start a new chat in Gemini and ensure input area is ready."""
        await super().start_new_chat(page)
        for _ in range(5):
            if await self.is_gemini_ready(page):
                return
            await asyncio.sleep(0.6)

    async def _wait_for_fresh_response(
        self, page: Page, prev_text: str, prev_count: int, allow_ack: bool = False
    ) -> str:
        """
        Wait until Gemini produces a NEW, non-placeholder response (never returning stale
        prev_text like 'Understood. Ready...' or 'Searching the web' unless allow_ack=True).
        """
        await asyncio.sleep(1.5)
        response_text = ""
        stable_count = 0
        elapsed = 0.0
        check_interval = 1.2
        max_wait = max(float(getattr(self, "max_wait", 90)), 90.0)

        while elapsed < max_wait:
            current_text = await self._extract_latest_response(page)
            cur_count = await self._count_response_nodes(page)

            is_new_turn = (cur_count > prev_count) or (
                bool(current_text) and current_text != prev_text
            )
            if is_new_turn and self._is_gemini_error_text(current_text):
                logger.warning(f"Gemini returned UI error banner ({current_text.strip()[:90]})")
                return ""
            is_transient = False if allow_ack else self._is_transient_gemini_text(current_text)
            if is_new_turn and not is_transient:
                if current_text == response_text:
                    stable_count += 1
                else:
                    response_text = current_text
                    stable_count = 0
            else:
                response_text = ""
                stable_count = 0

            stop_visible = False
            for sel in self.sel_stop:
                try:
                    stop_btn = await page.query_selector(sel)
                    if stop_btn and await stop_btn.is_visible():
                        stop_visible = True
                        break
                except Exception:
                    pass

            if response_text and (stable_count >= 2 or (not stop_visible and stable_count >= 1)):
                return self._clean_response(response_text)

            await asyncio.sleep(check_interval)
            elapsed += check_interval

        if (
            response_text
            and (allow_ack or not self._is_transient_gemini_text(response_text))
            and not self._is_gemini_error_text(response_text)
        ):
            return self._clean_response(response_text)
        return ""

    async def _wait_for_response(self, page: Page) -> str:
        """Override legacy 45s wait (e.g. inside upload_context_file) with 90s fresh wait."""
        await self._wait_until_not_generating(page, timeout=15.0)
        return await self._wait_for_fresh_response(page, prev_text="", prev_count=0, allow_ack=True)

    async def ask_with_screenshot(
        self, page: Page, image_path: str, prompt: str, retries: int = 2
    ) -> str:
        """Upload a quiz screenshot + prompt to Gemini and return cleaned response."""
        self._question_count += 1
        if (
            self._question_count > 1
            and self._question_count % self.new_chat_every == 1
            and not self._context_uploaded
        ):
            await self.start_new_chat(page)

        for attempt in range(retries):
            try:
                await self._wait_until_not_generating(page, timeout=15.0)
                prev_text = await self._extract_latest_response(page)
                prev_count = await self._count_response_nodes(page)
                if not await self.upload_image(page, image_path):
                    await asyncio.sleep(2.0)
                    continue
                if not await self._type_prompt(page, prompt):
                    await asyncio.sleep(1.5)
                    continue
                if not await self._click_send(page):
                    await asyncio.sleep(1.5)
                    continue

                response = await self._wait_for_fresh_response(page, prev_text, prev_count)
                if response and not self._is_gemini_error_text(response):
                    self._consecutive_errors = 0
                    return response
            except Exception as e:
                logger.warning(f"Gemini vision attempt {attempt + 1} failed: {e}")
            await asyncio.sleep((attempt + 1) * 2.5)

        self._consecutive_errors += 1
        return ""

    async def ask_question_with_prompt(
        self, page: Page, prompt: str, retries: int = 2
    ) -> str:
        """Text-only Gemini query using 90s fresh-turn wait and transient/error filtering."""
        for attempt in range(retries):
            try:
                await self._wait_until_not_generating(page, timeout=15.0)
                prev_text = await self._extract_latest_response(page)
                prev_count = await self._count_response_nodes(page)
                if not await self._type_prompt(page, prompt):
                    await asyncio.sleep(1.5)
                    continue
                if not await self._click_send(page):
                    await asyncio.sleep(1.5)
                    continue
                response = await self._wait_for_fresh_response(page, prev_text, prev_count)
                if response and not self._is_gemini_error_text(response):
                    self._consecutive_errors = 0
                    return response
            except Exception as e:
                logger.warning(f"Gemini text attempt {attempt + 1} failed: {e}")
            await asyncio.sleep((attempt + 1) * 2.0)

        self._consecutive_errors += 1
        return ""


def parse_vision_answers(
    ai_response: str, expected_q_nums: List[int]
) -> Dict[int, List[Dict[str, str]]]:
    """
    Parse Gemini's structured reply into per-question answer specs.

    Expected line format:
        Q1: B | Advanced Research Project Agency Network
        Q2: A, C | Option one || Option three

    Returns:
        {1: [{"letter": "B", "text": "Advanced Research Project Agency Network"}],
         2: [{"letter": "A", "text": "Option one"}, {"letter": "C", "text": "Option three"}]}
    """
    parsed: Dict[int, List[Dict[str, str]]] = {}
    if not ai_response or GeminiVisionHelper._is_gemini_error_text(ai_response):
        return parsed

    lines = [ln.strip() for ln in ai_response.splitlines() if ln.strip()]
    for ln in lines:
        # Match "Q1: ...", "**Q1:** ...", "- Q1. ..."
        clean_ln = re.sub(r"^[\-\*\u2022>\s`]+", "", ln).replace("**", "").strip()
        m = re.match(r"^(?:Q(?:uestion)?\s*)?(\d+)\s*[:\)\.\-]\s*(.+)$", clean_ln, re.IGNORECASE)
        if not m:
            continue
        q_num = int(m.group(1))
        if expected_q_nums and q_num not in expected_q_nums:
            continue
        body = m.group(2).strip()
        parsed[q_num] = _parse_option_list(body)

    # Single-question fallback when Gemini omits the "Q1:" prefix
    if not parsed and len(expected_q_nums) == 1:
        parsed[expected_q_nums[0]] = _parse_option_list(" ".join(lines))

    return parsed


def _parse_option_list(body: str) -> List[Dict[str, str]]:
    """Split single or multi-select answer body into [{letter, text}, ...]."""
    if "|" in body and "||" not in body.split("|", 1)[0]:
        letters_part, text_part = body.split("|", 1)
    elif "|" in body:
        # Handle edge case if "||" appeared without single "|"
        letters_part, text_part = "", body
    else:
        letters_part, text_part = body, ""

    letters = [
        tok.upper()
        for tok in re.findall(r"\b([A-Za-z])\b", letters_part.strip())
    ]

    if "||" in text_part:
        texts = [t.strip() for t in text_part.split("||") if t.strip()]
    elif text_part.strip():
        texts = [text_part.strip()]
    else:
        texts = []

    # If letters were absent, check if body itself starts with "a. Text" or similar
    results: List[Dict[str, str]] = []
    if texts:
        for i, txt in enumerate(texts):
            # Strip redundant "a." / "a)" prefix inside text
            clean_txt = re.sub(r"^[A-Za-z][.\)]\s*", "", txt).strip()
            ltr = letters[i] if i < len(letters) else ""
            results.append({"letter": ltr, "text": clean_txt})
        # If Gemini gave 2 letters ("A, C") but combined text, keep extra letters
        for j in range(len(texts), len(letters)):
            results.append({"letter": letters[j], "text": ""})
    elif letters:
        for ltr in letters:
            results.append({"letter": ltr, "text": ""})
    else:
        clean_body = re.sub(r"^[A-Za-z][.\)]\s*", "", body).strip()
        if clean_body:
            results.append({"letter": "", "text": clean_body})

    return results
