"""
═══════════════════════════════════════════════════════════════
  ws_reporter.py — WebSocket Progress Reporter
  
  Drop-in replacement for the Rich terminal Dashboard.
  EXACT same method signatures as Dashboard class.
═══════════════════════════════════════════════════════════════
"""

import json
import asyncio
import logging
from datetime import datetime
from typing import Optional

logger = logging.getLogger("ws_reporter")


class WSReporter:
    """
    Drop-in replacement for Dashboard.
    Every method matches Dashboard's EXACT signature.
    """

    def __init__(self, ws, task_id: str):
        self.ws = ws
        self.task_id = task_id
        self._running = True

        # ─── Mirror ALL Dashboard properties ──────────────
        self.status = ""
        self.status_emoji = ""
        self.module_name = ""
        self.current_quiz = ""
        self.quiz_progress = ""
        self.current_question = ""
        self.question_progress = ""
        self.current_answer = ""
        self.confidence = 0.0
        self.captcha_status = "✅ Clear"

        # Counters
        self.quizzes_passed = 0
        self.quizzes_failed = 0
        self.error_count = 0
        self.total_questions_answered = 0

    # ═══════════════════════════════════════════════════════
    #  EXACT Dashboard Method Signatures
    # ═══════════════════════════════════════════════════════

    def set_status(self, status: str, emoji: str = "▶"):
        """Dashboard.set_status(self, status: str, emoji: str = "▶")"""
        self.status = status
        self.status_emoji = emoji

    def set_module(self, name: str):
        """Dashboard.set_module(self, name: str)"""
        self.module_name = name

    def set_quiz(self, quiz_name: str, current: int, total: int):
        """Dashboard.set_quiz(self, quiz_name: str, current: int, total: int)"""
        self.current_quiz = quiz_name
        self.quiz_progress = f"{current}/{total}"

    def set_question(self, text: str, current: int, total: int):
        """Dashboard.set_question(self, text: str, current: int, total: int)"""
        self.current_question = text[:80] + "..." if len(text) > 80 else text
        self.question_progress = f"{current}/{total}"

    def set_answer(self, answer: str, confidence: float):
        """Dashboard.set_answer(self, answer: str, confidence: float)"""
        self.current_answer = answer
        self.confidence = confidence

    def set_captcha(self, is_detected: bool):
        """Dashboard.set_captcha(self, is_detected: bool)"""
        if is_detected:
            self.captcha_status = "🚨 DETECTED"
        else:
            self.captcha_status = "✅ Clear"

    def increment_errors(self):
        """Dashboard.increment_errors(self)"""
        self.error_count += 1

    def quiz_completed(self, passed: bool):
        """Dashboard.quiz_completed(self, passed: bool)"""
        if passed:
            self.quizzes_passed += 1
        else:
            self.quizzes_failed += 1

    def question_answered(self):
        """Dashboard.question_answered(self)"""
        self.total_questions_answered += 1

    # ─── Logging (match Dashboard.log* signatures) ────────

    def log(self, message: str, icon: str = "→"):
        """Dashboard.log(self, message: str, icon: str = "→")"""
        logger.info(message)
        asyncio.ensure_future(self._send_log(f"{icon} {message}"))

    def log_success(self, message: str):
        """Dashboard.log_success(self, message: str)"""
        self.log(message, icon="✓")

    def log_warning(self, message: str):
        """Dashboard.log_warning(self, message: str)"""
        self.log(message, icon="⚠")

    def log_error(self, message: str):
        """Dashboard.log_error(self, message: str)"""
        self.log(message, icon="✗")
        self.increment_errors()

    def log_info(self, message: str):
        """Dashboard.log_info(self, message: str)"""
        self.log(message, icon="→")

    # ─── Update (push state to server) ────────────────────

    async def update(self):
        """Dashboard.update(self) — push current state to server."""
        await self._send_status()

    # ═══════════════════════════════════════════════════════
    #  WebSocket Communication
    # ═══════════════════════════════════════════════════════

    async def _send_status(self):
        """Send full status to server."""
        data = {
            "task_id": self.task_id,
            "status": "running",
            "current_module": self.module_name or None,
            "current_item": self.current_quiz or self.status,
            "progress_text": self.status,
            "quizzes_attempted": self.quizzes_passed + self.quizzes_failed,
            "quizzes_passed": self.quizzes_passed,
            "quizzes_failed": self.quizzes_failed,
            "errors": self.error_count,
        }
        try:
            await self.ws.send(json.dumps({"type": "status", "data": data}))
        except Exception as e:
            logger.debug(f"Send status failed: {e}")

    async def _send_log(self, message: str):
        """Send log message to server."""
        try:
            await self.ws.send(json.dumps({
                "type": "log",
                "data": {"task_id": self.task_id, "message": message},
            }))
        except Exception as e:
            logger.debug(f"Send log failed: {e}")

    async def send_log(self, message: str):
        """Public alias."""
        await self._send_log(message)

    async def send_status(self, **kwargs):
        """Send status with overrides."""
        if "progress_text" in kwargs:
            self.status = kwargs["progress_text"]
        await self._send_status()

    async def task_complete(self, status: str = "completed"):
        """Mark task as complete."""
        try:
            await self.ws.send(json.dumps({
                "type": "task_complete",
                "data": {
                    "task_id": self.task_id,
                    "status": status,
                    "quizzes_attempted": self.quizzes_passed + self.quizzes_failed,
                    "quizzes_passed": self.quizzes_passed,
                    "quizzes_failed": self.quizzes_failed,
                    "errors": self.error_count,
                },
            }))
        except Exception as e:
            logger.debug(f"Send task_complete failed: {e}")

    # ─── Assessment Permission ────────────────────────────

    async def request_assessment_permission(self) -> str:
        """Ask dashboard user for assessment permission."""
        try:
            await self.ws.send(json.dumps({
                "type": "assessment_request",
                "data": {"task_id": self.task_id},
            }))
            await self._send_log("⚠ Waiting for assessment permission...")

            while True:
                raw = await asyncio.wait_for(self.ws.recv(), timeout=300)
                msg = json.loads(raw)
                if msg.get("type") == "assessment_response":
                    action = msg.get("data", {}).get("action", "skip")
                    await self._send_log(f"Assessment: {action}")
                    return action
                elif msg.get("type") == "command":
                    if msg.get("data", {}).get("action") == "cancel":
                        return "skip"
        except asyncio.TimeoutError:
            await self._send_log("Assessment timed out — skipping")
            return "skip"
        except Exception as e:
            logger.error(f"Assessment error: {e}")
            return "skip"

    # ─── Heartbeat ────────────────────────────────────────

    async def heartbeat_loop(self):
        while self._running:
            try:
                await self.ws.send(json.dumps({"type": "heartbeat"}))
                await asyncio.sleep(30)
            except Exception:
                break

    def stop(self):
        self._running = False
