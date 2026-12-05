"""
═══════════════════════════════════════════════════════════════
  utils.py — Shared Utilities
  Logging, screenshots, sound alerts, human-like delays,
  quiz number parsing, config loading, and helper functions.
═══════════════════════════════════════════════════════════════
"""

import os
import sys
import time
import random
import hashlib
import inspect
import logging
import yaml
from pathlib import Path
from datetime import datetime
from dataclasses import dataclass
from typing import Optional

# ─── Project Paths ────────────────────────────────────────────────────────────

PROJECT_ROOT = Path(__file__).parent.parent.resolve()
CONFIG_DIR = PROJECT_ROOT / "config"

if getattr(sys, 'frozen', False):
    PERSISTENT_DIR = Path(sys.executable).parent.resolve()
else:
    PERSISTENT_DIR = PROJECT_ROOT

PROFILES_DIR = PERSISTENT_DIR / "profiles"
MEMORY_DIR = PERSISTENT_DIR / "memory"
SCREENSHOTS_DIR = PERSISTENT_DIR / "screenshots"
LOGS_DIR = PERSISTENT_DIR / "logs"

# Ensure all directories exist
for d in [PROFILES_DIR, MEMORY_DIR, SCREENSHOTS_DIR, LOGS_DIR,
          PROFILES_DIR / "quiz-profile", PROFILES_DIR / "gemini-profile"]:
    d.mkdir(parents=True, exist_ok=True)


# ─── Data Classes ───────────────────────────────────────────

@dataclass
class QuizOption:
    """Represents a single MCQ option."""
    index: int           # 0-based index
    letter: str          # A, B, C, D...
    text: str            # The option text
    element: object = None  # Playwright ElementHandle (set during scraping)

    def __str__(self):
        return f"{self.letter}. {self.text}"


@dataclass
class QuizQuestion:
    """Represents a scraped quiz question with its options."""
    question_text: str
    options: list  # list[QuizOption]
    page_number: int = 1
    question_number: int = 0
    screenshot_path: Optional[str] = None

    def formatted_for_gemini(self, template: str) -> str:
        """Format this question using the Gemini prompt template."""
        options_text = "\n".join(
            f"{opt.letter}) {opt.text}" for opt in self.options
        )
        return template.format(
            question=self.question_text,
            options=options_text
        )

    def __str__(self):
        opts = "\n  ".join(str(o) for o in self.options)
        return f"Q{self.question_number}: {self.question_text}\n  {opts}"


@dataclass
class MatchResult:
    """Result of matching an AI response to a quiz option."""
    option: Optional[QuizOption]
    confidence: float       # 0.0 to 1.0
    strategy: str           # "letter", "exact", "fuzzy", "keyword", "none"
    ai_response: str = ""   # Raw AI response text
    reasoning: str = ""     # Why this match was chosen

    @property
    def is_confident(self) -> bool:
        return self.confidence >= 0.60 and self.option is not None


@dataclass
class SidebarItem:
    """Represents an item in the Moodle sidebar."""
    text: str                          # Display text
    item_type: str = "unknown"         # "quiz", "topic", "assessment", "unknown"
    quiz_number: Optional[str] = None  # e.g., "1.2.3"
    is_completed: bool = False
    url: Optional[str] = None
    module_name: Optional[str] = None
    module_number: Optional[int] = None

    @property
    def is_quiz(self) -> bool:
        return self.item_type == "quiz"


@dataclass
class QuizResult:
    """Result of a quiz attempt."""
    quiz_number: str
    module_number: int
    grade: float            # Percentage (0-100)
    marks: str              # e.g., "1.00/2.00"
    attempt_count: int
    passed: bool
    timestamp: str = ""

    def __post_init__(self):
        if not self.timestamp:
            self.timestamp = datetime.now().isoformat()


# ─── Config Loading ─────────────────────────────────────────

