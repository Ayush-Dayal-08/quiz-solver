"""
web/server.py — Unified FastAPI Command Center for Quiz Solver v3.

Binds strictly to 127.0.0.1. Direct localhost requests require no token;
optional Cloudflare Quick Tunnel requests (proxied with CF/X-Forwarded headers)
require the per-session token delivered via Telegram (?token=..., cookie, or
X-Dash-Token header). Starts/stops engines in a background thread and streams
telemetry over WebSocket and HTTP.
"""

import asyncio
import hmac
import json
import logging
import os
import re
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import uvicorn
import yaml
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.utils import Config, SCREENSHOTS_DIR, apply_night_config_overrides  # noqa: E402
from web.bridge import DashboardBridge  # noqa: E402

logger = logging.getLogger("dashboard")
if not logger.handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%H:%M:%S",
    )

STATIC_DIR = Path(__file__).resolve().parent / "static"
SETTINGS_PATH = PROJECT_ROOT / "config" / "settings.yaml"

bridge = DashboardBridge()


# ─────────────────────────────────────────────────────────────
#  Multi-subject & YAML helpers
# ─────────────────────────────────────────────────────────────


def _coerce_module_list(raw) -> List[int]:
    """Accept [4, 5], '4,5', '4 5', or '4;5' and return a clean int list."""
    if raw is None:
        return []
    if isinstance(raw, str):
        return [int(m) for m in re.split(r"[\s,;]+", raw.strip()) if m.strip().isdigit()]
    if isinstance(raw, (list, tuple)):
        out: List[int] = []
        for m in raw:
            try:
                out.append(int(m))
            except (TypeError, ValueError):
                pass
        return out
    return []


def _parse_subject_spec(payload: Dict[str, Any]) -> Tuple[List[str], Dict[str, List[int]]]:
    """
    Build (courses, per-course module map) from a run payload.

    Precedence:
      1. course_modules dict — {'CSIT120': [4, 5], 'CSE433': '1,2,3,4,5'}
      2. courses / inline course_code specs — 'CSIT120:4,5;CSE433:1,2,3,4,5'
      3. single/comma course_code + uniform modules fallback
    """
    courses: List[str] = []
    module_map: Dict[str, List[int]] = {}

    def _add(code: str, mods: List[int]) -> None:
        code = str(code).strip().upper()
        if not code:
            return
        if code not in courses:
            courses.append(code)
        if mods:
            module_map[code] = mods

    raw_map = payload.get("course_modules") or {}
    has_explicit_map = bool(raw_map) if isinstance(raw_map, dict) else False
    if isinstance(raw_map, dict):
        for code, mods in raw_map.items():
            _add(code, _coerce_module_list(mods))

    raw_courses = payload.get("courses")
    if not raw_courses:
        legacy_course = str(payload.get("course_code", "")).strip()
        if legacy_course:
            raw_courses = legacy_course
    if raw_courses:
        joined = (
            " ".join(str(c) for c in raw_courses if c)
            if isinstance(raw_courses, (list, tuple))
            else str(raw_courses)
        )
        normalized = re.sub(r"\s*,\s*", ",", re.sub(r"\s*:\s*", ":", joined.strip()))
        tokens = [
            t.strip(",; ")
            for t in re.split(r"[;\s]+|,(?=[A-Za-z])", normalized)
            if t.strip(",; ")
        ]
        for tok in tokens:
            if ":" in tok:
                code_part, mod_part = tok.split(":", 1)
                _add(code_part, _coerce_module_list(mod_part))
            else:
                _add(tok, [])

    uniform = _coerce_module_list(payload.get("modules"))
    if uniform and not has_explicit_map:
        for code in courses:
            module_map.setdefault(code, list(uniform))

    return courses, module_map


# ─────────────────────────────────────────────────────────────
#  Run manager
# ─────────────────────────────────────────────────────────────


