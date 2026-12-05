"""
═══════════════════════════════════════════════════════════════
  activity_logger.py — Detailed Activity & Error Log
  A human-readable log file that records EVERY action with
  timestamps. Easy to read, easy to debug.
  
  Writes to: logs/activity.log (appends across runs)
  Also writes: logs/errors.log (errors only, for quick scanning)
═══════════════════════════════════════════════════════════════
"""

import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

# Project dirs
PROJECT_DIR = Path(__file__).parent.parent
LOGS_DIR = PROJECT_DIR / "logs"


class ActivityLogger:
    """
    Detailed activity logger that writes human-readable logs.
    
    Two log files:
    1. activity.log — EVERYTHING (actions, navigation, answers, errors)
    2. errors.log   — ERRORS ONLY (quick scanning for problems)
    
    Each entry format:
    ┌─────────────────────────────────────────────────┐
    │ [2026-07-23 22:30:15] [ACTION] [MODULE]         │
    │   Description of what happened                  │
    │   Extra details if any                          │
    └─────────────────────────────────────────────────┘
    
    Usage:
        activity = ActivityLogger()
        activity.log("NAV", "Navigated to quiz 1.2.3")
        activity.log_error("GEMINI", "Empty response", details="Question: What is...")
        activity.log_success("QUIZ", "Quiz 1.2.3 passed with 80%")
    """

    def __init__(self):
        LOGS_DIR.mkdir(parents=True, exist_ok=True)

        self._activity_path = LOGS_DIR / "activity.log"
        self._error_path = LOGS_DIR / "errors.log"

        # Write run separator
        self._write_separator()

    def _write_separator(self):
        """Write a visual separator to mark the start of a new run."""
        sep = (
            "\n"
            "╔═══════════════════════════════════════════════════════════════╗\n"
            f"║  NEW RUN — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}                              ║\n"
            "╚═══════════════════════════════════════════════════════════════╝\n"
        )
        self._append(self._activity_path, sep)
        self._append(self._error_path, sep)

    # ─── Core Logging Methods ───────────────────────────────

    def log(self, module: str, message: str, details: str = None, level: str = "INFO"):
        """
        Log an activity entry.
        
        Args:
            module: Short module name (NAV, QUIZ, GEMINI, MATCH, SUBMIT, etc.)
            message: What happened
            details: Optional extra details
            level: INFO, WARN, ERROR, SUCCESS
        """
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        icon = self._level_icon(level)

        entry = f"[{timestamp}] {icon} [{module:10s}] {message}\n"
        if details:
            # Indent details
            for line in details.strip().split("\n"):
                entry += f"                                  │ {line}\n"

        self._append(self._activity_path, entry)

        # Also write to errors.log if it's an error
        if level in ("ERROR", "CRITICAL"):
            self._append(self._error_path, entry)

    def log_info(self, module: str, message: str, details: str = None):
        self.log(module, message, details, "INFO")

    def log_success(self, module: str, message: str, details: str = None):
        self.log(module, message, details, "SUCCESS")

    def log_warning(self, module: str, message: str, details: str = None):
        self.log(module, message, details, "WARN")

    def log_error(self, module: str, message: str, details: str = None):
        self.log(module, message, details, "ERROR")

    def log_critical(self, module: str, message: str, details: str = None):
        self.log(module, message, details, "CRITICAL")

    # ─── Specialized Log Methods ────────────────────────────

    def log_navigation(self, url: str, target: str = None):
        """Log a page navigation event."""
        msg = f"Navigated to: {url}"
        if target:
            msg = f"Navigated to {target}: {url}"
        self.log("NAV", msg)

    def log_login(self, account_type: str, success: bool, url: str = ""):
        """Log a login attempt."""
        if success:
            self.log_success("LOGIN", f"{account_type.upper()} login successful", url)
        else:
            self.log_error("LOGIN", f"{account_type.upper()} login FAILED", url)

    def log_exploration(self, module_num: int, items_found: int, quizzes_found: int):
        """Log exploration results."""
        self.log_info(
            "EXPLORE",
            f"Module {module_num}: found {items_found} items, {quizzes_found} quizzes"
        )

    def log_quiz_start(self, quiz_number: str, quiz_name: str, attempt: int):
        """Log the start of a quiz attempt."""
        self.log_info(
            "QUIZ",
            f"Starting quiz {quiz_number} — Attempt #{attempt}",
            f"Name: {quiz_name}"
        )

    def log_question(self, q_num: int, question_text: str, options: list):
        """Log a scraped question."""
        opts_text = "\n".join(f"  {opt}" for opt in options[:6])
        self.log_info(
            "SCRAPE",
            f"Question {q_num}: {question_text[:80]}...",
            f"Options:\n{opts_text}"
        )

    def log_gemini_request(self, question_text: str):
        """Log sending a question to Gemini."""
        self.log_info("GEMINI", f"Sending question: {question_text[:80]}...")

    def log_gemini_response(self, response_text: str, elapsed_seconds: float = 0):
        """Log Gemini's response."""
        preview = response_text[:150].replace("\n", " ") if response_text else "(empty)"
        timing = f" ({elapsed_seconds:.1f}s)" if elapsed_seconds else ""
        self.log_info("GEMINI", f"Response received{timing}: {preview}")

    def log_match(self, letter: str, text: str, confidence: float,
                  strategy: str, reasoning: str = ""):
        """Log an answer match result."""
        self.log_info(
            "MATCH",
            f"Matched: {letter}) {text[:50]}... (conf={confidence:.0%}, strategy={strategy})",
            reasoning if reasoning else None
        )

    def log_answer_selected(self, letter: str, text: str, from_cache: bool = False):
        """Log an answer being selected on the quiz page."""
        source = "CACHE" if from_cache else "AI"
        self.log_success("ANSWER", f"Selected [{source}]: {letter}) {text[:60]}")

    def log_submission(self, phase: str, result: str, details: str = None):
        """Log a submission phase."""
        level = "SUCCESS" if result == "submitted" else ("WARN" if result == "warning" else "ERROR")
        self.log(
            "SUBMIT",
            f"{phase}: {result}",
            details,
            level
        )

    def log_grade(self, quiz_number: str, grade: float, marks: str = "",
                  passed: bool = False):
        """Log a quiz grade."""
        level = "SUCCESS" if passed else "WARN"
        msg = f"Quiz {quiz_number}: Grade={grade}%"
        if marks:
            msg += f" ({marks})"
        msg += " — PASSED ✓" if passed else " — FAILED ✗"
        self.log("GRADE", msg, level=level)

    def log_captcha(self, detected: bool):
        """Log CAPTCHA events."""
        if detected:
            self.log_warning("CAPTCHA", "⚠️ CAPTCHA DETECTED — Automation PAUSED")
        else:
            self.log_success("CAPTCHA", "CAPTCHA resolved — Automation RESUMED")

    def log_queue_built(self, total: int, modules: list, start: str, end: str):
        """Log work queue creation."""
        self.log_info(
            "QUEUE",
            f"Work queue built: {total} quizzes",
            f"Modules: {modules}\nRange: {start} → {end}"
        )

    def log_page_state(self, page_type: str, url: str):
        """Log what type of page was detected."""
        self.log_info("PAGE", f"Detected page type: {page_type}", url)

    def log_screenshot(self, filename: str, reason: str = ""):
        """Log when a screenshot is taken."""
        msg = f"Screenshot saved: {filename}"
        if reason:
            msg += f" (reason: {reason})"
        self.log_info("SCREEN", msg)

    def log_run_complete(self, quizzes_completed: int, questions_answered: int,
                         errors: int, duration_seconds: float = 0):
        """Log the final run summary."""
        duration_str = ""
        if duration_seconds > 0:
            mins = int(duration_seconds // 60)
            secs = int(duration_seconds % 60)
            duration_str = f" in {mins}m {secs}s"

        summary = (
            f"Quizzes completed: {quizzes_completed}\n"
            f"Questions answered: {questions_answered}\n"
            f"Errors: {errors}\n"
            f"Duration: {duration_str.strip()}"
        )
        self.log_success("DONE", f"Run complete{duration_str}!", summary)

    # ─── Helpers ────────────────────────────────────────────

    @staticmethod
    def _level_icon(level: str) -> str:
        return {
            "INFO":     "→",
            "SUCCESS":  "✓",
            "WARN":     "⚠",
            "ERROR":    "✗",
            "CRITICAL": "💀",
        }.get(level, "→")

    @staticmethod
    def _append(path: Path, text: str):
        """Append text to a log file."""
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(text)
        except Exception:
            pass  # Never crash because of logging
