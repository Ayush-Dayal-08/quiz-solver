"""
web/bridge.py — Unified thread-safe dashboard bridge.

Serves both the FastAPI Web Command Center (via `python dashboard.py` /
`web.server`) and direct CLI runs (via `python run_os.py`), keeping telemetry,
live viewport streaming, Pause/Resume, analytics/ETA, Cloudflare Quick Tunnel,
and Telegram startup notifications in a single shared model.
"""

import asyncio
from collections import deque
from datetime import datetime
import io
import json
import logging
from pathlib import Path
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from src.dashboard import Dashboard
from src.utils import LOGS_DIR, MEMORY_DIR, SCREENSHOTS_DIR
from web.tunnel import (
    get_configured_access_token,
    launch_quick_tunnel,
    send_telegram_start_alert,
    terminate_tunnel,
)

logger = logging.getLogger("quiz_solver")


class DashboardBridge(Dashboard):
    """Unified thread-safe telemetry sink shared by engines, CLI, and FastAPI web UI."""

    non_interactive = True

    def __init__(
        self,
        max_log_lines: int = 250,
        port: int = 8765,
        enable_terminal: bool = False,
    ):
        super().__init__(max_log_lines=max_log_lines)
        if not enable_terminal:
            self.disable()
        self._terminal_enabled = bool(enable_terminal)
        self._lock = threading.RLock()
        self._requested_port = int(port)
        self.web_port: Optional[int] = None
        self.web_url: Optional[str] = None
        self.tunnel_url: Optional[str] = None
        self._access_token: str = get_configured_access_token() or secrets.token_urlsafe(16)
        self._server_handle = None
        self._tunnel_proc = None
        self._tunnel_thread: Optional[threading.Thread] = None
        self._tg_watch_stop = threading.Event()
        self._tg_watch_thread: Optional[threading.Thread] = None

        self._started_ts = time.time()
        self._run_started_at: Optional[float] = None
        self._run_finished_at: Optional[float] = None
        self._run_state = "idle"  # idle | starting | running | paused | completed | failed | stopped
        self._run_error = ""

        self.course_code: str = ""
        self.mode_name: str = ""
        self.context_chars: int = 0
        self.last_gemini_reply: str = ""
        self.queue_items: List[Dict[str, Any]] = []
        self._web_log: deque = deque(maxlen=max(250, int(max_log_lines)))
        self._memory_ref = None
        self._total_modules_planned: int = 0
        self._completed_modules_count: int = 0
        self._last_task_done_ts: float = self._started_ts
        self._item_start_ts: Dict[int, float] = {}
        self._recorded_queue_ids: set = set()
        self._task_timeline: List[Dict[str, Any]] = []
        self._session_lock_hits: int = 0
        self._captcha_hits: int = 0
        self._retry_hits: int = 0
        self._live_frame_bytes: Optional[bytes] = None
        self._live_frame_mime: str = "image/jpeg"
        self._live_frame_name: str = ""
        self._live_frame_seq: int = 0
        self._live_frame_ts: float = 0.0
        self._paused: bool = False
        self._pre_pause_status: Optional[Tuple[str, str]] = None

    # ── Lifecycle (no Rich Live unless terminal enabled) ──

    async def start(self):
        if self._terminal_enabled:
            return await super().start()
        return None

    async def stop(self):
        if self._terminal_enabled:
            return await super().stop()
        return None

    async def update(self):
        if self._terminal_enabled:
            return await super().update()
        return None

    # ── Non-interactive & Pause controls ──────────────────

    async def request_assessment_permission(self) -> str:
        """Web dashboard has no terminal prompt; honour the run checkbox/flags."""
        self.log_info("Assessment permission auto-granted (dashboard run)")
        return "proceed"

    def set_status(self, status: str, emoji: str = "▶"):
        with self._lock:
            if self._paused and status != "PAUSED":
                self._pre_pause_status = (status, emoji)
                return
            super().set_status(status, emoji)

    def is_paused(self) -> bool:
        with self._lock:
            return bool(self._paused)

    def set_paused(self, paused: bool) -> bool:
        """Pause or resume automation safely while preserving prior dashboard status."""
        want = bool(paused)
        with self._lock:
            if want == self._paused:
                return self._paused
            self._paused = want
            if want:
                if self.status != "PAUSED":
                    self._pre_pause_status = (self.status, getattr(self, "status_emoji", "▶"))
                super().set_status("PAUSED", "⏸")
                self.log("Automation paused from Web Dashboard", "⏸")
            else:
                prev = self._pre_pause_status
                self._pre_pause_status = None
                if prev and prev[0] != "PAUSED":
                    super().set_status(prev[0], prev[1])
                elif self.status == "PAUSED":
                    super().set_status("RUNNING", "▶")
                self.log("Automation resumed from Web Dashboard", "▶")
            return self._paused

    async def wait_if_paused(self, check_interval: float = 0.25):
        """Suspend coroutine while Web Dashboard pause is active."""
        while self.is_paused():
            await asyncio.sleep(check_interval)

    # ── Run bookkeeping ───────────────────────────────────

    def begin_run(self, course_code: str, mode_name: str):
        with self._lock:
            self._started_ts = time.time()
            self._run_started_at = self._started_ts
            self._run_finished_at = None
            self._last_task_done_ts = self._started_ts
            self._run_state = "running"
            self._run_error = ""
            self.course_code = course_code
            self.mode_name = mode_name
            self._web_log.clear()
            self.activity_log.clear()
            self._task_timeline.clear()
            self.queue_items.clear()
            self._recorded_queue_ids.clear()
            self._item_start_ts.clear()
            self._session_lock_hits = 0
            self._captcha_hits = 0
            self._retry_hits = 0
            self.error_count = 0
            self.quizzes_passed = 0
            self.quizzes_failed = 0
            self.total_questions_answered = 0
            self.status = "STARTING"
            self.status_emoji = "⏳"
            self.module_name = ""
            self.current_quiz = ""
            self.quiz_progress = "0/0"
            self.current_question = ""
            self.question_progress = "0/0"
            self.current_answer = ""
            self.confidence = 0.0
            self.captcha_status = "✅ Clear"
            self.last_gemini_reply = ""
            self._paused = False
            self._pre_pause_status = None

    def finish_run(self, state: str, error: str = ""):
        with self._lock:
            self._run_state = state
            self._run_error = error or ""
            self._run_finished_at = time.time()
            self._paused = False

    @property
    def run_state(self) -> str:
        with self._lock:
            return self._run_state

    # ── Extended Telemetry Setters ────────────────────────

    def set_job_plan(self, total_modules: int, completed_modules: int = 0):
        with self._lock:
            self._total_modules_planned = max(0, int(total_modules))
            done = max(0, int(completed_modules))
            if self._total_modules_planned > 0:
                done = min(done, self._total_modules_planned)
            self._completed_modules_count = done

    def set_course(self, course_code: str):
        with self._lock:
            self.course_code = course_code

    def set_mode(self, mode_name: str):
        with self._lock:
            self.mode_name = mode_name

    def set_memory(self, memory_manager):
        with self._lock:
            self._memory_ref = memory_manager

    def set_context_chars(self, count: int):
        with self._lock:
            self.context_chars = int(count)

    def set_gemini_reply(self, reply: str):
        with self._lock:
            self.last_gemini_reply = (reply or "").strip()

    def set_queue(self, items: List[dict], current_index: int = -1):
        with self._lock:
            self._item_start_ts = {}
            self._recorded_queue_ids = set()
            out: List[Dict[str, Any]] = []
            for idx, it in enumerate(items):
                if idx == current_index:
                    state = "current"
                    self._item_start_ts[idx] = time.time()
                elif it.get("is_completed"):
                    state = "done"
                    self._recorded_queue_ids.add(idx)
                else:
                    state = "pending"
                out.append(
                    {
                        "index": idx + 1,
                        "item_type": it.get("item_type", "?"),
                        "quiz_number": it.get("quiz_number") or "-",
                        "text": it.get("text", "Unknown"),
                        "state": state,
                    }
                )
            self.queue_items = out

    def mark_queue_item(self, index: int, state: str):
        with self._lock:
            if 0 <= index < len(self.queue_items):
                self.queue_items[index]["state"] = state
                if state == "current":
                    self._item_start_ts[index] = time.time()
                elif state in ("done", "failed") and index not in self._recorded_queue_ids:
                    self._recorded_queue_ids.add(index)
                    now_ts = time.time()
                    duration_s = round(max(0.1, now_ts - self._last_task_done_ts), 1)
                    self._last_task_done_ts = now_ts
                    elapsed_s = round(max(0.0, now_ts - self._started_ts), 1)
                    item = self.queue_items[index]
                    self._task_timeline.append(
                        {
                            "seq": len(self._task_timeline) + 1,
                            "item_type": item.get("item_type", "?"),
                            "quiz_number": item.get("quiz_number") or "-",
                            "label": (item.get("text") or "Unknown")[:48],
                            "state": state,
                            "duration_s": duration_s,
                            "elapsed_s": elapsed_s,
                            "module": self.module_name,
                        }
                    )

    def log(self, message: str, icon: str = "→"):
        with self._lock:
            timestamp = datetime.now().strftime("%H:%M:%S")
            entry = f"{timestamp}  {icon} {message}"
            self.activity_log.append(entry)
            self._web_log.append(entry)
            low = message.lower()
            if "session lock" in low or "session_lock" in low:
                self._session_lock_hits += 1
            if "captcha detected" in low or "captcha still" in low:
                self._captcha_hits += 1
            if "retrying" in low or "retry" in low:
                self._retry_hits += 1
        logger.info(message)

    # ── Live Frame & Disk Helpers ─────────────────────────

    def set_live_frame(
        self,
        image: Any,
        label: str = "live",
        force: bool = False,
        min_interval: float = 0.8,
    ) -> bool:
        """Store compressed in-memory live viewport frame for low-latency Web View streaming."""
        if image is None:
            return False
        now = time.time()
        with self._lock:
            if (
                not force
                and self._live_frame_bytes is not None
                and (now - self._live_frame_ts) < max(0.1, float(min_interval))
            ):
                return False

        mime = "image/jpeg"
        buf = io.BytesIO()
        try:
            frame = image
            if isinstance(frame, (bytes, bytearray)):
                data = bytes(frame)
            else:
                w, h = getattr(frame, "size", (0, 0))
                if w > 1280 and h > 0:
                    new_h = max(1, int(round(h * 1280.0 / w)))
                    frame = frame.resize((1280, new_h))
                if getattr(frame, "mode", "RGB") != "RGB":
                    frame = frame.convert("RGB")
                frame.save(buf, format="JPEG", quality=72, optimize=True)
                data = buf.getvalue()
        except Exception:
            buf = io.BytesIO()
            try:
                image.save(buf, format="PNG")
                mime = "image/png"
                data = buf.getvalue()
            except Exception:
                return False

        if not data:
            return False

        clean_lbl = "".join(c if c.isalnum() or c in "-_." else "_" for c in (label or "live")).strip("_") or "live"
        frame_name = f"{datetime.now().strftime('%H:%M:%S')} · {clean_lbl}"
        with self._lock:
            self._live_frame_seq += 1
            self._live_frame_bytes = data
            self._live_frame_mime = mime
            self._live_frame_name = frame_name
            self._live_frame_ts = time.time()
        return True

    def get_live_frame(self) -> Optional[Tuple[bytes, str, str, float, int]]:
        with self._lock:
            if self._live_frame_bytes is None:
                return None
            return (
                self._live_frame_bytes,
                self._live_frame_mime,
                self._live_frame_name,
                self._live_frame_ts,
                self._live_frame_seq,
            )

    def get_latest_screenshot(self, include_bytes: bool = False) -> Optional[Dict[str, Any]]:
        """Return metadata (and optionally bytes) for freshest screenshot source (live memory vs disk)."""
        live = self.get_live_frame()
        latest_path = self.latest_screenshot_path()
        disk_mtime = 0.0
        if latest_path is not None:
            try:
                disk_mtime = float(latest_path.stat().st_mtime)
            except Exception:
                latest_path = None

        if live is not None:
            data, mime, fname, fts, fseq = live
            if latest_path is None or disk_mtime <= fts + 1.0:
                res: Dict[str, Any] = {
                    "name": fname,
                    "mtime": round(fts, 3),
                    "seq": fseq,
                    "mime": mime,
                }
                if include_bytes:
                    res["bytes"] = data
                return res

        if latest_path is not None and latest_path.is_file():
            res = {
                "name": latest_path.name,
                "mtime": round(disk_mtime, 3),
                "seq": 0,
                "mime": "image/png",
            }
            if include_bytes:
                try:
                    res["bytes"] = latest_path.read_bytes()
                except Exception:
                    return None
            return res
        return None

    @staticmethod
    def latest_screenshot_path() -> Optional[Path]:
        if not SCREENSHOTS_DIR.exists():
            return None
        try:
            shots = [p for p in SCREENSHOTS_DIR.glob("*.png") if p.is_file()]
            if not shots:
                return None
            return max(shots, key=lambda p: p.stat().st_mtime)
        except Exception:
            return None

    def screenshot_list(self, limit: int = 40) -> List[Dict[str, Any]]:
        if not SCREENSHOTS_DIR.exists():
            return []
        try:
            files = [p for p in SCREENSHOTS_DIR.glob("*.png") if p.is_file()]
            files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            return [
                {
                    "name": p.name,
                    "size": p.stat().st_size,
                    "mtime": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
                }
                for p in files[:limit]
            ]
        except Exception:
            return []

    def history(self) -> List[Dict[str, Any]]:
        try:
            path = MEMORY_DIR / "quiz_results.json"
            if not path.exists():
                return []
            data = json.loads(path.read_text(encoding="utf-8"))
            rows = []
            for key, value in data.items():
                rows.append(
                    {
                        "quiz": key,
                        "grade": value.get("latest_grade"),
                        "passed": value.get("passed"),
                        "attempts": value.get("total_attempts", len(value.get("attempts", []))),
                        "last": (value.get("attempts") or [{}])[-1].get("timestamp", ""),
                    }
                )
            rows.sort(key=lambda r: r.get("last") or "", reverse=True)
            return rows
        except Exception:
            return []

    @staticmethod
    def _latest_log_tail(max_lines: int = 80) -> tuple[str, List[str]]:
        if not LOGS_DIR.exists():
            return "—", []
        try:
            logs = [p for p in LOGS_DIR.glob("run_*.log") if p.is_file()]
            if not logs:
                return "—", []
            latest = max(logs, key=lambda p: p.stat().st_mtime)
            lines = latest.read_text(encoding="utf-8", errors="replace").splitlines()
            return latest.name, lines[-max_lines:]
        except Exception:
            return "—", []

    def _compute_analytics(self, elapsed_raw: float, quiz_results: dict) -> Dict[str, Any]:
        done_events = [pt for pt in self._task_timeline if pt["state"] == "done"]
        topic_durs = [pt["duration_s"] for pt in done_events if pt["item_type"] == "topic"]
        quiz_durs = [pt["duration_s"] for pt in done_events if pt["item_type"] in ("quiz", "assessment")]
        all_durs = [pt["duration_s"] for pt in done_events]

        tasks_done = len(done_events)
        topics_done = len(topic_durs)
        quizzes_done = len(quiz_durs)
        avg_topic_sec = round(sum(topic_durs) / topics_done, 1) if topics_done else 0.0
        avg_quiz_sec = round(sum(quiz_durs) / quizzes_done, 1) if quizzes_done else 0.0
        avg_task_sec = round(sum(all_durs) / tasks_done, 1) if tasks_done else 0.0

        mod_total = len(self.queue_items)
        mod_done = sum(1 for it in self.queue_items if it.get("state") == "done")
        mod_pending = max(0, mod_total - mod_done)
        mod_frac = (mod_done / mod_total) if mod_total > 0 else 0.0

        rem_topics = sum(
            1 for it in self.queue_items if it.get("state") != "done" and it.get("item_type") == "topic"
        )
        rem_other = max(0, mod_pending - rem_topics)
        t_est = avg_topic_sec if avg_topic_sec > 0 else avg_task_sec
        q_est = avg_quiz_sec if avg_quiz_sec > 0 else avg_task_sec
        module_eta_sec = round(rem_topics * t_est + rem_other * q_est, 1) if mod_pending > 0 else 0.0

        if self._total_modules_planned > 0:
            effective_units = min(float(self._total_modules_planned), self._completed_modules_count + mod_frac)
            job_frac = min(1.0, max(0.0, effective_units / self._total_modules_planned))
        else:
            job_frac = mod_frac

        job_progress_pct = round(job_frac * 100.0, 1)
        if job_frac > 0 and elapsed_raw > 0 and (tasks_done > 0 or self._completed_modules_count > 0):
            est_total_job_sec = round(elapsed_raw / job_frac, 1)
            job_eta_sec = round(max(0.0, est_total_job_sec - elapsed_raw), 1)
        else:
            est_total_job_sec = 0.0
            job_eta_sec = 0.0

        total_quizzes_judged = self.quizzes_passed + self.quizzes_failed
        pass_rate_pct = (
            round((self.quizzes_passed / total_quizzes_judged) * 100.0, 1) if total_quizzes_judged else 0.0
        )

        grades = []
        for v in (quiz_results or {}).values():
            try:
                g = v.get("latest_grade")
                if g is not None:
                    grades.append(float(g))
            except Exception:
                pass
        avg_grade_pct = round(sum(grades) / len(grades), 1) if grades else None

        tasks_per_hour = round(tasks_done / (elapsed_raw / 3600.0), 1) if elapsed_raw > 0 and tasks_done else 0.0
        questions_per_min = (
            round(self.total_questions_answered / (elapsed_raw / 60.0), 1)
            if elapsed_raw > 0 and self.total_questions_answered
            else 0.0
        )

        return {
            "tasks_done": tasks_done,
            "topics_done": topics_done,
            "quizzes_done": quizzes_done,
            "avg_topic_sec": avg_topic_sec,
            "avg_quiz_sec": avg_quiz_sec,
            "avg_task_sec": avg_task_sec,
            "pending_in_module": mod_pending,
            "module_progress_pct": round(mod_frac * 100.0, 1),
            "module_eta_sec": module_eta_sec,
            "planned_modules": self._total_modules_planned,
            "completed_modules": self._completed_modules_count,
            "job_progress_pct": job_progress_pct,
            "est_total_job_sec": est_total_job_sec,
            "job_eta_sec": job_eta_sec,
            "pass_rate_pct": pass_rate_pct,
            "avg_grade_pct": avg_grade_pct,
            "tasks_per_hour": tasks_per_hour,
            "questions_per_min": questions_per_min,
            "session_locks": self._session_lock_hits,
            "captchas": self._captcha_hits,
            "retries": self._retry_hits,
            "elapsed_sec": round(elapsed_raw, 1),
            "timeline": list(self._task_timeline[-300:]),
        }

    def to_state_dict(self) -> Dict[str, Any]:
        shot_meta = self.get_latest_screenshot(include_bytes=False)
        file_log_name, file_log_tail = self._latest_log_tail()

        with self._lock:
            now = time.time()
            elapsed_raw = max(0.0, (self._run_finished_at or now) - (self._run_started_at or self._started_ts))
            elapsed = int(elapsed_raw)
            h, rem = divmod(elapsed, 3600)
            m, s = divmod(rem, 60)
            uptime = f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

            mem_stats = {}
            quiz_results = {}
            if self._memory_ref is not None:
                try:
                    mem_stats = self._memory_ref.get_stats()
                    quiz_results = dict(self._memory_ref.quiz_results)
                except Exception:
                    pass

            analytics = self._compute_analytics(elapsed_raw, quiz_results)
            logs_list = list(self._web_log)
            queue_list = list(self.queue_items)

            return {
                "run_state": self._run_state,
                "run_error": self._run_error,
                "started_at": self._run_started_at,
                "finished_at": self._run_finished_at,
                "elapsed_seconds": round(elapsed_raw, 1),
                "status": self.status,
                "status_emoji": self.status_emoji,
                "paused": self._paused,
                "course_code": self.course_code,
                "mode_name": self.mode_name,
                "module_name": self.module_name,
                "current_quiz": self.current_quiz,
                "quiz_progress": self.quiz_progress,
                "current_question": self.current_question,
                "question_progress": self.question_progress,
                "current_answer": self.current_answer,
                "confidence": self.confidence,
                "captcha_status": self.captcha_status,
                "quizzes_passed": self.quizzes_passed,
                "quizzes_failed": self.quizzes_failed,
                "questions_answered": self.total_questions_answered,
                "total_questions_answered": self.total_questions_answered,
                "errors": self.error_count,
                "error_count": self.error_count,
                "uptime": uptime,
                "context_chars": self.context_chars,
                "last_gemini_reply": self.last_gemini_reply,
                "queue": queue_list,
                "queue_items": queue_list,
                "logs": logs_list,
                "activity_log": logs_list,
                "timeline": list(self._task_timeline[-50:]),
                "session_locks": self._session_lock_hits,
                "captcha_events": self._captcha_hits,
                "retries": self._retry_hits,
                "live_frame_seq": self._live_frame_seq,
                "latest_screenshot": shot_meta,
                "memory_stats": mem_stats,
                "quiz_results": quiz_results,
                "file_log_name": file_log_name,
                "file_log_tail": file_log_tail,
                "analytics": analytics,
                "web_url": self.web_url,
                "tunnel_url": self.tunnel_url,
            }

    # ── Web Server, Tunnel & Telegram Lifecycle ───────────

    def start_web(self) -> str:
        """Start embedded FastAPI dashboard on 127.0.0.1 and return its base URL."""
        if self._server_handle is not None and self.web_url:
            return self.web_url
        from web.server import start_embedded_server

        handle, url, port = start_embedded_server(self, port=self._requested_port)
        self._server_handle = handle
        self.web_port = port
        self.web_url = url
        return url

    def stop_web(self):
        """Shut down Cloudflare tunnel, Telegram watcher, and embedded web server."""
        self.stop_tunnel()
        if self._server_handle is not None:
            from web.server import stop_embedded_server

            stop_embedded_server(self._server_handle)
            self._server_handle = None

    def start_tunnel(self, timeout: float = 20.0) -> Optional[str]:
        """Expose local dashboard over a temporary *.trycloudflare.com HTTPS URL."""
        if self.tunnel_url and self._tunnel_proc is not None and self._tunnel_proc.poll() is None:
            return self.tunnel_url
        if not self.web_port:
            self.start_web()
        self._tg_watch_stop = threading.Event()
        proc, reader_thread, url = launch_quick_tunnel(
            self.web_port, self._access_token, timeout=timeout
        )
        self._tunnel_proc = proc
        self._tunnel_thread = reader_thread
        if not url:
            self.tunnel_url = None
            return None
        self.tunnel_url = url
        self.log_info(f"🌍 Cloudflare remote dashboard: {self.tunnel_url}")
        return self.tunnel_url

    def stop_tunnel(self):
        self._tg_watch_stop.set()
        terminate_tunnel(self._tunnel_proc)
        self._tunnel_proc = None
        self._tunnel_thread = None
        self.tunnel_url = None

    def notify_telegram_start(
        self,
        tunnel_url: Optional[str] = None,
        courses: Optional[List[str]] = None,
        mode_label: str = "",
    ) -> bool:
        """Ping the user on Telegram with the temporary Cloudflare link when run starts."""
        link = tunnel_url or self.tunnel_url or self.web_url or ""
        course_str = ", ".join(courses) if courses else (self.course_code or "—")
        lines = ["🎓 Quiz Solver Started", f"📚 Courses: {course_str}"]
        if mode_label:
            lines.append(f"⚙️ Mode: {mode_label}")
        if link:
            lines.append(f"🌍 Remote Dashboard:\n{link}")
        if self.web_url:
            lines.append(f"🖥️ Local: {self.web_url}")
        ok, watch_thread = send_telegram_start_alert(
            "\n".join(lines),
            self._tg_watch_stop,
            on_success=self.log_success,
            on_missing_chat=self.log_warning,
        )
        self._tg_watch_thread = watch_thread
        return ok
