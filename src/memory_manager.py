"""
═══════════════════════════════════════════════════════════════
  memory_manager.py — Persistent Memory Layer
  Stores and retrieves: site map, answer cache, quiz results,
  page signatures, and error logs. All data persists to JSON
  files in the memory/ directory across runs.
═══════════════════════════════════════════════════════════════
"""

import json
import logging
import shutil
from typing import Optional, Any
from datetime import datetime

from src.utils import MEMORY_DIR, hash_question

logger = logging.getLogger("quiz_solver")


class MemoryManager:
    """
    Persistent memory layer for the quiz solver.
    
    Stores:
    - site_map.json       → Sidebar structure (items, types, URLs, completion)
    - answer_cache.json   → Question hash → correct answer mapping
    - quiz_results.json   → Quiz ID → grade, attempts, pass/fail history
    - page_signatures.json → URL patterns → page type classification
    - error_log.json      → Error events with timestamps and recovery actions
    """

    def __init__(self):
        MEMORY_DIR.mkdir(parents=True, exist_ok=True)

        self._files = {
            "site_map": MEMORY_DIR / "site_map.json",
            "answer_cache": MEMORY_DIR / "answer_cache.json",
            "quiz_results": MEMORY_DIR / "quiz_results.json",
            "page_signatures": MEMORY_DIR / "page_signatures.json",
            "error_log": MEMORY_DIR / "error_log.json",
        }

        # In-memory stores (loaded from disk on init)
        self.site_map: dict = {}
        self.answer_cache: dict = {}
        self.quiz_results: dict = {}
        self.page_signatures: dict = {}
        self.error_log: list = []

        self._load_all()

    # ─── Disk I/O ───────────────────────────────────────────

    def _load_all(self):
        """Load all memory files from disk."""
        self.site_map = self._load_json("site_map", default={})
        self.answer_cache = self._load_json("answer_cache", default={})
        self.quiz_results = self._load_json("quiz_results", default={})
        self.page_signatures = self._load_json("page_signatures", default={})
        self.error_log = self._load_json("error_log", default=[])
        logger.debug(
            f"Memory loaded: {len(self.site_map)} site items, "
            f"{len(self.answer_cache)} cached answers, "
            f"{len(self.quiz_results)} quiz results"
        )

    def _load_json(self, key: str, default=None) -> Any:
        """Load a single JSON file. Returns default if file doesn't exist or is corrupt."""
        filepath = self._files[key]
        if not filepath.exists():
            return default if default is not None else {}
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data
        except (json.JSONDecodeError, IOError) as e:
            logger.warning(f"Failed to load {filepath.name}: {e}. Using default.")
            if isinstance(e, json.JSONDecodeError):
                try:
                    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                    backup = filepath.with_suffix(f".corrupt.{stamp}.bak")
                    shutil.copy2(filepath, backup)
                    logger.warning(f"Backed up corrupt memory file to {backup.name}")
                except OSError:
                    pass
            return default if default is not None else {}

    def _save_json(self, key: str, data: Any):
        """Save data atomically so a crash cannot corrupt the memory file."""
        filepath = self._files[key]
        tmp_path = filepath.with_suffix(filepath.suffix + ".tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False, default=str)
            tmp_path.replace(filepath)
        except IOError as e:
            logger.error(f"Failed to save {filepath.name}: {e}")
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass

    def save_all(self):
        """Flush all in-memory data to disk."""
        self._save_json("site_map", self.site_map)
        self._save_json("answer_cache", self.answer_cache)
        self._save_json("quiz_results", self.quiz_results)
        self._save_json("page_signatures", self.page_signatures)
        self._save_json("error_log", self.error_log)
        logger.debug("All memory saved to disk.")

    # ─── Site Map Operations ────────────────────────────────

    def get_site_map(self, module_key: str = None) -> dict:
        """
        Get the site map, optionally filtered by module.
        Module key format: "module_1", "module_2", etc.
        """
        if module_key:
            return self.site_map.get(module_key, {})
        return self.site_map

    def set_site_map(self, module_key: str, items: list, module_name: str = ""):
        """
        Save the sidebar items for a module.
        items: list of dicts with keys: text, type, quiz_number, is_completed, url
        """
        self.site_map[module_key] = {
            "items": items,
            "module_name": module_name,
            "last_scanned": datetime.now().isoformat(),
        }
        self._save_json("site_map", self.site_map)
        logger.info(f"Site map updated: {module_key} → {len(items)} items")

    def has_site_map(self, module_key: str = None) -> bool:
        """Check if a site map exists (optionally for a specific module)."""
        if module_key:
            return module_key in self.site_map and len(self.site_map[module_key].get("items", [])) > 0
        return len(self.site_map) > 0

    def mark_item_completed(self, module_key: str, quiz_number: str):
        """Mark a sidebar item as completed in the site map."""
        if module_key in self.site_map:
            items = self.site_map[module_key].get("items", [])
            for item in items:
                if item.get("quiz_number") == quiz_number:
                    item["is_completed"] = True
                    break
            self._save_json("site_map", self.site_map)

    # ─── Answer Cache Operations ────────────────────────────

    def get_cached_answer(self, question_text: str, options: Optional[list] = None) -> Optional[dict]:
        """
        Look up a cached answer for a question (and option order when supplied).
        Returns dict with keys: answer_letter, answer_text, confidence, timestamp
        Or None if not cached.
        """
        q_hash = hash_question(question_text, options=options)
        cached = self.answer_cache.get(q_hash)
        if cached:
            logger.info(f"Cache HIT for question: {question_text[:50]}...")
            return cached
        return None

    def cache_answer(self, question_text: str, answer_letter: str,
                     answer_text: str, confidence: float,
                     options: Optional[list] = None):
        """
        Cache a successful answer for future use.
        Only caches high-confidence answers.
        """
        if confidence < 0.70:
            logger.debug(f"Not caching low-confidence answer ({confidence:.0%})")
            return

        q_hash = hash_question(question_text, options=options)
        self.answer_cache[q_hash] = {
            "question": question_text[:200],  # Store truncated question for debugging
            "answer_letter": answer_letter,
            "answer_text": answer_text,
            "confidence": confidence,
            "timestamp": datetime.now().isoformat(),
            "use_count": self.answer_cache.get(q_hash, {}).get("use_count", 0) + 1,
        }
        self._save_json("answer_cache", self.answer_cache)
        logger.debug(f"Cached answer: {answer_letter}) {answer_text[:50]}...")

    def invalidate_cached_answers(self, question_texts: list):
        """
        Remove cached answers for specific questions.
        Called when a quiz fails — so re-attempts ask Gemini fresh
        instead of reusing the same wrong answers.
        """
        removed = 0
        for item in question_texts:
            if isinstance(item, tuple) and len(item) == 2:
                q_text, opts = item
            else:
                q_text, opts = item, None
            hashes = {hash_question(q_text)}
            if opts is not None:
                hashes.add(hash_question(q_text, options=opts))
            for q_hash in hashes:
                if q_hash in self.answer_cache:
                    del self.answer_cache[q_hash]
                    removed += 1
        if removed > 0:
            self._save_json("answer_cache", self.answer_cache)
            logger.info(f"Invalidated {removed} cached answer(s) for failed quiz")

    # ─── Quiz Results Operations ────────────────────────────

    def get_quiz_result(self, module_number: int, quiz_number: str) -> Optional[dict]:
        """Get the result history for a specific quiz."""
        key = f"m{module_number}_{quiz_number}"
        return self.quiz_results.get(key)

    def save_quiz_result(self, module_number: int, quiz_number: str,
                         grade: float, marks: str, attempt_count: int,
                         pass_threshold: float = 50.0):
        """Save or update quiz result using caller's configured pass threshold."""
        key = f"m{module_number}_{quiz_number}"
        existing = self.quiz_results.get(key, {"attempts": []})
        is_pass = grade >= pass_threshold

        attempt = {
            "grade": grade,
            "marks": marks,
            "attempt_number": attempt_count,
            "timestamp": datetime.now().isoformat(),
            "passed": is_pass,
        }

        if "attempts" not in existing:
            existing["attempts"] = []
        existing["attempts"].append(attempt)
        existing["latest_grade"] = grade
        existing["total_attempts"] = attempt_count
        existing["passed"] = is_pass

        self.quiz_results[key] = existing
        self._save_json("quiz_results", self.quiz_results)
        logger.info(f"Quiz result saved: {key} → Grade: {grade}%")

    def is_quiz_passed(self, module_number: int, quiz_number: str,
                       min_grade: float = 50) -> bool:
        """Check if a quiz has been passed with the minimum grade."""
        result = self.get_quiz_result(module_number, quiz_number)
        if result and result.get("latest_grade", 0) >= min_grade:
            return True
        return False

    # ─── Page Signatures ────────────────────────────────────

    def save_page_signature(self, url_pattern: str, page_type: str,
                            identifying_elements: list):
        """
        Save a page type signature for future recognition.
        page_type: "quiz_page", "landing_page", "summary_page", "results_page",
                   "topic_page", "unknown"
        """
        self.page_signatures[url_pattern] = {
            "page_type": page_type,
            "identifying_elements": identifying_elements,
            "last_seen": datetime.now().isoformat(),
        }
        self._save_json("page_signatures", self.page_signatures)

    def identify_page_type(self, url: str) -> Optional[str]:
        """Try to identify a page type from its URL using stored signatures."""
        for pattern, sig in self.page_signatures.items():
            if pattern in url:
                return sig.get("page_type")
        return None

    # ─── Error Log ──────────────────────────────────────────

    def log_error(self, error_type: str, message: str,
                  recovery_action: str = "", context: dict = None):
        """Log an error event with context for future learning."""
        entry = {
            "timestamp": datetime.now().isoformat(),
            "error_type": error_type,
            "message": message,
            "recovery_action": recovery_action,
            "context": context or {},
        }
        self.error_log.append(entry)
        # Keep only last 500 errors
        if len(self.error_log) > 500:
            self.error_log = self.error_log[-500:]
        self._save_json("error_log", self.error_log)
        logger.debug(f"Error logged: [{error_type}] {message}")

    def get_recent_errors(self, error_type: str = None, count: int = 10) -> list:
        """Get recent errors, optionally filtered by type."""
        errors = self.error_log
        if error_type:
            errors = [e for e in errors if e.get("error_type") == error_type]
        return errors[-count:]

    def get_error_count(self, error_type: str, since_minutes: int = 30) -> int:
        """Count errors of a type within the last N minutes."""
        cutoff = datetime.now().timestamp() - (since_minutes * 60)
        count = 0
        for e in self.error_log:
            try:
                ts = datetime.fromisoformat(e["timestamp"]).timestamp()
                if ts >= cutoff and e.get("error_type") == error_type:
                    count += 1
            except (ValueError, KeyError):
                continue
        return count

    # ─── Stats ──────────────────────────────────────────────

    def get_stats(self) -> dict:
        """Get summary statistics of the memory store."""
        total_quizzes = len(self.quiz_results)
        passed = sum(1 for q in self.quiz_results.values() if q.get("passed"))
        failed = total_quizzes - passed
        cached_answers = len(self.answer_cache)
        total_errors = len(self.error_log)

        return {
            "total_quizzes_attempted": total_quizzes,
            "quizzes_passed": passed,
            "quizzes_failed": failed,
            "cached_answers": cached_answers,
            "total_errors": total_errors,
            "site_map_modules": len(self.site_map),
        }
