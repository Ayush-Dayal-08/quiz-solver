"""
═══════════════════════════════════════════════════════════════
  dashboard.py — Rich Terminal Live Dashboard
  Beautiful real-time monitoring UI using the Rich library.
  Shows: status, progress, current question, confidence,
  CAPTCHA status, activity log, and statistics.
═══════════════════════════════════════════════════════════════
"""

import logging
from datetime import datetime
from typing import Optional
from collections import deque

from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.progress import Progress, BarColumn, TextColumn, TaskID
from rich import box

logger = logging.getLogger("quiz_solver")
console = Console()


class Dashboard:
    """
    Rich terminal dashboard for real-time monitoring.
    
    ╭──────────────── Quiz Solver Dashboard ────────────────────╮
    │  Status: ▶ SOLVING         Module: 1 - FUNDAMENTALS       │
    │  Quiz:   1.2.3 Green IT    Progress: 5/12 quizzes         │
    │  Q3/5:   "What is green computing..."                     │
    │  Answer: B) Green assets   Confidence: 92%                │
    │  CAPTCHA: ✅ Clear          Errors: 0                      │
    │                                                            │
    │  ┌─ Activity Log ──────────────────────────────────────┐   │
    │  │ 14:30 ✓ Quiz 1.2.2 completed — Grade: 80%          │   │
    │  │ 14:29 → Sending Q5 to Gemini...                     │   │
    │  └─────────────────────────────────────────────────────┘   │
    ╰────────────────────────────────────────────────────────────╯
    """

    def __init__(self, max_log_lines: int = 15):
        self.console = console
        self.max_log_lines = max_log_lines

        # State
        self.status: str = "INITIALIZING"
        self.status_emoji: str = "⏳"
        self.module_name: str = ""
        self.current_quiz: str = ""
        self.quiz_progress: str = "0/0"
        self.current_question: str = ""
        self.question_progress: str = "0/0"
        self.current_answer: str = ""
        self.confidence: float = 0.0
        self.captcha_status: str = "✅ Clear"
        self.error_count: int = 0
        self.quizzes_passed: int = 0
        self.quizzes_failed: int = 0
        self.total_questions_answered: int = 0

        # Activity log (deque for efficient append/pop)
        self.activity_log: deque = deque(maxlen=max_log_lines)

        # Live display handle
        self._live: Optional[Live] = None
        self._enabled: bool = True

    def disable(self):
        """Disable the dashboard (for non-interactive mode)."""
        self._enabled = False

    # ─── State Updates ──────────────────────────────────────

    def set_status(self, status: str, emoji: str = "▶"):
        self.status = status
        self.status_emoji = emoji

    def set_module(self, name: str):
        self.module_name = name

    def set_quiz(self, quiz_name: str, current: int, total: int):
        self.current_quiz = quiz_name
        self.quiz_progress = f"{current}/{total}"

    def set_question(self, text: str, current: int, total: int):
        # Truncate long questions
        self.current_question = text[:80] + "..." if len(text) > 80 else text
        self.question_progress = f"{current}/{total}"

    def set_answer(self, answer: str, confidence: float):
        self.current_answer = answer
        self.confidence = confidence

    def set_captcha(self, is_detected: bool):
        if is_detected:
            self.captcha_status = "🚨 DETECTED — Waiting for user"
        else:
            self.captcha_status = "✅ Clear"

    def increment_errors(self):
        self.error_count += 1

    def quiz_completed(self, passed: bool):
        if passed:
            self.quizzes_passed += 1
        else:
            self.quizzes_failed += 1

    def question_answered(self):
        self.total_questions_answered += 1

    # ─── Activity Log ──────────────────────────────────────

    def log(self, message: str, icon: str = "→"):
        """Add an entry to the activity log."""
        timestamp = datetime.now().strftime("%H:%M:%S")
        entry = f"{timestamp}  {icon} {message}"
        self.activity_log.append(entry)
        logger.info(message)

    def log_success(self, message: str):
        self.log(message, icon="✓")

    def log_warning(self, message: str):
        self.log(message, icon="⚠")

    def log_error(self, message: str):
        self.log(message, icon="✗")
        self.increment_errors()

    def log_info(self, message: str):
        self.log(message, icon="→")

    # ─── Rendering ──────────────────────────────────────────

    def _build_panel(self) -> Panel:
        """Build the dashboard panel for display."""
        # Status section
        status_table = Table(show_header=False, box=None, padding=(0, 2))
        status_table.add_column("Label", style="bold cyan", width=12)
        status_table.add_column("Value", style="white")
        status_table.add_column("Label2", style="bold cyan", width=12)
        status_table.add_column("Value2", style="white")

        status_table.add_row(
            "Status:", f"{self.status_emoji} {self.status}",
            "Module:", self.module_name or "—",
        )
        status_table.add_row(
            "Quiz:", self.current_quiz or "—",
            "Progress:", self.quiz_progress,
        )
        status_table.add_row(
            f"Q{self.question_progress}:", self.current_question or "—",
            "", "",
        )

        # Confidence color
        conf_pct = f"{self.confidence:.0%}"
        if self.confidence >= 0.8:
            conf_style = "bold green"
        elif self.confidence >= 0.6:
            conf_style = "bold yellow"
        else:
            conf_style = "bold red"

        status_table.add_row(
            "Answer:", self.current_answer or "—",
            "Confidence:", Text(conf_pct, style=conf_style),
        )
        status_table.add_row(
            "CAPTCHA:", Text(self.captcha_status),
            "Errors:", str(self.error_count),
        )

        # Stats row
        stats_text = (
            f"  📊 Passed: {self.quizzes_passed}  |  "
            f"Failed: {self.quizzes_failed}  |  "
            f"Questions Answered: {self.total_questions_answered}"
        )

        # Activity log
        log_lines = list(self.activity_log)
        if not log_lines:
            log_lines = ["  Waiting to start..."]

        log_panel = Panel(
            "\n".join(log_lines),
            title="Activity Log",
            border_style="dim",
            box=box.ROUNDED,
        )

        # Combine everything
        from rich.console import Group
        content = Group(
            status_table,
            Text(stats_text, style="dim"),
            Text(""),
            log_panel,
        )

        return Panel(
            content,
            title="[bold bright_white]🎓 Quiz Solver Dashboard[/]",
            border_style="bright_cyan",
            box=box.DOUBLE_EDGE,
            padding=(1, 2),
        )

    # ─── Lifecycle ──────────────────────────────────────────

    async def start(self):
        """Start the live dashboard display."""
        if not self._enabled:
            return
        self._live = Live(
            self._build_panel(),
            console=self.console,
            refresh_per_second=4,
            transient=True,
            vertical_overflow="crop",
        )
        self._live.start()
        self.log_info("Dashboard started")

    async def update(self):
        """Refresh the dashboard display."""
        if self._live and self._enabled:
            try:
                self._live.update(self._build_panel())
            except Exception:
                pass  # Don't crash on display errors

    async def stop(self):
        """Stop the live dashboard display."""
        if self._live:
            try:
                self._live.stop()
            except Exception:
                pass
            self._live = None

    # ─── Static Display Methods ─────────────────────────────

    @staticmethod
    def print_banner():
        """Print the startup banner."""
        banner = """
╔═══════════════════════════════════════════════════════════════╗
║                                                               ║
║     🎓  MOODLE QUIZ SOLVER                                    ║
║     ─────────────────────                                     ║
║     Automated Quiz Solver with Gemini AI                      ║
║                                                               ║
║     • Dual Browser Contexts (Quiz + Gemini)                   ║
║     • Intelligent Answer Matching                             ║
║     • CAPTCHA Detection & Human-in-the-Loop                   ║
║     • Persistent Memory & Self-Adapting                       ║
║                                                               ║
╚═══════════════════════════════════════════════════════════════╝
        """
        console.print(banner, style="bright_cyan")

    @staticmethod
    def print_summary(stats: dict):
        """Print a final summary report."""
        table = Table(
            title="📊 Final Summary",
            box=box.DOUBLE_EDGE,
            border_style="bright_cyan",
        )
        table.add_column("Metric", style="bold cyan")
        table.add_column("Value", style="bold white", justify="right")

        table.add_row("Quizzes Attempted", str(stats.get("total_quizzes_attempted", 0)))
        table.add_row("Quizzes Passed", f"[green]{stats.get('quizzes_passed', 0)}[/]")
        table.add_row("Quizzes Failed", f"[red]{stats.get('quizzes_failed', 0)}[/]")
        table.add_row("Cached Answers", str(stats.get("cached_answers", 0)))
        table.add_row("Total Errors", str(stats.get("total_errors", 0)))

        console.print()
        console.print(table)
        console.print()