class Config:
    """Loads and provides access to settings.yaml and moodle_selectors.yaml."""

    def __init__(self):
        self._settings = {}
        self._selectors = {}
        self.load()

    def load(self):
        """Load both config files from disk."""
        settings_path = CONFIG_DIR / "settings.yaml"
        selectors_path = CONFIG_DIR / "moodle_selectors.yaml"

        if settings_path.exists():
            with open(settings_path, "r", encoding="utf-8") as f:
                self._settings = yaml.safe_load(f) or {}
        else:
            raise FileNotFoundError(f"Settings file not found: {settings_path}")

        if selectors_path.exists():
            with open(selectors_path, "r", encoding="utf-8") as f:
                self._selectors = yaml.safe_load(f) or {}
        else:
            raise FileNotFoundError(f"Selectors file not found: {selectors_path}")

    def get(self, dotpath: str, default=None):
        """
        Get a config value using dot notation.
        Example: config.get("quiz.delay_before_answer", 1.5)
        """
        keys = dotpath.split(".")
        value = self._settings
        for key in keys:
            if isinstance(value, dict) and key in value:
                value = value[key]
            else:
                return default
        return value

    def selector(self, dotpath: str) -> list:
        """
        Get selector(s) using dot notation. Always returns a list.
        Example: config.selector("quiz_page.question_text")
        """
        keys = dotpath.split(".")
        value = self._selectors
        for key in keys:
            if isinstance(value, dict) and key in value:
                value = value[key]
            else:
                return []
        if isinstance(value, str):
            return [value]
        if isinstance(value, list):
            return value
        return []


def apply_night_config_overrides(config: Config) -> None:
    """Apply quiet overnight timeouts & retry defaults in memory without altering settings.yaml."""
    # Config stores loaded YAML in _settings; preserve .data fallback for test doubles.
    data = getattr(config, "_settings", None)
    if not isinstance(data, dict):
        data = getattr(config, "data", None)
    if not isinstance(data, dict):
        return
    night = data.setdefault("night", {})
    night["enabled"] = True
    night.setdefault("verify_passes", 3)
    night.setdefault("verify_cooldown", 15.0)
    night.setdefault("final_pass_cooldown", 25.0)
    data.setdefault("captcha", {})["sound_alert"] = False
    gem = data.setdefault("gemini", {})
    gem["max_wait_seconds"] = max(120, int(gem.get("max_wait_seconds", 45) or 45))
    qz = data.setdefault("quiz", {})
    qz["max_reattempts"] = max(4, int(qz.get("max_reattempts", 3) or 3))


# ─── Logger Setup ───────────────────────────────────────────

def setup_logger(name: str = "quiz_solver", level: str = "INFO") -> logging.Logger:
    """Create a logger that writes to both console and log file."""
    logger = logging.getLogger(name)
    log_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(log_level)

    if logger.handlers:
        for h in logger.handlers:
            if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler):
                h.setLevel(log_level)
        return logger  # Already configured

    # File handler — timestamped log file
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = LOGS_DIR / f"run_{timestamp}.log"
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)  # Always log everything to file
    file_fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%H:%M:%S"
    )
    file_handler.setFormatter(file_fmt)
    logger.addHandler(file_handler)

    # Console handler — cleaner format
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(log_level)
    console_fmt = logging.Formatter("%(asctime)s | %(levelname)-8s | %(message)s", datefmt="%H:%M:%S")
    console_handler.setFormatter(console_fmt)
    logger.addHandler(console_handler)

    return logger


# ─── Screenshot Helper ──────────────────────────────────────

async def take_screenshot(page, label: str = "screenshot", save_dir: Path = None) -> str:
    """
    Take a screenshot of the current page and save it.
    Returns the file path of the saved screenshot.
    """
    if save_dir is None:
        save_dir = SCREENSHOTS_DIR

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    # Sanitize label for filename
    safe_label = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)
    filename = f"{timestamp}_{safe_label}.png"
    filepath = save_dir / filename

    try:
        await page.screenshot(path=str(filepath), full_page=True)
        return str(filepath)
    except Exception as e:
        logging.getLogger("quiz_solver").warning(f"Screenshot failed: {e}")
        return ""


# ─── Sound Alert ────────────────────────────────────────────

def play_alert_sound(frequency: int = 1000, duration: int = 500, repeat: int = 3):
    """
    Play an alert sound (Windows only).
    Falls back to console bell on other platforms.
    """
    try:
        if sys.platform == "win32":
            import winsound
            for i in range(repeat):
                winsound.Beep(frequency, duration)
                if i < repeat - 1:
                    time.sleep(0.2)
        else:
            # Fallback: console bell
            for _ in range(repeat):
                print("\a", end="", flush=True)
                time.sleep(0.3)
    except Exception:
        # Silent fallback — don't crash on sound errors
        pass


# ─── Human-Like Delays ──────────────────────────────────────

