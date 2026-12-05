"""
═══════════════════════════════════════════════════════════════
  gemini_helper.py — Gemini Web UI Interaction
  Sends questions to Google Gemini via its web interface,
  waits for the response to complete, and extracts the answer.
  Uses a separate persistent browser context (Account B).
═══════════════════════════════════════════════════════════════
"""

import asyncio
import logging
import re
from typing import Optional

from playwright.async_api import Page

from src.utils import (
    Config, QuizQuestion, take_screenshot, human_delay,
    try_selectors, try_click,
)

logger = logging.getLogger("quiz_solver")


class GeminiHelper:
    """
    Interacts with the Gemini Web UI to get answers for quiz questions.
    
    Flow:
    1. Type the formatted prompt into Gemini's input area
    2. Click send
    3. Wait for the response to finish generating
    4. Extract the response text
    5. Return it for answer matching
    
    Handles:
    - Multiple selector strategies (Gemini's DOM changes frequently)
    - Response completion detection
    - Rate limiting with exponential backoff
    - New chat creation (avoid context pollution)
    - Error recovery with screenshots
    """

    def __init__(self, config: Config):
        self.config = config
        self.prompt_template = config.get("gemini.prompt_template", "")
        self.max_wait = config.get("gemini.max_wait_seconds", 45)
        self.new_chat_every = config.get("gemini.new_chat_every", 15)

        # Selectors
        self.sel_input = config.selector("gemini.input_area")
        self.sel_send = config.selector("gemini.send_button")
        self.sel_response = config.selector("gemini.response_container")
        self.sel_stop = config.selector("gemini.stop_button")
        self.sel_new_chat = config.selector("gemini.new_chat_button")
        self.sel_file_upload = config.selector("gemini.file_upload_button")
        self.sel_file_input = config.selector("gemini.file_input")

        # State
        self._question_count = 0
        self._consecutive_errors = 0
        self._max_consecutive_errors = 5
        self._context_uploaded = False  # True if context file is uploaded in current chat


    # ─── Main Interface ─────────────────────────────────────

    async def ask_question(self, page: Page, question: QuizQuestion) -> str:
        """
        Send a question to Gemini and return the response text.
        This is the main method called by the orchestrator.
        
        Returns the AI response text, or empty string on failure.
        """
        self._question_count += 1

        # Start new chat periodically to avoid context pollution
        # BUT: skip if context file is uploaded (would lose the file reference!)
        if (self._question_count > 1 
                and self._question_count % self.new_chat_every == 1
                and not self._context_uploaded):
            await self.start_new_chat(page)

        # Format the prompt
        prompt = question.formatted_for_gemini(self.prompt_template)
        logger.info(f"Sending to Gemini: {question.question_text[:60]}...")

        # Retry loop with backoff
        max_retries = 3
        for attempt in range(max_retries):
            try:
                # Step 1: Type the prompt
                typed = await self._type_prompt(page, prompt)
                if not typed:
                    logger.warning(f"Failed to type prompt (attempt {attempt + 1})")
                    await human_delay(2.0)
                    continue

                # Step 2: Send the prompt
                sent = await self._click_send(page)
                if not sent:
                    logger.warning(f"Failed to click send (attempt {attempt + 1})")
                    await human_delay(2.0)
                    continue

                # Step 3: Wait for response
                response = await self._wait_for_response(page)

                if response:
                    self._consecutive_errors = 0
                    logger.info(f"Gemini response received ({len(response)} chars)")
                    return response
                else:
                    logger.warning(f"Empty response from Gemini (attempt {attempt + 1})")

            except Exception as e:
                logger.error(f"Gemini error (attempt {attempt + 1}): {e}")
                await take_screenshot(page, f"gemini_error_attempt_{attempt + 1}")

            # Backoff before retry
            backoff = (attempt + 1) * 3
            logger.info(f"Retrying in {backoff}s...")
            await asyncio.sleep(backoff)

        # All retries failed
        self._consecutive_errors += 1
        logger.error(f"All {max_retries} attempts failed for this question")

        if self._consecutive_errors >= self._max_consecutive_errors:
            logger.critical(
                f"Too many consecutive Gemini errors ({self._consecutive_errors}). "
                "Gemini may be rate-limiting or the page structure has changed."
            )

        return ""

    async def ask_question_with_prompt(self, page: Page, prompt: str) -> str:
        """
        Send a pre-built prompt to Gemini and return the response text.
        Used when the orchestrator builds its own prompt (e.g., with context).

        Returns the AI response text, or empty string on failure.
        """
        self._question_count += 1

        # Start new chat periodically to avoid context pollution
        # BUT: skip if context file is uploaded (would lose the file reference!)
        if (self._question_count > 1
                and self._question_count % self.new_chat_every == 1
                and not self._context_uploaded):
            await self.start_new_chat(page)

        logger.info(f"Sending custom prompt to Gemini ({len(prompt)} chars)...")

        max_retries = 3
        for attempt in range(max_retries):
            try:
                typed = await self._type_prompt(page, prompt)
                if not typed:
                    logger.warning(f"Failed to type prompt (attempt {attempt + 1})")
                    await human_delay(2.0)
                    continue

                sent = await self._click_send(page)
                if not sent:
                    logger.warning(f"Failed to click send (attempt {attempt + 1})")
                    await human_delay(2.0)
                    continue

                response = await self._wait_for_response(page)

                if response:
                    self._consecutive_errors = 0
                    logger.info(f"Gemini response received ({len(response)} chars)")
                    return response
                else:
                    logger.warning(f"Empty response from Gemini (attempt {attempt + 1})")

            except Exception as e:
                logger.error(f"Gemini error (attempt {attempt + 1}): {e}")
                await take_screenshot(page, f"gemini_error_attempt_{attempt + 1}")

            backoff = (attempt + 1) * 3
            logger.info(f"Retrying in {backoff}s...")
            await asyncio.sleep(backoff)

        self._consecutive_errors += 1
        logger.error(f"All {max_retries} attempts failed for custom prompt")

        if self._consecutive_errors >= self._max_consecutive_errors:
            logger.critical(
                f"Too many consecutive Gemini errors ({self._consecutive_errors})."
            )

        return ""

    # ─── Input / Send ───────────────────────────────────────

    async def _type_prompt(self, page: Page, prompt: str) -> bool:
        """Type the prompt into Gemini's input area."""
        try:
            # Wait a moment for the page to be ready
            await human_delay(0.5, 0.2)

            # Find the input area
            input_element, selector_used = await try_selectors(
                page, self.sel_input, timeout=10000
            )

            if not input_element:
                logger.error("Could not find Gemini input area")
                await take_screenshot(page, "gemini_no_input")
                return False

            # Clear existing content
            await input_element.click()
            await page.keyboard.press("Control+a")
            await page.keyboard.press("Delete")
            await human_delay(0.3, 0.1)

            # Type the prompt
            # Use fill() for contenteditable divs, type() for textareas
            tag = await input_element.evaluate("el => el.tagName.toLowerCase()")
            
            if tag in ("textarea", "input"):
                await input_element.fill(prompt)
            else:
                # For contenteditable divs — use keyboard typing for reliability
                # But fill is faster, try it first
                try:
                    await input_element.fill(prompt)
                except Exception:
                    # Fallback: use clipboard
                    await page.evaluate(f"""
                        navigator.clipboard.writeText({repr(prompt)})
                    """)
                    await page.keyboard.press("Control+v")

            logger.debug(f"Typed prompt ({len(prompt)} chars) using selector: {selector_used}")
            return True

        except Exception as e:
            logger.error(f"Error typing prompt: {e}")
            return False

    async def _click_send(self, page: Page) -> bool:
        """Click the send button to submit the prompt."""
        try:
            await human_delay(0.3, 0.1)

            # Try clicking send button
            for selector in self.sel_send:
                try:
                    btn = await page.wait_for_selector(selector, timeout=5000, state="visible")
                    if btn:
                        enabled = await btn.is_enabled()
                        if enabled:
                            await btn.click()
                            logger.debug(f"Clicked send button: {selector}")
                            return True
                except Exception:
                    continue

            # Fallback: press Enter
            logger.debug("Send button not found, trying Enter key")
            await page.keyboard.press("Enter")
            return True

        except Exception as e:
            logger.error(f"Error clicking send: {e}")
            return False

    # ─── Response Extraction ────────────────────────────────

    async def _wait_for_response(self, page: Page) -> str:
        """
        Wait for Gemini to finish generating its response,
        then extract and return the response text.
        """
        try:
            # Wait a moment for generation to start
            await asyncio.sleep(2)

            # Wait for the response to complete
            # Strategy: Poll until the response stops changing
            response_text = ""
            stable_count = 0
            required_stable = 3  # Response must be unchanged for 3 checks
            check_interval = 1.5  # Seconds between checks
            elapsed = 0

            while elapsed < self.max_wait:
                current_text = await self._extract_latest_response(page)

                if current_text and current_text == response_text:
                    stable_count += 1
                    if stable_count >= required_stable:
                        # Response is complete
                        logger.debug("Response stabilized — extraction complete")
                        return self._clean_response(current_text)
                elif current_text:
                    response_text = current_text
                    stable_count = 0

                # Also check if the "stop generating" button is gone
                stop_visible = False
                for sel in self.sel_stop:
                    try:
                        stop_btn = await page.query_selector(sel)
                        if stop_btn and await stop_btn.is_visible():
                            stop_visible = True
                            break
                    except Exception:
                        pass

                if not stop_visible and response_text and stable_count >= 1:
                    # Stop button gone + we have a response + 1 stable check
                    logger.debug("Stop button gone — response likely complete")
                    return self._clean_response(response_text)

                await asyncio.sleep(check_interval)
                elapsed += check_interval

            # Timeout — return whatever we have
            if response_text:
                logger.warning(f"Response extraction timed out after {self.max_wait}s, using partial response")
                return self._clean_response(response_text)

            logger.error(f"No response received within {self.max_wait}s")
            return ""

        except Exception as e:
            logger.error(f"Error waiting for response: {e}")
            return ""

    async def _extract_latest_response(self, page: Page) -> str:
        """
        Extract the text of the latest (most recent) Gemini response.
        """
        try:
            # Strategy 1: Find all response containers and get the last one
            for selector in self.sel_response:
                try:
                    elements = await page.query_selector_all(selector)
                    if elements:
                        # Get the last response (most recent)
                        last = elements[-1]
                        text = await last.inner_text()
                        if text and text.strip():
                            return text.strip()
                except Exception:
                    continue

            # Strategy 2: Find by data attributes
            try:
                # Gemini often uses data-message-author-role="MODEL"
                model_msgs = await page.query_selector_all(
                    "[data-message-author-role='MODEL'], "
                    "[data-message-author-role='model']"
                )
                if model_msgs:
                    last = model_msgs[-1]
                    text = await last.inner_text()
                    if text and text.strip():
                        return text.strip()
            except Exception:
                pass

            # Strategy 3: Look for markdown-rendered content
            try:
                markdown_els = await page.query_selector_all(
                    ".markdown.markdown-main-panel, "
                    ".response-content, "
                    ".model-response-text"
                )
                if markdown_els:
                    last = markdown_els[-1]
                    text = await last.inner_text()
                    if text and text.strip():
                        return text.strip()
            except Exception:
                pass

        except Exception as e:
            logger.debug(f"Response extraction error: {e}")

        return ""

    # ─── Context File Upload ────────────────────────────────

    async def upload_context_file(self, page: Page, content: str,
                                   module_num: int = 0) -> bool:
        """
        Upload accumulated topic content as a .txt file to Gemini.

        Gemini UI flow (2025+):
          1. Click the "+" button near the input area
          2. A menu appears with "Upload file", "Google Drive", etc.
          3. Click "Upload file"
          4. File chooser dialog opens
          5. Select file → Gemini shows file chip

        We try 5 strategies to handle different Gemini UI versions.
        Returns True if upload succeeded.
        """
        if not content or len(content) < 50:
            logger.info("No content to upload (too short)")
            return False

        if self._context_uploaded:
            logger.info("Context already uploaded in this chat")
            return True

        from pathlib import Path

        # Use the EXISTING content file created by content_scraper
        # (module_X_content.txt), don't create a duplicate
        data_dir = Path(__file__).parent.parent / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        
        existing_file = data_dir / f"module_{module_num}_content.txt"
        
        if existing_file.exists() and existing_file.stat().st_size > 100:
            # Reuse existing file (already has clean, structured content)
            context_file = existing_file
            logger.info(f"Using existing {context_file.name} ({context_file.stat().st_size:,} bytes)")
        else:
            # Fallback: create file from accumulated content in memory
            context_file = data_dir / f"module_{module_num}_content.txt"
            try:
                context_file.write_text(content, encoding="utf-8")
                logger.info(f"Created {context_file.name} ({len(content):,} chars)")
            except Exception as e:
                logger.error(f"Failed to save context file: {e}")
                return False

        file_path = str(context_file.resolve())
        uploaded = False


        # ── Strategy 1: Find ALL hidden file inputs and use them directly ──
        if not uploaded:
            try:
                file_inputs = await page.query_selector_all('input[type="file"]')
                for fi in file_inputs:
                    try:
                        await fi.set_input_files(file_path)
                        logger.info("✓ Strategy 1: Uploaded via hidden file input")
                        uploaded = True
                        break
                    except Exception:
                        continue
            except Exception as e:
                logger.debug(f"Strategy 1 (hidden input) failed: {e}")

        # ── Strategy 2: Click "+" menu → find "Upload" option → file chooser ──
        # This is the main Gemini UI flow
        if not uploaded:
            try:
                # Find the "+" / "Add" button near the input area
                plus_selectors = [
                    'button[aria-label*="Add" i]',
                    'button[aria-label*="more options" i]',
                    'button[aria-label*="Insert" i]',
                    'button[aria-label*="Attach" i]',
                    'button[data-test-id="add-button"]',
                    '.input-area-container button:has(mat-icon)',
                    'button:has(> .material-symbols-outlined)',
                ]

                plus_clicked = False
                for sel in plus_selectors:
                    try:
                        btn = await page.query_selector(sel)
                        if btn and await btn.is_visible():
                            await btn.click()
                            await human_delay(1.0, 0.3)
                            plus_clicked = True
                            logger.debug(f"Clicked '+' button: {sel}")
                            break
                    except Exception:
                        continue

                # Also try JS to find the "+" button
                if not plus_clicked:
                    plus_clicked = await page.evaluate("""
                        () => {
                            // Look for "+" icon buttons near the input
                            const buttons = document.querySelectorAll('button');
                            for (const btn of buttons) {
                                const label = (btn.getAttribute('aria-label') || '').toLowerCase();
                                const text = btn.textContent.trim();
                                // "+" button or "add" button
                                if (text === '+' || text === 'add' || 
                                    label.includes('add') || label.includes('insert') ||
                                    label.includes('attach') || label.includes('more')) {
                                    // Check it's near the input area (bottom area)
                                    const rect = btn.getBoundingClientRect();
                                    if (rect.top > window.innerHeight * 0.5) {
                                        btn.click();
                                        return true;
                                    }
                                }
                            }
                            return false;
                        }
                    """)
                    if plus_clicked:
                        await human_delay(1.0, 0.3)
                        logger.debug("Clicked '+' button via JS")

                if plus_clicked:
                    # Now find "Upload file" in the menu that appeared
                    upload_option_selectors = [
                        '[role="menuitem"]:has-text("Upload")',
                        '[role="menuitem"]:has-text("upload")',
                        '[role="option"]:has-text("Upload")',
                        'button:has-text("Upload file")',
                        'a:has-text("Upload file")',
                        '[data-value="upload"]',
                        'li:has-text("Upload")',
                        '.mat-menu-item:has-text("Upload")',
                        'span:has-text("Upload file")',
                    ]

                    for sel in upload_option_selectors:
                        try:
                            opt = await page.query_selector(sel)
                            if opt and await opt.is_visible():
                                # This click should trigger the file chooser
                                async with page.expect_file_chooser(timeout=5000) as fc_info:
                                    await opt.click()
                                file_chooser = await fc_info.value
                                await file_chooser.set_files(file_path)
                                logger.info(f"✓ Strategy 2: Uploaded via '+' menu → {sel}")
                                uploaded = True
                                break
                        except Exception:
                            continue

                    # Also try JS to find upload option in menu
                    if not uploaded:
                        try:
                            async with page.expect_file_chooser(timeout=5000) as fc_info:
                                await page.evaluate("""
                                    () => {
                                        // Find any menu item with "upload" text
                                        const items = document.querySelectorAll(
                                            '[role="menuitem"], [role="option"], li, button, a, span'
                                        );
                                        for (const item of items) {
                                            const text = item.textContent.trim().toLowerCase();
                                            if (text.includes('upload') && text.includes('file')) {
                                                item.click();
                                                return true;
                                            }
                                        }
                                        // Broader: just "upload"
                                        for (const item of items) {
                                            const text = item.textContent.trim().toLowerCase();
                                            if (text === 'upload' || text === 'upload file' || 
                                                text === 'upload files') {
                                                item.click();
                                                return true;
                                            }
                                        }
                                        return false;
                                    }
                                """)
                            file_chooser = await fc_info.value
                            await file_chooser.set_files(file_path)
                            logger.info("✓ Strategy 2: Uploaded via JS menu click")
                            uploaded = True
                        except Exception as e:
                            logger.debug(f"Strategy 2 JS menu click failed: {e}")

            except Exception as e:
                logger.debug(f"Strategy 2 (+ menu) failed: {e}")

        # ── Strategy 3: Direct upload/attach button click → file chooser ──
        if not uploaded:
            try:
                for selector in self.sel_file_upload:
                    try:
                        btn = await page.query_selector(selector)
                        if btn and await btn.is_visible():
                            async with page.expect_file_chooser(timeout=5000) as fc_info:
                                await btn.click()
                            file_chooser = await fc_info.value
                            await file_chooser.set_files(file_path)
                            logger.info(f"✓ Strategy 3: Uploaded via direct button: {selector}")
                            uploaded = True
                            break
                    except Exception:
                        continue
            except Exception as e:
                logger.debug(f"Strategy 3 (direct button) failed: {e}")

        # ── Strategy 4: Comprehensive JS scan for ANY file-trigger element ──
        if not uploaded:
            try:
                # Look for file inputs that might have been added after clicking a button
                file_inputs = await page.query_selector_all('input[type="file"]')
                for fi in file_inputs:
                    try:
                        await fi.set_input_files(file_path)
                        logger.info("✓ Strategy 4: Found new file input after menu interaction")
                        uploaded = True
                        break
                    except Exception:
                        continue
            except Exception as e:
                logger.debug(f"Strategy 4 (re-scan inputs) failed: {e}")

        # ── Strategy 5: Drag and drop simulation ──
        if not uploaded:
            try:
                uploaded = await page.evaluate(f"""
                    async (filePath) => {{
                        try {{
                            // Create a synthetic file from the content
                            const response = await fetch('file:///' + filePath);
                            // This won't work for local files, but let's try the DataTransfer approach
                            const inputArea = document.querySelector(
                                'div[contenteditable="true"], .ql-editor, [role="textbox"], textarea'
                            );
                            if (!inputArea) return false;
                            
                            // Trigger a synthetic drop event with a File
                            const dt = new DataTransfer();
                            const blob = new Blob([{repr(content[:50000])}], {{type: 'text/plain'}});
                            const file = new File([blob], 'context_module_{module_num}.txt', {{type: 'text/plain'}});
                            dt.items.add(file);
                            
                            const dropEvent = new DragEvent('drop', {{
                                dataTransfer: dt,
                                bubbles: true,
                                cancelable: true
                            }});
                            inputArea.dispatchEvent(dropEvent);
                            return true;
                        }} catch(e) {{
                            return false;
                        }}
                    }}
                """, file_path)

                if uploaded:
                    logger.info("✓ Strategy 5: Uploaded via drag-and-drop simulation")
                    await human_delay(2.0, 0.5)
            except Exception as e:
                logger.debug(f"Strategy 5 (drag-drop) failed: {e}")

        # ── LOG FAILURE DETAILS for debugging ──
        if not uploaded:
            # Log what buttons are available for debugging
            try:
                button_info = await page.evaluate("""
                    () => {
                        const buttons = document.querySelectorAll('button');
                        const info = [];
                        buttons.forEach(btn => {
                            const rect = btn.getBoundingClientRect();
                            if (rect.top > window.innerHeight * 0.4) {
                                info.push({
                                    label: btn.getAttribute('aria-label') || '',
                                    title: btn.getAttribute('title') || '',
                                    text: btn.textContent.trim().substring(0, 30),
                                    class: btn.className.substring(0, 50)
                                });
                            }
                        });
                        return JSON.stringify(info.slice(0, 10));
                    }
                """)
                logger.warning(
                    f"Upload FAILED — available buttons near input: {button_info}"
                )
            except Exception:
                pass

            logger.warning("Could not upload context file — will fall back to prompt pasting")
            await take_screenshot(page, "gemini_upload_failed")
            return False

        # ── Upload succeeded — wait and send instruction ──
        await human_delay(3.0, 1.0)

        # Verify file chip appears
        try:
            file_visible = await page.evaluate("""
                () => {
                    const body = document.body.innerText.toLowerCase();
                    return body.includes('context_module') || body.includes('.txt');
                }
            """)
            if file_visible:
                logger.info("✓ File chip detected in Gemini UI")
            else:
                logger.debug("File chip not detected (may still be processing)")
        except Exception:
            pass

        await human_delay(1.0, 0.5)

        # Send instruction message
        instruction = (
            "I've uploaded a reference document containing study material. "
            "I will now ask you multiple-choice questions based on this material. "
            "For each question, reply with ONLY the correct option letter "
            "followed by the option text. Do not explain."
        )

        typed = await self._type_prompt(page, instruction)
        if typed:
            sent = await self._click_send(page)
            if sent:
                response = await self._wait_for_response(page)
                if response:
                    logger.info(f"✓ Gemini acknowledged context upload: {response[:80]}...")
                    self._context_uploaded = True
                    return True

        logger.warning("Context file uploaded but instruction message failed")
        self._context_uploaded = True
        return True


    # ─── New Chat ───────────────────────────────────────────

    async def start_new_chat(self, page: Page):
        """Start a new chat in Gemini to avoid context pollution."""
        logger.info("Starting new Gemini chat")
        self._context_uploaded = False  # Reset upload flag for new chat
        try:
            # Try clicking the new chat button
            for selector in self.sel_new_chat:
                try:
                    btn = await page.query_selector(selector)
                    if btn and await btn.is_visible():
                        await btn.click()
                        await human_delay(1.5, 0.5)
                        logger.info("✓ New Gemini chat started")
                        return
                except Exception:
                    continue

            # Fallback: navigate to the Gemini URL directly
            gemini_url = self.config.get("gemini.url", "https://gemini.google.com/app")
            await page.goto(gemini_url, wait_until="domcontentloaded", timeout=20000)
            await human_delay(2.0, 0.5)
            logger.info("✓ New Gemini chat started (via navigation)")

        except Exception as e:
            logger.warning(f"Could not start new chat: {e}")


    # ─── Text Cleaning ──────────────────────────────────────

    @staticmethod
    def _clean_response(text: str) -> str:
        """Clean the Gemini response text for answer matching."""
        if not text:
            return ""

        # Remove common Gemini artifacts
        text = text.strip()

        # Remove "Sources" or "Learn more" sections at the end
        for cutoff in ["Sources", "Learn more", "Disclaimer"]:
            idx = text.rfind(cutoff)
            if idx > 0 and idx > len(text) * 0.5:
                text = text[:idx].strip()

        # Remove markdown formatting
        text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)  # Bold
        text = re.sub(r'\*(.+?)\*', r'\1', text)      # Italic
        text = re.sub(r'`(.+?)`', r'\1', text)        # Code

        return text.strip()

    # ─── Health Check ───────────────────────────────────────

    def cleanup_context_files(self):
        """Delete old content files to avoid stale data between runs."""
        from pathlib import Path
        data_dir = Path(__file__).parent.parent / "data"
        if not data_dir.exists():
            return
        # Clean up content files (module_X_content.txt)
        for f in data_dir.glob("module_*_content.txt"):
            try:
                f.unlink()
                logger.info(f"Cleaned up old content file: {f.name}")
            except Exception:
                pass
        # Also clean up any leftover context_module_* files from old code
        for f in data_dir.glob("context_module_*.txt"):
            try:
                f.unlink()
            except Exception:
                pass
        self._context_uploaded = False


    async def is_gemini_ready(self, page: Page) -> bool:
        """Check if Gemini is ready to accept input."""
        try:
            input_el, _ = await try_selectors(page, self.sel_input, timeout=5000)
            return input_el is not None
        except Exception:
            return False