class RunManager:
    def __init__(self, dashboard: DashboardBridge):
        self.dashboard = dashboard
        self._thread: Optional[threading.Thread] = None
        self._orchestrator = None
        self._os_orchestrator = None
        self._stop_event = threading.Event()

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self.is_running:
            raise HTTPException(status_code=409, detail="A run is already active")
        engine = str(payload.get("engine", "dom")).lower()
        if engine not in ("dom", "os", "demo"):
            raise HTTPException(status_code=400, detail="engine must be dom, os, or demo")
        if engine == "os" and sys.platform != "win32":
            raise HTTPException(
                status_code=400,
                detail="OS mode is Windows-only (Win32 SendInput + Windows OCR). Use DOM mode on this machine.",
            )

        mode = int(payload.get("mode", 1))
        if mode not in (1, 2, 3):
            raise HTTPException(status_code=400, detail="mode must be 1, 2, or 3")

        courses, module_map = _parse_subject_spec(payload)

        if engine != "demo" and mode != 3 and not courses:
            raise HTTPException(status_code=400, detail="course_code is required")
        missing = [c for c in courses if not module_map.get(c)]
        if mode != 3 and missing:
            raise HTTPException(
                status_code=400,
                detail=f"No modules given for: {', '.join(missing)}. Each subject needs at least one module number.",
            )
        if mode == 3 and engine == "dom":
            raise HTTPException(status_code=400, detail="Mode 3 (Undone Catch-Up) is supported in OS engine")

        if not courses:
            courses = ["ALL UNDONE" if mode == 3 else "DEMO"]
            if mode != 3:
                module_map[courses[0]] = _coerce_module_list(payload.get("modules")) or [1]

        display = "+".join(courses) if courses else ("ALL UNDONE" if mode == 3 else "DEMO")
        mode_label = {1: "Sequential", 2: "Selective", 3: "Undone 1-by-1"}[mode]
        self._stop_event.clear()
        self.dashboard.begin_run(display, mode_label)
        self.dashboard.set_mode(mode_label)
        if len(courses) > 1 and module_map:
            subjects = ", ".join(
                f"{c} → modules {','.join(str(m) for m in module_map.get(c, []))}"
                for c in courses
            )
            self.dashboard.log_info(f"Batch plan ({len(courses)} subjects): {subjects}")
        self._thread = threading.Thread(
            target=self._thread_main,
            args=(engine, courses, module_map, mode, payload),
            name="quiz-solver-run",
            daemon=True,
        )
        self._thread.start()
        return {
            "status": "started",
            "engine": engine,
            "course": display,
            "courses": courses,
            "course_modules": module_map,
            "modules": module_map.get(courses[0], []) if courses else [],
            "mode": mode,
        }

    def _thread_main(self, engine: str, courses: List[str], module_map: Dict[str, List[int]], mode: int, payload: Dict[str, Any]):
        try:
            asyncio.run(self._run_async(engine, courses, module_map, mode, payload))
            if not self._stop_event.is_set():
                if self.dashboard.status == "ERROR" or self.dashboard.error_count > 0:
                    self.dashboard.finish_run("failed", "Engine reported an error")
                    self.dashboard.log_error("Run finished with errors")
                else:
                    self.dashboard.finish_run("completed")
                    self.dashboard.log_success("Run completed")
            else:
                self.dashboard.finish_run("stopped")
                self.dashboard.log_warning("Run stopped by user")
        except Exception as exc:
            logger.exception("Run failed")
            self.dashboard.log_error(f"Run failed: {exc}")
            self.dashboard.finish_run("failed", str(exc))

    async def _run_async(self, engine: str, courses: List[str], module_map: Dict[str, List[int]], mode: int, payload: Dict[str, Any]):
        if engine == "demo":
            first = courses[0] if courses else "TEST"
            await self._run_demo(first, module_map.get(first, [1]), mode)
            return

        config = Config()
        night_mode = bool(payload.get("night_mode", False) or mode == 3)
        if night_mode:
            apply_night_config_overrides(config)
        include_assessment = bool(payload.get("include_assessment", False))
        include_feedback = bool(payload.get("include_feedback", True)) and not night_mode

        if engine == "os":
            from src_os.os_orchestrator import OSOrchestrator

            self.dashboard.set_status("LAUNCHING OS MODE", "🚀")
            await self.dashboard.update()
            orch = OSOrchestrator(config, self.dashboard)
            self._os_orchestrator = orch
            try:
                if mode == 3:
                    await orch.run_undone(
                        course_codes=courses or None,
                        target_modules=module_map or None,
                        night_mode=True,
                    )
                elif mode == 1:
                    await orch.run_sequential(
                        courses, module_map, include_assessment,
                        include_feedback=include_feedback, night_mode=night_mode,
                    )
                else:
                    await orch.run_selective(courses, module_map, include_assessment=include_assessment)
            finally:
                self._os_orchestrator = None
            return

        from src.browser_manager import BrowserManager
        from src.memory_manager import MemoryManager
        from src.orchestrator import Orchestrator

        self.dashboard.set_status("LAUNCHING BROWSERS", "🚀")
        await self.dashboard.update()

        for idx, course in enumerate(courses):
            if self._stop_event.is_set():
                break
            modules = module_map.get(course, [])
            if not modules:
                continue
            if idx > 0:
                self.dashboard.set_course(course)
                self.dashboard.log_info(
                    f"Subject {idx + 1}/{len(courses)}: {course} → modules {','.join(str(m) for m in modules)}"
                )
            browser = BrowserManager(config)
            memory = MemoryManager()
            self.dashboard.set_memory(memory)
            orch = Orchestrator(config, browser, memory, self.dashboard)
            self._orchestrator = orch
            try:
                if mode == 1:
                    await orch.run_sequential(
                        course_code=course,
                        target_modules=modules,
                        include_assessment=include_assessment,
                    )
                else:
                    await orch.run_selective(
                        course_code=course,
                        target_modules=modules,
                        include_assessment=include_assessment,
                    )
            finally:
                self._orchestrator = None
                try:
                    await browser.close()
                except Exception:
                    pass

    async def _run_demo(self, course: str, modules: list, mode: int):
        self.dashboard.set_status("DEMO", "🧪")
        self.dashboard.set_course(course or "TEST")
        self.dashboard.set_mode("Sequential" if mode == 1 else "Selective")
        self.dashboard.set_queue(
            [
                {"item_type": "topic", "quiz_number": "1.1.1", "text": "Introduction"},
                {"item_type": "quiz", "quiz_number": "1.1.1", "text": "Quiz 1.1.1"},
                {"item_type": "topic", "quiz_number": "1.1.2", "text": "Core Concepts"},
                {"item_type": "quiz", "quiz_number": "1.1.2", "text": "Quiz 1.1.2"},
            ],
            current_index=0,
        )
        steps = [
            ("BROWSER", "Launching dual browser contexts...", "info", -1),
            ("LOGIN", "Quiz account: logged in ✓", "success", -1),
            ("COURSE", f"Course found: {course or 'TEST'} ✓", "success", -1),
            ("EXPLORE", "Exploration phase started", "info", -1),
            ("QUEUE", f"Module {modules[0] if modules else 1}: 4 items queued", "info", 0),
            ("CONTENT", "Topic 1.1.1 scraped (2,340 chars)", "success", 0),
            ("QUIZ", "Quiz 1.1.1 — attempt 1", "info", 1),
            ("GEMINI", "Gemini response received (84 chars)", "info", 1),
            ("MATCH", "Matched option B (96%, letter)", "success", 1),
            ("ANSWER", "Q1: B) Object class", "success", 1),
            ("SUBMIT", "Quiz submitted successfully", "success", 1),
            ("GRADE", "Quiz 1.1.1 passed with 100%", "success", 1),
            ("CONTENT", "Topic 1.1.2 scraped (1,980 chars)", "success", 2),
            ("QUIZ", "Quiz 1.1.2 — attempt 1", "info", 3),
            ("GRADE", "Quiz 1.1.2 passed with 100%", "success", 3),
            ("DONE", "All done! 2 quizzes, 2 topics, 8 questions", "success", -1),
        ]
        for i, (tag, message, level, qidx) in enumerate(steps):
            if self._stop_event.is_set():
                return
            await self.dashboard.wait_if_paused()
            self.dashboard.set_module(f"Module {modules[0] if modules else 1}")
            self.dashboard.set_quiz(f"📝 1.1.{i % 3 + 1}", i + 1, len(steps))
            self.dashboard.set_question("Which of these is the superclass of every class in Java?", 1, 2)
            self.dashboard.set_answer("B) Object class", 0.96)
            self.dashboard.set_context_chars(2400 + i * 180)
            self.dashboard.set_gemini_reply("B) Object class")
            getattr(self.dashboard, f"log_{level}" if level != "info" else "log_info")(message)
            if tag in ("CONTENT", "GRADE") and qidx >= 0:
                self.dashboard.mark_queue_item(qidx, "done")
            elif qidx >= 0:
                self.dashboard.mark_queue_item(qidx, "current")
            if tag == "GRADE":
                self.dashboard.quiz_completed(True)
            if tag == "ANSWER":
                self.dashboard.question_answered()
            await asyncio.sleep(0.25)
        self.dashboard.set_status("COMPLETED", "✅")

    def stop(self) -> Dict[str, Any]:
        if not self.is_running:
            return {"status": "not_running"}
        self._stop_event.set()
        self.dashboard.set_paused(False)
        self.dashboard.log_warning("Stop requested — finishing current action...")
        if self._orchestrator is not None:
            try:
                self._orchestrator.stop()
            except Exception:
                pass
        if self._os_orchestrator is not None:
            try:
                self._os_orchestrator._running = False
            except Exception:
                pass
        return {"status": "stopping"}