async def human_delay(base_seconds: float, jitter: float = 0.5):
    """
    Wait for a human-like duration with random jitter.
    Example: human_delay(1.5, 0.5) waits between 1.0 and 2.0 seconds.
    """
    import asyncio
    actual = base_seconds + random.uniform(-jitter, jitter)
    actual = max(0.1, actual)  # Never wait less than 0.1s
    await asyncio.sleep(actual)


def sync_delay(base_seconds: float, jitter: float = 0.5):
    """Synchronous version of human_delay."""
    actual = base_seconds + random.uniform(-jitter, jitter)
    actual = max(0.1, actual)
    time.sleep(actual)


# ─── Quiz Number Utilities ──────────────────────────────────

def parse_quiz_number(text: str) -> Optional[str]:
    """
    Extract a quiz number like "1.2.3" from text like "Quiz : 1.2.3 Green IT Opportunity".
    Returns the number string or None if not found.
    """
    import re
    # Match patterns like "1.1.1", "1.2.3", "4.1.3" while rejecting "1.1.B" or "1.1.1.2".
    match = re.search(r'(?<![\d.])(\d+\.\d+\.\d+)(?![\d.A-Za-z])', text)
    if match:
        return match.group(1)
    # Try 2-part numbers like "1.2"
    match = re.search(r'(?<![\d.])(\d+\.\d+)(?![\d.A-Za-z])', text)
    if match:
        return match.group(1)
    return None


def quiz_number_tuple(num_str: str) -> tuple:
    """
    Convert "1.2.3" to (1, 2, 3) for comparison.
    Handles both "1.2.3" and "1.2" formats.
    """
    try:
        parts = num_str.strip().split(".")
        return tuple(int(p) for p in parts)
    except (ValueError, AttributeError):
        return (0,)


def is_in_range(quiz_num: str, start: str, end: str) -> bool:
    """
    Check if a quiz number falls within the given range (inclusive).
    Example: is_in_range("1.2.3", "1.1.1", "4.1.3") -> True
    """
    q = quiz_number_tuple(quiz_num)
    s = quiz_number_tuple(start)
    e = quiz_number_tuple(end)
    # Pad to common length so "1.1" covers "1.1.1".."1.1.999".
    width = max(len(q), len(s), len(e))
    q = q + (0,) * (width - len(q))
    s = s + (0,) * (width - len(s))
    e = e + (999,) * (width - len(e))
    return s <= q <= e


def parse_quiz_spec(spec_string: str) -> list:
    """
    Parse a flexible quiz selection string into a list of matchers.
    
    Supported formats:
        "1.1.1-1.4.4"           → range from 1.1.1 to 1.4.4
        "1.2.3"                 → single quiz 1.2.3
        "1.1.1-1.4.4, 1.5.3"   → range + single
        "1.1.1-1.4.4, 1.5.3, 1.5.7"  → range + multiple singles
        "all" or ""             → match everything
    
    Returns:
        List of dicts: [{"type": "range", "start": "1.1.1", "end": "1.4.4"},
                        {"type": "single", "quiz": "1.5.3"}]
    """
    if not spec_string or spec_string.strip().lower() == "all":
        return [{"type": "range", "start": "0.0.0", "end": "99.99.99"}]

    parts = [p.strip() for p in spec_string.split(",")]
    matchers = []

    for part in parts:
        if not part:
            continue

        if "-" in part:
            # Range: "1.1.1-1.4.4"
            range_parts = part.split("-", 1)
            start = range_parts[0].strip()
            end = range_parts[1].strip()
            matchers.append({"type": "range", "start": start, "end": end})
        else:
            # Single: "1.2.3"
            matchers.append({"type": "single", "quiz": part.strip()})

    return matchers if matchers else [{"type": "range", "start": "0.0.0", "end": "99.99.99"}]


def matches_quiz_spec(quiz_num: str, spec: list) -> bool:
    """
    Check if a quiz number matches any of the parsed quiz spec matchers.
    
    Args:
        quiz_num: Quiz number like "1.2.3"
        spec: Parsed spec from parse_quiz_spec()
    
    Returns:
        True if the quiz matches any range or single in the spec.
    """
    for matcher in spec:
        if matcher["type"] == "range":
            if is_in_range(quiz_num, matcher["start"], matcher["end"]):
                return True
        elif matcher["type"] == "single":
            if quiz_num == matcher["quiz"]:
                return True
    return False