# ─────────────────────────────────────────────────────────────
#  Settings helpers
# ─────────────────────────────────────────────────────────────

ALLOWED_SETTINGS = {
    "quiz.dashboard_url": str,
    "quiz.delay_before_answer": float,
    "quiz.delay_after_answer": float,
    "quiz.delay_before_finish": float,
    "quiz.min_pass_grade": float,
    "quiz.max_reattempts": int,
    "browser.headless": bool,
    "browser.executable_path": str,
    "browser.viewport_width": int,
    "browser.viewport_height": int,
    "gemini.max_wait_seconds": int,
    "gemini.new_chat_every": int,
    "matching.min_confidence": float,
    "matching.fuzzy_threshold": float,
    "captcha.sound_alert": bool,
    "logging.level": str,
    "dashboard.max_log_lines": int,
    "os.chrome_window_wait_seconds": float,
    "os.ocr_read_timeout_seconds": float,
}


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _yaml_scalar(value) -> str:
    """Render a scalar cleanly when updating settings.yaml in-place."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if text == "" or text != text.strip() or any(c in text for c in ":#\"'"):
        return "\"" + text.replace("\\", "\\\\").replace('"', '\\"') + "\""
    return text


def _edit_yaml_lines(path: Path, updates: dict):
    """Rewrite only changed section.key lines so comments in settings.yaml survive edits."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    by_section: dict = {}
    for idx, line in enumerate(lines):
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(?:#.*)?$", line)
        if m:
            by_section.setdefault(m.group(1), idx)

    for dotkey, value in updates.items():
        section, _, key = dotkey.partition(".")
        if not section or not key:
            continue
        rendered = f"  {key}: {_yaml_scalar(value)}"
        if section in by_section:
            start = by_section[section]
            end = len(lines)
            for j in range(start + 1, len(lines)):
                if re.match(r"^[A-Za-z_][\w-]*:", lines[j]):
                    end = j
                    break
            for j in range(start + 1, end):
                if re.match(rf"^\s*{re.escape(key)}\s*:", lines[j]):
                    lines[j] = rendered
                    break
            else:
                lines.insert(end, rendered)
        else:
            lines.append("")
            lines.append(f"{section}:")
            lines.append(rendered)

    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(path)


def _get_dot(data: dict, path: str, default=None):
    cur = data
    for key in path.split("."):
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


def _set_dot(data: dict, path: str, value):
    cur = data
    keys = path.split(".")
    for key in keys[:-1]:
        cur = cur.setdefault(key, {})
    cur[keys[-1]] = value


def _settings_payload() -> dict:
    data = _read_yaml(SETTINGS_PATH)
    return {key: _get_dot(data, key) for key in ALLOWED_SETTINGS}


# ─────────────────────────────────────────────────────────────
#  Auth helper for Cloudflare Tunnel requests
# ─────────────────────────────────────────────────────────────


def _is_local_direct_headers(headers) -> bool:
    host = (headers.get("host") or "").split(":")[0].lower()
    has_proxy = any(
        headers.get(h)
        for h in ("cf-connecting-ip", "cf-ray", "x-forwarded-for", "x-forwarded-host")
    )
    return host in ("127.0.0.1", "localhost", "testserver", "") and not has_proxy


def _authorize_request(headers, query_params, cookies, target_bridge: DashboardBridge) -> tuple[bool, bool]:
    if _is_local_direct_headers(headers):
        return True, False
    expected = target_bridge._access_token
    q_tok = query_params.get("token", "")
    if q_tok and hmac.compare_digest(q_tok, expected):
        return True, True
    h_tok = (headers.get("x-dash-token") or "").strip()
    if h_tok and hmac.compare_digest(h_tok, expected):
        return True, False
    c_tok = cookies.get("quiz_dash_token", "")
    if c_tok and hmac.compare_digest(c_tok, expected):
        return True, False
    return False, False


# ─────────────────────────────────────────────────────────────
#  App factory & routes
# ─────────────────────────────────────────────────────────────


class SettingsUpdate(BaseModel):
    settings: Dict[str, Any]


class RunRequest(BaseModel):
    engine: str = "dom"
    course_code: str = ""
    courses: Any = []
    course_modules: Dict[str, Any] = {}
    modules: Any = "1"
    mode: int = 1
    include_assessment: bool = False
    include_feedback: bool = True
    night_mode: bool = False


class PauseRequest(BaseModel):
    paused: Optional[bool] = None


def create_app(target_bridge: DashboardBridge) -> FastAPI:
    local_app = FastAPI(title="Quiz Solver v3 — Unified Dashboard", version="3.1.0")
    local_manager = RunManager(target_bridge)
    local_app.state.bridge = target_bridge
    local_app.state.manager = local_manager

    @local_app.middleware("http")
    async def _tunnel_token_guard(request: Request, call_next):
        ok, from_query = _authorize_request(
            request.headers, request.query_params, request.cookies, target_bridge
        )
        if not ok:
            if request.method in ("POST", "PUT", "PATCH"):
                cl_raw = request.headers.get("content-length", "0")
                if cl_raw.isdigit() and int(cl_raw) <= 65536:
                    try:
                        await asyncio.wait_for(request.body(), timeout=0.5)
                    except Exception:
                        pass
            return PlainTextResponse(
                "Forbidden: open the full link containing ?token=... sent to Telegram.",
                status_code=403,
                headers={"Connection": "close"},
            )
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        if from_query and request.url.path == "/":
            response.set_cookie(
                "quiz_dash_token",
                target_bridge._access_token,
                path="/",
                httponly=True,
                samesite="lax",
            )
        return response

    if STATIC_DIR.exists():
        local_app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @local_app.get("/", response_class=HTMLResponse)
    async def index():
        index_path = STATIC_DIR / "index.html"
        if not index_path.exists():
            return HTMLResponse("<h1>Dashboard UI missing</h1>", status_code=500)
        return HTMLResponse(index_path.read_text(encoding="utf-8"))

    @local_app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        return Response(status_code=204)

    @local_app.get("/api/health")
    async def health():
        return {"ok": True, "running": local_manager.is_running, "platform": sys.platform}

    @local_app.get("/api/state")
    async def state():
        payload = target_bridge.to_state_dict()
        payload["engine_running"] = local_manager.is_running
        payload["platform"] = sys.platform
        return payload

    @local_app.get("/api/history")
    async def history():
        return {"history": target_bridge.history()}

    @local_app.get("/api/screenshots")
    async def screenshots():
        return {"screenshots": target_bridge.screenshot_list()}

    @local_app.get("/api/latest-screenshot")
    @local_app.get("/api/screenshot/latest")
    async def latest_screenshot():
        shot = target_bridge.get_latest_screenshot(include_bytes=True)
        if shot and shot.get("bytes") is not None:
            return Response(
                content=shot["bytes"],
                media_type=shot["mime"],
                headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"},
            )
        raise HTTPException(status_code=404, detail="No screenshots yet")

    @local_app.get("/api/screenshot")
    async def named_screenshot(name: str = ""):
        if not name or Path(name).name != name or not name.lower().endswith(".png"):
            raise HTTPException(status_code=404, detail="Invalid screenshot")
        shots_root = SCREENSHOTS_DIR.resolve()
        candidate = (shots_root / name).resolve()
        if candidate.parent != shots_root or not candidate.is_file():
            raise HTTPException(status_code=404, detail="Not found")
        return FileResponse(str(candidate), media_type="image/png")

    @local_app.get("/api/live-frame")
    async def live_frame():
        frame = target_bridge.get_live_frame()
        if not frame:
            raise HTTPException(status_code=404, detail="No live frame yet")
        data, mime, _, _, _ = frame
        return Response(
            content=data,
            media_type=mime,
            headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"},
        )

    @local_app.get("/api/settings")
    async def get_settings():
        return {"settings": _settings_payload()}

    @local_app.post("/api/settings")
    async def update_settings(body: SettingsUpdate):
        data = _read_yaml(SETTINGS_PATH)
        changed = {}
        for key, value in body.settings.items():
            if key not in ALLOWED_SETTINGS:
                continue
            try:
                if ALLOWED_SETTINGS[key] is bool and isinstance(value, str):
                    value = value.strip().lower() in ("1", "true", "yes", "on")
                value = ALLOWED_SETTINGS[key](value)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail=f"Invalid value for {key}")
            _set_dot(data, key, value)
            changed[key] = value
        _edit_yaml_lines(SETTINGS_PATH, changed)
        return {"status": "ok", "changed": changed}

    @local_app.post("/api/run")
    async def start_run(body: RunRequest):
        return local_manager.start(body.model_dump())

    @local_app.post("/api/stop")
    async def stop_run():
        return local_manager.stop()

    @local_app.post("/api/pause")
    async def pause_run(request: Request):
        target_paused = None
        raw = await request.body()
        if raw:
            try:
                body = json.loads(raw.decode("utf-8"))
                if isinstance(body, dict) and body.get("paused") is not None:
                    target_paused = bool(body["paused"])
            except Exception:
                pass
        if target_paused is None:
            target_paused = not target_bridge.is_paused()
        now_paused = target_bridge.set_paused(target_paused)
        return {
            "ok": True,
            "paused": now_paused,
            "status": target_bridge.status,
            "status_emoji": target_bridge.status_emoji,
        }

    @local_app.post("/api/tunnel")
    async def toggle_tunnel(request: Request):
        enable = None
        raw = await request.body()
        if raw:
            try:
                body = json.loads(raw.decode("utf-8"))
                if isinstance(body, dict) and body.get("enable") is not None:
                    enable = bool(body["enable"])
            except Exception:
                pass
        currently_on = bool(target_bridge.tunnel_url)
        if enable is None:
            enable = not currently_on
        if not enable:
            await asyncio.to_thread(target_bridge.stop_tunnel)
            return {"ok": True, "enabled": False, "tunnel_url": None}
        t_url = target_bridge.tunnel_url or await asyncio.to_thread(target_bridge.start_tunnel)
        if t_url:
            await asyncio.to_thread(
                target_bridge.notify_telegram_start,
                tunnel_url=t_url,
                mode_label="Web Command Center (opt-in)",
            )
        return {"ok": bool(t_url), "enabled": bool(t_url), "tunnel_url": t_url}

    @local_app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket):
        ok, _ = _authorize_request(ws.headers, ws.query_params, ws.cookies, target_bridge)
        if not ok:
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            while True:
                payload = target_bridge.to_state_dict()
                payload["engine_running"] = local_manager.is_running
                payload["platform"] = sys.platform
                await ws.send_text(json.dumps(payload, default=str))
                try:
                    await asyncio.wait_for(ws.receive_text(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
        except WebSocketDisconnect:
            return
        except Exception:
            return

    return local_app


app = create_app(bridge)
manager = app.state.manager


# ─────────────────────────────────────────────────────────────
#  Embedded uvicorn server helpers (for run_os.py & tests)
# ─────────────────────────────────────────────────────────────


def _bind_localhost_port(port: int) -> Tuple[socket.socket, int]:
    """Bind 127.0.0.1 cleanly with port..port+15 fallback when port > 0."""
    ports = [0] if int(port) == 0 else list(range(int(port), int(port) + 16))
    last_err: Optional[Exception] = None
    for candidate in ports:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", candidate))
            s.listen(128)
            return s, s.getsockname()[1]
        except OSError as exc:
            last_err = exc
            try:
                s.close()
            except Exception:
                pass
    raise RuntimeError(f"Could not bind localhost web dashboard: {last_err}")


def start_embedded_server(target_bridge: DashboardBridge, port: int = 8765):
    """Bind 127.0.0.1 cleanly and serve FastAPI in a background thread."""
    sub_app = create_app(target_bridge)
    sock, actual_port = _bind_localhost_port(port)

    cfg = uvicorn.Config(
        sub_app,
        host="127.0.0.1",
        port=actual_port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(cfg)
    server.install_signal_handlers = lambda: None

    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    for _ in range(100):
        if getattr(server, "started", False):
            break
        time.sleep(0.05)

    handle = (server, thread, sock)
    url = f"http://127.0.0.1:{actual_port}"
    return handle, url, actual_port


def stop_embedded_server(handle) -> None:
    if not handle:
        return
    server, thread, sock = handle
    try:
        server.should_exit = True
    except Exception:
        pass
    try:
        if thread and thread.is_alive():
            thread.join(timeout=3.0)
    except Exception:
        pass
    try:
        if sock:
            sock.close()
    except Exception:
        pass


def main():
    requested_port = int(os.environ.get("QUIZ_DASHBOARD_PORT", "8765"))
    sock, port = _bind_localhost_port(requested_port)
    enable_tunnel = (
        os.environ.get("QUIZ_ENABLE_TUNNEL", "").strip().lower() in ("1", "true", "yes")
        and os.environ.get("QUIZ_NO_TUNNEL", "").strip().lower() not in ("1", "true", "yes")
    )
    bridge.web_port = port
    bridge.web_url = f"http://127.0.0.1:{port}"
    print(f"Quiz Solver v3 dashboard: {bridge.web_url}")

    if enable_tunnel:
        def _bg_tunnel():
            time.sleep(1.2)
            t_url = bridge.start_tunnel()
            if t_url:
                print(f"Remote Web Access (Cloudflare): {t_url}")
                bridge.notify_telegram_start(tunnel_url=t_url, mode_label="Web Command Center")

        threading.Thread(target=_bg_tunnel, daemon=True).start()

    try:
        cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info")
        uvicorn.Server(cfg).run(sockets=[sock])
    finally:
        bridge.stop_tunnel()
        try:
            sock.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