def format_quiz_spec(spec: list) -> str:
    """Format a parsed quiz spec back to a readable string."""
    parts = []
    for matcher in spec:
        if matcher["type"] == "range":
            parts.append(f"{matcher['start']}-{matcher['end']}")
        elif matcher["type"] == "single":
            parts.append(matcher["quiz"])
    return ", ".join(parts)


def is_quiz_item(text: str) -> bool:
    """
    Determine if a sidebar item text represents a quiz (not a topic).
    Quizzes typically start with "Quiz :" or "Quiz:" prefix.
    """
    normalized = text.strip().lower()
    return normalized.startswith("quiz") and ":" in normalized


def extract_grade_percentage(text: str) -> Optional[float]:
    """
    Extract a grade percentage from text like "5.00 out of 10.00 (50%)" or "50%".
    Returns the percentage as a float, or None if not found.
    """
    import re
    # Try percentage pattern first: (50%)
    match = re.search(r'\((\d+(?:\.\d+)?)%\)', text)
    if match:
        return float(match.group(1))
    # Try "X out of Y" pattern
    match = re.search(r'(\d+(?:\.\d+)?)\s*(?:out of|/)\s*(\d+(?:\.\d+)?)', text)
    if match:
        numerator = float(match.group(1))
        denominator = float(match.group(2))
        if denominator > 0:
            return (numerator / denominator) * 100
    # Try standalone percentage: 50%
    match = re.search(r'(\d+(?:\.\d+)?)%', text)
    if match:
        return float(match.group(1))
    return None


def extract_marks(text: str) -> Optional[str]:
    """
    Extract marks like "1.00/2.00" from text.
    """
    import re
    match = re.search(r'(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)', text)
    if match:
        return f"{match.group(1)}/{match.group(2)}"
    return None


# ─── Text Hashing ───────────────────────────────────────────

def _normalize_option_texts(options: Optional[list]) -> list:
    out = []
    for opt in options or ():
        if isinstance(opt, str):
            txt = opt
        elif hasattr(opt, "text"):
            txt = str(getattr(opt, "text") or "")
        elif isinstance(opt, dict):
            txt = str(opt.get("text") or "")
        else:
            txt = str(opt or "")
        cleaned = " ".join(txt.strip().lower().split())
        if cleaned:
            out.append(cleaned)
    return out


def hash_question(question_text: str, options: Optional[list] = None) -> str:
    """Create a consistent hash of a question (and ordered options when supplied)."""
    normalized = " ".join(question_text.strip().lower().split())
    opt_texts = _normalize_option_texts(options)
    if opt_texts:
        normalized = normalized + " || " + " | ".join(opt_texts)
    return hashlib.md5(normalized.encode("utf-8")).hexdigest()


def call_with_optional_kwargs(fn, *args, **optional_kwargs):
    """Call `fn(*args, **accepted)` passing optional kwargs only if `fn` accepts them."""
    try:
        params = inspect.signature(fn).parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        accepted = (
            optional_kwargs
            if has_varkw
            else {k: v for k, v in optional_kwargs.items() if k in params}
        )
    except (TypeError, ValueError):
        accepted = {}
    return fn(*args, **accepted)


def harden_secret_file(path: Path) -> None:
    """Restrict credential file permissions on POSIX platforms."""
    if os.name == "posix":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


# ─── Selector Helper ───────────────────────────────────────

async def try_selectors(page, selectors: list, timeout: int = 5000, state: str = "visible"):
    """
    Try multiple CSS selectors and return the first element found.
    Returns (element, selector_used) or (None, None) if none found.
    """
    for selector in selectors:
        try:
            element = await page.wait_for_selector(selector, timeout=timeout, state=state)
            if element:
                return element, selector
        except Exception:
            continue
    return None, None


async def try_click(page, selectors: list, timeout: int = 5000):
    """
    Try clicking the first matching selector from a list.
    Returns True if click succeeded, False otherwise.
    """
    for selector in selectors:
        try:
            element = await page.wait_for_selector(selector, timeout=timeout, state="visible")
            if element:
                await element.click()
                return True
        except Exception:
            continue
    return False


async def get_page_text(page) -> str:
    """Get the full text content of the page body."""
    try:
        return await page.inner_text("body")
    except Exception:
        return ""


async def is_element_visible(page, selectors: list) -> bool:
    """Check if any of the given selectors match a visible element."""
    for selector in selectors:
        try:
            element = await page.query_selector(selector)
            if element and await element.is_visible():
                return True
        except Exception:
            continue
    return False
