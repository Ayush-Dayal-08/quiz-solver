"""
OS-level Orchestrator implementing Mode 1 (Sequential) and Mode 2 (Selective)
while keeping all old DOM modules untouched as reference.
"""

import asyncio
from datetime import datetime
import inspect
import logging
import time
from typing import Dict, List, Optional
from urllib.parse import urlencode

from rich import box
from rich.console import Console
from rich.prompt import Prompt
from rich.table import Table

from src.activity_logger import ActivityLogger
from src.assessment_handler import AssessmentHandler
from src.auto_login import AutoLogin
from src.dashboard import Dashboard
from src.memory_manager import MemoryManager
from src.orchestrator import Orchestrator
from src.utils import Config, LOGS_DIR, call_with_optional_kwargs, human_delay, play_alert_sound
from src_os.gemini_vision import GeminiVisionHelper
from src_os.os_browser import OSBrowserManager
from src_os.os_moodle import OSMoodleController
from src_os.os_quiz import OSQuizSolver

logger = logging.getLogger("quiz_solver")
console = Console()


class OSOrchestrator:
    """Runs the full Moodle workflow via Vanilla Chrome + OS Vision/Input + Gemini Playwright."""

    def __init__(self, config: Config, dashboard: Dashboard):
        self.config = config
        self.dashboard = dashboard
        self.browser = OSBrowserManager(config, dashboard=dashboard)
        self.memory = MemoryManager()
        self.gemini = GeminiVisionHelper(config)
        self.auto_login = AutoLogin(config)
        self.activity = ActivityLogger()

        self.moodle = OSMoodleController(config, self.browser, self.memory, dashboard)
        self.moodle._stop_check = lambda: not self._running
        self.quiz_solver = OSQuizSolver(
            config,
            self.browser,
            self.moodle,
            self.gemini,
            self.memory,
            dashboard=dashboard,
            stop_check=lambda: not self._running,
        )

        self._running = False
        self._accumulated_content = ""
        self._topics_scraped = 0
        self._total_quizzes = 0
        self._total_content = 0
        self._total_questions = 0
        self._start_time = 0.0

    def _dash_call(self, method: str, *args, **kwargs):
        fn = getattr(self.dashboard, method, None)
        if callable(fn):
            return fn(*args, **kwargs)

    async def _wait_if_paused(self):
        dash = getattr(self, "dashboard", None)
        fn = getattr(dash, "wait_if_paused", None)
        if callable(fn):
            res = fn()
            if inspect.isawaitable(res):
                await res

    async def _wait_if_captcha(self):
        fn = getattr(self.moodle, "wait_if_captcha", None)
        if not callable(fn):
            return
        try:
            if "should_stop" in inspect.signature(fn).parameters:
                await fn(should_stop=lambda: not self._running)
                return
        except Exception:
            pass
        await fn()

    async def _sleep_pausable(self, seconds: float):
        remaining = max(0.0, float(seconds or 0.0))
        while remaining > 0 and self._running:
            await self._wait_if_paused()
            chunk = min(0.5, remaining)
            await asyncio.sleep(chunk)
            remaining -= chunk
        await self._wait_if_paused()

    # ─── Shared Startup & Shutdown ──────────────────────────

    async def _launch_and_ready_browsers(self):
        """Launch vanilla Quiz Chrome and Gemini context, verifying Gemini session readiness."""
        self._running = True
        self._start_time = time.time()
        self._accumulated_content = ""
        self._topics_scraped = 0
        self.gemini.cleanup_context_files()
        self.memory.site_map = {}

        self._dash_call("set_memory", self.memory)
        self.dashboard.set_status("LAUNCHING BROWSERS", "🚀")
        await self.dashboard.update()
        await self.browser.launch(start_url=self.moodle.dashboard_url)
        await self._ensure_gemini_ready(navigate=False)
        self.browser.focus_quiz()

    async def _startup(self, course_code: str) -> bool:
        self._dash_call("set_course", course_code)
        await self._launch_and_ready_browsers()

        self.dashboard.set_status("FINDING COURSE", "🔍")
        self.dashboard.log_info(f"Opening course: {course_code}")
        await self.dashboard.update()

        if not await self.moodle.find_and_open_course(course_code):
            self.dashboard.log_error(f"Course '{course_code}' not found!")
            self.dashboard.set_status("COURSE NOT FOUND", "❌")
            await self.dashboard.update()
            return False
        self.dashboard.log_success(f"Course opened: {course_code} ✓")
        self.browser.focus_quiz()
        return True

    async def _ensure_gemini_ready(self, navigate: bool = True):
        self.dashboard.log_info("Checking Gemini browser...")
        gemini_page = await self.browser.get_gemini_page()
        if navigate:
            await self.browser.navigate_gemini()
        await human_delay(2.0, 0.5)

        if await self.auto_login.is_login_page(gemini_page, "gemini"):
            self.dashboard.log_info("Signing in to Gemini...")
            inner_continue = urlencode({"continue": "https://gemini.google.com/app"})
            gemini_signin = f"https://gemini.google.com/signin?{inner_continue}"
            outer_query = urlencode(
                {
                    "continue": gemini_signin,
                    "followup": gemini_signin,
                    "passive": "1209600",
                    "flowName": "GlifWebSignIn",
                    "flowEntry": "ServiceLogin",
                }
            )
            google_login_url = f"https://accounts.google.com/v3/signin/identifier?{outer_query}"
            await gemini_page.goto(google_login_url, wait_until="domcontentloaded", timeout=15000)
            await human_delay(2.0, 0.5)
            ok = await self.auto_login.perform_login(gemini_page, "gemini")
            if ok:
                try:
                    await gemini_page.wait_for_url("**/gemini.google.com/**", timeout=15000)
                except Exception:
                    pass

            # If 2FA / Google CAPTCHA is still open, bring Gemini to front and wait automatically
            while (
                self._running
                and (
                    await self.auto_login.is_login_page(gemini_page, "gemini")
                    or "gemini.google.com" not in gemini_page.url
                    or not await self.gemini.is_gemini_ready(gemini_page)
                )
            ):
                if self.dashboard.status != "GEMINI 2FA/CAPTCHA":
                    self.dashboard.set_status("GEMINI 2FA/CAPTCHA", "🛡️")
                    self.dashboard.log_warning(
                        "Solve Google 2FA / CAPTCHA in the Gemini window — waiting automatically..."
                    )
                    await self.dashboard.update()
                    try:
                        await gemini_page.bring_to_front()
                    except Exception:
                        pass
                    if self.config.get("captcha.sound_alert", True):
                        await asyncio.to_thread(
                            play_alert_sound,
                            self.config.get("captcha.alert_frequency", 1000),
                            self.config.get("captcha.alert_duration", 500),
                        )
                await asyncio.sleep(2.0)

            self.dashboard.log_success("Gemini account: logged in ✓")
            self.browser.focus_quiz()
        else:
            self.dashboard.log_success("Gemini account: logged in ✓")

    async def _shutdown(self):
        self._running = False
        self.memory.save_all()
        stats = self.memory.get_stats()
        stats["quizzes_passed"] = self.dashboard.quizzes_passed
        stats["quizzes_failed"] = self.dashboard.quizzes_failed
        Dashboard.print_summary(stats)
        await self.browser.close()

    @staticmethod
    def build_sequential_list(
        items: list,
        include_assessments: bool = True,
        topics_first: bool = True,
        include_feedbacks: bool = True,
    ) -> list:
        """
        Sort explored items into strict curriculum order:
        - topics_first=True (default): Topic 1.1.1 -> Topic 1.1.2 -> ... -> Quiz 1.1.1 -> Quiz 1.1.2 -> ... -> Feedback -> Assessment.
        - topics_first=False: Topic 1.1.1 -> Quiz 1.1.1 -> Topic 1.1.2 -> Quiz 1.1.2 -> ... -> Feedback -> Assessment.
        Deduplicates by (item_type, quiz_number).
        """
        topics = [i for i in items if i.get("item_type") == "topic"]
        quizzes = [i for i in items if i.get("item_type") == "quiz"]
        feedbacks = [i for i in items if i.get("item_type") == "feedback"]
        assessments = [i for i in items if i.get("item_type") == "assessment"]

        def sort_key(item):
            num = item.get("quiz_number") or "99.99.99"
            try:
                return tuple(int(p) for p in str(num).split("."))
            except (ValueError, AttributeError):
                return (99, 99, 99)

        topics.sort(key=sort_key)
        quizzes.sort(key=sort_key)

        ordered = []
        seen_keys = set()

        if topics_first:
            for t in topics:
                t_key = ("topic", t.get("quiz_number") or t.get("text", ""))
                if t_key not in seen_keys:
                    seen_keys.add(t_key)
                    ordered.append(t)
            for q in quizzes:
                q_key = ("quiz", q.get("quiz_number") or q.get("text", ""))
                if q_key not in seen_keys:
                    seen_keys.add(q_key)
                    ordered.append(q)
        else:
            combined = []
            for idx, it in enumerate(topics + quizzes):
                itype = it.get("item_type", "")
                key = (itype, it.get("quiz_number") or it.get("text", ""))
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                type_rank = 0 if itype == "topic" else 1
                combined.append((sort_key(it), type_rank, idx, it))
            combined.sort(key=lambda row: (row[0], row[1], row[2]))
            ordered.extend(row[3] for row in combined)

        if include_feedbacks:
            ordered.extend(feedbacks)
        if include_assessments:
            ordered.extend(assessments)
        return ordered

    async def _activate_course(self, course_code: str, is_first: bool) -> bool:
        """Open initial course (with browser launch) or switch cleanly inside active session."""
        if is_first:
            return await self._startup(course_code)
        self.gemini.cleanup_context_files()
        self.memory.site_map = {}
        self._accumulated_content = ""
        self._topics_scraped = 0
        self._dash_call("set_course", course_code)
        self.dashboard.set_status("FINDING COURSE", "🔍")
        self._dash_call("log_info", f"Switching to next course: {course_code}")
        await self.dashboard.update()
        if not await self.moodle.find_and_open_course(course_code):
            self._dash_call("log_error", f"Course '{course_code}' not found!")
            self.dashboard.set_status("COURSE NOT FOUND", "❌")
            await self.dashboard.update()
            return False
        self._dash_call("log_success", f"Course opened: {course_code} ✓")
        if hasattr(self, "browser") and self.browser:
            self.browser.focus_quiz()
        return True

    @staticmethod
    def _resolve_course_modules(course_code: str, target_modules) -> List[int]:
        """Resolve per-course or uniform module list for a given course code."""
        if isinstance(target_modules, dict):
            key_up = course_code.strip().upper()
            for k, v in target_modules.items():
                if str(k).strip().upper() == key_up:
                    return [int(m) for m in v]
            return [int(m) for m in target_modules.get("*", [])]
        return [int(m) for m in target_modules]

    async def _recover_after_error(self, context_label: str, err: Exception):
        """Log long-run error and reset quiz browser back to Tab 1 so subsequent work continues."""
        logger.exception(f"{context_label} error: {err}")
        self._dash_call("log_error", f"{context_label} error: {str(err)[:90]}")
        try:
            browser = getattr(getattr(self, "moodle", None), "browser", None)
            if browser:
                if hasattr(browser, "switch_to_tab"):
                    await browser.switch_to_tab(1)
                if hasattr(browser, "focus_quiz"):
                    browser.focus_quiz()
        except Exception:
            pass

    async def verify_and_complete_course(
        self,
        course_code: str,
        course_modules: List[int],
        include_assessment: bool = False,
        include_feedback: bool = True,
        night_mode: bool = False,
        item_batch_size: int = 5,
    ) -> Dict[str, object]:
        """
        Post-run verification & catch-up pass:
        1. Inspect Course Overview module progress percentages.
        2. Perform a fresh visual scan inside target modules for 'To do' items.
        3. Re-run undone items (up to night.verify_passes sweeps in --night mode).
        """
        if not self._running or not course_modules:
            return {"overview_pct": {}, "dead_modules": [], "remaining_items": {}}
        self._dash_call("set_status", "VERIFYING", "🔎")
        await self.dashboard.update()

        if hasattr(self.moodle, "scan_course_overview_progress"):
            try:
                pct_map = await self.moodle.scan_course_overview_progress(course_modules)
                pct_summary = " | ".join(
                    f"M{m}:{'locked' if pct_map.get(m) is None else f'{pct_map[m]}%'}"
                    for m in course_modules
                )
                self._dash_call("log_info", f"🔎 [Verify Overview] {course_code} -> {pct_summary}")
            except Exception as e:
                logger.debug(f"Overview verify scan skipped: {e}")

        allowed_types = {"topic", "quiz"}
        if include_feedback:
            allowed_types.add("feedback")
        if include_assessment:
            allowed_types.add("assessment")

        max_passes = int(self.config.get("night.verify_passes", 3) or 3) if night_mode else 1
        cooldown = float(self.config.get("night.verify_cooldown", 15.0) or 0.0) if night_mode else 0.0
        pending_mods = list(course_modules)
        remaining_items: Dict[int, List[str]] = {}

        for v_pass in range(max(1, max_passes)):
            if not self._running or not pending_mods:
                break
            if night_mode and v_pass > 0:
                self._dash_call(
                    "log_info",
                    f"🌙 [Night Verify Sweep {v_pass + 1}/{max_passes}] {course_code}: retrying modules {pending_mods}",
                )
            next_pending: List[int] = []
            for mod_num in pending_mods:
                if not self._running:
                    break
                await self._wait_if_paused()
                try:
                    await self.moodle.explore_modules([mod_num], force=True)
                    mod_data = self.memory.get_site_map(f"module_{mod_num}")
                    items = mod_data.get("items", []) if mod_data else []
                    if not items:
                        self._dash_call("log_warning", f"⚠ [Verify] {course_code} M{mod_num}: 0 items scanned")
                        remaining_items[mod_num] = ["0 items / locked or unreachable"]
                        next_pending.append(mod_num)
                        continue

                    undone_allowed = [
                        it for it in items
                        if it.get("item_type") in allowed_types and not it.get("is_completed")
                    ]
                    if not undone_allowed:
                        remaining_items.pop(mod_num, None)
                        self._dash_call("log_success", f"✓ [Verify] {course_code} Module {mod_num}: all tasks Done ✓")
                        continue

                    catchup = self.build_sequential_list(
                        undone_allowed,
                        include_assessments=include_assessment,
                        include_feedbacks=include_feedback,
                    )
                    self._dash_call(
                        "log_warning",
                        f"↻ [Verify] {course_code} Module {mod_num}: {len(catchup)} undone item(s) — catching up...",
                    )
                    self._reset_module_context(mod_num)
                    self._dash_call("set_module", f"{course_code} • Verify M{mod_num}")
                    await self._run_queue(
                        catchup,
                        mod_num,
                        handle_assessments_inline=include_assessment,
                        item_batch_size=item_batch_size,
                    )

                    # Confirm post-catchup status cleanly
                    await self.moodle.explore_modules([mod_num], force=True)
                    after_items = (self.memory.get_site_map(f"module_{mod_num}") or {}).get("items", [])
                    still_left = [
                        it for it in after_items
                        if it.get("item_type") in allowed_types and not it.get("is_completed")
                    ]
                    if not still_left:
                        remaining_items.pop(mod_num, None)
                        self._dash_call("log_success", f"✓ [Verify] {course_code} Module {mod_num}: catch-up 100% complete!")
                    else:
                        names = [(it.get("quiz_number") or it.get("text", ""))[:24] for it in still_left]
                        remaining_items[mod_num] = names
                        next_pending.append(mod_num)
                        self._dash_call(
                            "log_warning",
                            f"⚠ [Verify] {course_code} M{mod_num}: {len(still_left)} still incomplete ({', '.join(names[:4])})",
                        )
                except Exception as e:
                    remaining_items[mod_num] = [f"error: {str(e)[:60]}"]
                    next_pending.append(mod_num)
                    await self._recover_after_error(f"Verify {course_code} M{mod_num}", e)
            pending_mods = next_pending
            if pending_mods and self._running and v_pass + 1 < max_passes and cooldown > 0:
                await self._sleep_pausable(cooldown)

        pct_after = {}
        if hasattr(self.moodle, "scan_course_overview_progress"):
            try:
                pct_after = await self.moodle.scan_course_overview_progress(course_modules)
                pct_summary = " | ".join(
                    f"M{m}:{'locked' if pct_after.get(m) is None else f'{pct_after[m]}%'}"
                    for m in course_modules
                )
                self._dash_call("log_info", f"📊 [Post-Verify Overview] {course_code} -> {pct_summary}")
            except Exception:
                pass

        return {
            "overview_pct": pct_after,
            "dead_modules": list(pending_mods),
            "remaining_items": remaining_items,
        }

    # ─── Mode 1: Sequential ─────────────────────────────────

    async def _run_night_dead_pass(
        self,
        dead_targets: Dict[str, List[int]],
        course_summaries: Dict[str, dict],
        include_assessment: bool,
        include_feedback: bool,
        item_batch_size: int = 5,
    ):
        """End-of-night final retry over any locked, errored, or persistently incomplete modules."""
        if not dead_targets or not self._running:
            return
        total_dead = sum(len(v) for v in dead_targets.values())
        self._dash_call(
            "log_warning",
            f"🌙 [Night Final Pass] Re-trying {total_dead} dead/incomplete module(s) across {len(dead_targets)} course(s) one final time...",
        )
        final_wait = float(self.config.get("night.final_pass_cooldown", 25.0) or 0.0)
        if final_wait > 0:
            await self._sleep_pausable(final_wait)

        for course_code, mods in dead_targets.items():
            if not self._running or not mods:
                continue
            await self._wait_if_paused()
            unique_mods = sorted({int(m) for m in mods})
            try:
                if not await self._activate_course(course_code, is_first=False):
                    continue
                final_res = await self.verify_and_complete_course(
                    course_code,
                    unique_mods,
                    include_assessment=include_assessment,
                    include_feedback=include_feedback,
                    night_mode=False,
                    item_batch_size=item_batch_size,
                )
                prev = course_summaries.setdefault(
                    course_code, {"overview_pct": {}, "dead_modules": [], "remaining_items": {}}
                )
                prev["overview_pct"].update(final_res.get("overview_pct") or {})
                prev["dead_modules"] = list(final_res.get("dead_modules") or [])
                for m in unique_mods:
                    if m in (final_res.get("remaining_items") or {}):
                        prev["remaining_items"][m] = final_res["remaining_items"][m]
                    else:
                        prev["remaining_items"].pop(m, None)
            except Exception as e:
                await self._recover_after_error(f"NightFinal {course_code}", e)

    def _write_night_report(self, courses: List[str], course_summaries: Dict[str, dict]) -> str:
        """Write morning Markdown summary report under logs/ and log rerun hints if anything stayed dead."""
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_path = LOGS_DIR / f"night_report_{ts}.md"
        elapsed = time.time() - self._start_time

        lines = [
            f"# Night Run Report ({ts})",
            "",
            f"- Elapsed: `{elapsed:.0f}s`",
            f"- Quizzes completed: `{self._total_quizzes}`",
            f"- Content items done: `{self._total_content}`",
            f"- Errors logged: `{getattr(self.dashboard, 'error_count', 0)}`",
            "",
            "## Course Status",
        ]
        rerun_specs = []
        for code in courses:
            summary = course_summaries.get(code, {})
            pct_map = summary.get("overview_pct") or {}
            rem = summary.get("remaining_items") or {}
            dead = summary.get("dead_modules") or []
            lines.append(f"### {code}")
            if not summary:
                lines.append("- Status: Course failed to open")
                continue
            for m in sorted({*pct_map.keys(), *rem.keys(), *dead}):
                pct_str = "locked/unknown" if pct_map.get(m) is None else f"{pct_map[m]}%"
                if m in rem and rem[m]:
                    lines.append(f"- Module {m}: `{pct_str}` — remaining: {', '.join(rem[m][:6])}")
                else:
                    lines.append(f"- Module {m}: `{pct_str}` — Done")
            unfinished_mods = sorted({int(m) for m in [*dead, *rem.keys()]})
            if unfinished_mods:
                rerun_specs.append(f"{code}:{','.join(str(m) for m in unfinished_mods)}")

        lines.append("")
        if rerun_specs:
            cmd = f".\\venv\\Scripts\\python.exe run_os.py --code {' '.join(rerun_specs)} --night"
            lines.append("## Rerun Unfinished Items")
            lines.append(f"```powershell\n{cmd}\n```")
        else:
            lines.append("## Result")
            lines.append("All targeted modules completed with zero remaining items.")

        report_path.write_text("\n".join(lines), encoding="utf-8")
        self._dash_call("log_info", f"📝 Night report saved: {report_path}")
        return str(report_path)

    async def run_sequential(
        self,
        course_codes,
        target_modules,
        include_assessment: bool = False,
        include_feedback: bool = True,
        night_mode: Optional[bool] = None,
    ):
        is_night = (
            bool(night_mode)
            if night_mode is not None
            else bool(getattr(getattr(self, "config", None), "get", lambda *a: False)("night.enabled", False))
        )
        self._dash_call("set_mode", "Night (Mode 1)" if is_night else "Sequential (Mode 1)")
        courses = [course_codes] if isinstance(course_codes, str) else [c for c in course_codes if c]
        total_planned_mods = sum(len(self._resolve_course_modules(c, target_modules)) for c in courses)
        completed_mods = 0
        self._dash_call("set_job_plan", total_planned_mods, 0)
        course_summaries: Dict[str, dict] = {}
        dead_targets: Dict[str, List[int]] = {}
        try:
            for c_idx, course_code in enumerate(courses):
                if c_idx > 0 and not self._running:
                    break
                await self._wait_if_paused()
                course_mods = self._resolve_course_modules(course_code, target_modules)
                if not course_mods:
                    continue
                try:
                    if not await self._activate_course(course_code, is_first=(c_idx == 0)):
                        if is_night:
                            dead_targets[course_code] = list(course_mods)
                        if c_idx == 0:
                            return
                        continue

                    self.dashboard.set_status("EXPLORING", "🔍")
                    await self.dashboard.update()
                    await self.moodle.explore_modules(course_mods)

                    for mod_num in course_mods:
                        if not self._running:
                            break
                        await self._wait_if_paused()
                        try:
                            mod_data = self.memory.get_site_map(f"module_{mod_num}")
                            if not mod_data or not mod_data.get("items"):
                                await self.moodle.explore_modules([mod_num], force=True)
                                mod_data = self.memory.get_site_map(f"module_{mod_num}")
                            items = mod_data.get("items", []) if mod_data else []
                            if not items:
                                self.dashboard.log_warning(f"No items found in {course_code} Module {mod_num}")
                                dead_targets.setdefault(course_code, []).append(mod_num)
                                continue

                            ordered = self.build_sequential_list(
                                items, include_assessments=False, include_feedbacks=include_feedback
                            )
                            self._reset_module_context(mod_num)
                            self.dashboard.set_module(f"{course_code} • Module {mod_num}")
                            await self._run_queue(ordered, mod_num)

                            if include_assessment and self._running:
                                assessments = [i for i in items if i.get("item_type") == "assessment"]
                                if assessments:
                                    await self._run_assessments(assessments, mod_num)
                            completed_mods += 1
                            self._dash_call("set_job_plan", total_planned_mods, completed_mods)
                        except KeyboardInterrupt:
                            raise
                        except Exception as mod_err:
                            dead_targets.setdefault(course_code, []).append(mod_num)
                            await self._recover_after_error(f"{course_code} Module {mod_num}", mod_err)

                    if self._running:
                        verify_res = await self.verify_and_complete_course(
                            course_code,
                            course_mods,
                            include_assessment=include_assessment,
                            include_feedback=include_feedback,
                            night_mode=is_night,
                        )
                        course_summaries[course_code] = verify_res
                        for dm in verify_res.get("dead_modules", []) or []:
                            dead_targets.setdefault(course_code, []).append(dm)
                except KeyboardInterrupt:
                    raise
                except Exception as course_err:
                    dead_targets.setdefault(course_code, []).extend(course_mods)
                    await self._recover_after_error(f"Course {course_code}", course_err)

            if is_night and self._running and dead_targets:
                await self._run_night_dead_pass(
                    dead_targets, course_summaries, include_assessment, include_feedback
                )

            self._finish_summary()
        except KeyboardInterrupt:
            self.dashboard.set_status("INTERRUPTED", "⛔")
        finally:
            if is_night:
                try:
                    self._write_night_report(courses, course_summaries)
                except Exception as e:
                    logger.debug(f"Night report write skipped: {e}")
            await self._shutdown()

    # ─── Mode: Undone Catch-Up (All Subjects/Modules 1-by-1) ─────────

    async def run_undone(
        self,
        course_codes=None,
        target_modules=None,
        night_mode: bool = True,
    ):
        """
        Scan enrolled/specified courses, skip 100%-done & locked modules via Course Overview,
        and complete all remaining undone Topics and Quizzes strictly 1-by-1 module by module.
        """
        self._dash_call("set_mode", "Undone 1-by-1")
        courses: List[str] = []
        course_summaries: Dict[str, dict] = {}
        dead_targets: Dict[str, List[int]] = {}
        try:
            await self._launch_and_ready_browsers()
            if course_codes:
                courses = (
                    [course_codes]
                    if isinstance(course_codes, str)
                    else [str(c).strip().upper() for c in course_codes if str(c).strip()]
                )
            else:
                self._dash_call("set_status", "DISCOVERING COURSES", "🔍")
                await self.dashboard.update()
                courses = await self.moodle.discover_undone_courses()

            if not courses:
                self._dash_call("log_success", "✓ No incomplete courses found on My Courses!")
                self._finish_summary()
                return

            self._dash_call("log_info", f"📋 [Undone] Target courses ({len(courses)}): {', '.join(courses)}")
            self._dash_call("set_job_plan", len(courses), 0)

            for c_idx, course_code in enumerate(courses):
                if not self._running:
                    break
                await self._wait_if_paused()
                explicit_mods = self._resolve_course_modules(course_code, target_modules) if target_modules else []
                try:
                    if not await self._activate_course(course_code, is_first=False):
                        if explicit_mods:
                            dead_targets[course_code] = list(explicit_mods)
                        continue

                    pct_map = await self.moodle.scan_course_overview_progress(explicit_mods or None)
                    if explicit_mods:
                        undone_mods = [
                            m for m in explicit_mods
                            if (pct_map.get(m, -1) is not None and pct_map.get(m, -1) < 100)
                        ]
                    else:
                        undone_mods = sorted(
                            m for m, pct in pct_map.items() if pct is not None and pct < 100
                        )

                    pct_summary = " | ".join(
                        f"M{m}:{'locked' if pct_map.get(m) is None else ('?' if pct_map[m] < 0 else f'{pct_map[m]}%')}"
                        for m in sorted(pct_map)
                    ) or "none detected"
                    self._dash_call("log_info", f"📊 [Undone Overview] {course_code} -> {pct_summary}")

                    if not undone_mods:
                        self._dash_call("log_success", f"✓ [Undone] {course_code}: all unlocked modules 100% done")
                        course_summaries[course_code] = {
                            "overview_pct": pct_map,
                            "dead_modules": [],
                            "remaining_items": {},
                        }
                        self._dash_call("set_job_plan", len(courses), c_idx + 1)
                        continue

                    for mod_num in undone_mods:
                        if not self._running:
                            break
                        await self._wait_if_paused()
                        try:
                            await self.moodle.explore_modules([mod_num], force=True)
                            mod_data = self.memory.get_site_map(f"module_{mod_num}")
                            items = mod_data.get("items", []) if mod_data else []
                            undone_items = [
                                it for it in items
                                if it.get("item_type") in ("topic", "quiz") and not it.get("is_completed")
                            ]
                            if not undone_items:
                                self._dash_call("log_success", f"✓ [Undone] {course_code} M{mod_num}: 0 undone topics/quizzes")
                                continue

                            ordered = self.build_sequential_list(
                                undone_items, include_assessments=False, include_feedbacks=False
                            )
                            self._reset_module_context(mod_num)
                            self.dashboard.set_module(f"{course_code} • Undone M{mod_num}")
                            self._dash_call(
                                "log_info",
                                f"🎯 [Undone 1-by-1] {course_code} M{mod_num}: {len(ordered)} topic/quiz item(s)",
                            )
                            await self._run_queue(
                                ordered,
                                mod_num,
                                handle_assessments_inline=False,
                                item_batch_size=1,
                            )
                        except KeyboardInterrupt:
                            raise
                        except Exception as mod_err:
                            dead_targets.setdefault(course_code, []).append(mod_num)
                            await self._recover_after_error(f"Undone {course_code} M{mod_num}", mod_err)

                    if self._running:
                        verify_res = await self.verify_and_complete_course(
                            course_code,
                            undone_mods,
                            include_assessment=False,
                            include_feedback=False,
                            night_mode=bool(night_mode),
                            item_batch_size=1,
                        )
                        course_summaries[course_code] = verify_res
                        for dm in verify_res.get("dead_modules", []) or []:
                            dead_targets.setdefault(course_code, []).append(dm)
                    self._dash_call("set_job_plan", len(courses), c_idx + 1)
                except KeyboardInterrupt:
                    raise
                except Exception as course_err:
                    if explicit_mods:
                        dead_targets.setdefault(course_code, []).extend(explicit_mods)
                    await self._recover_after_error(f"Undone Course {course_code}", course_err)

            if self._running and dead_targets:
                await self._run_night_dead_pass(
                    dead_targets,
                    course_summaries,
                    include_assessment=False,
                    include_feedback=False,
                    item_batch_size=1,
                )

            self._finish_summary()
        except KeyboardInterrupt:
            self.dashboard.set_status("INTERRUPTED", "⛔")
        finally:
            if courses:
                try:
                    self._write_night_report(courses, course_summaries)
                except Exception as e:
                    logger.debug(f"Night report write skipped: {e}")
            await self._shutdown()

    # ─── Mode 2: Selective ──────────────────────────────────

    async def run_selective(self, course_codes, target_modules, include_assessment: bool = True):
        self._dash_call("set_mode", "Selective (Mode 2)")
        courses = [course_codes] if isinstance(course_codes, str) else [c for c in course_codes if c]
        total_planned_mods = sum(len(self._resolve_course_modules(c, target_modules)) for c in courses)
        completed_mods = 0
        self._dash_call("set_job_plan", total_planned_mods, 0)
        try:
            for c_idx, course_code in enumerate(courses):
                if c_idx > 0 and not self._running:
                    break
                await self._wait_if_paused()
                course_mods = self._resolve_course_modules(course_code, target_modules)
                if not course_mods:
                    continue
                if not await self._activate_course(course_code, is_first=(c_idx == 0)):
                    if c_idx == 0:
                        return
                    continue

                self.dashboard.set_status("EXPLORING", "🔍")
                await self.dashboard.update()
                await self.moodle.explore_modules(course_mods)

                for mod_num in course_mods:
                    if not self._running:
                        break
                    await self._wait_if_paused()
                    mod_data = self.memory.get_site_map(f"module_{mod_num}")
                    raw_items = mod_data.get("items", []) if mod_data else []
                    items = self.build_sequential_list(raw_items, include_assessments=True)
                    if not items:
                        console.print(f"[red]No data found for {course_code} module {mod_num}[/]")
                        continue

                    await self.dashboard.stop()
                    selected = self._prompt_user_selection(
                        mod_num, items, include_assessments=include_assessment
                    )
                    await self.dashboard.start()
                    if not selected:
                        continue

                    self._reset_module_context(mod_num)
                    self.dashboard.set_module(f"{course_code} • Module {mod_num}")
                    await self._run_queue(selected, mod_num, handle_assessments_inline=True)
                    completed_mods += 1
                    self._dash_call("set_job_plan", total_planned_mods, completed_mods)

            self._finish_summary()
        except KeyboardInterrupt:
            self.dashboard.set_status("INTERRUPTED", "⛔")
        finally:
            await self._shutdown()

    def _prompt_user_selection(
        self, mod_num: int, items: list, include_assessments: bool = True
    ) -> list:
        table = Table(box=box.SIMPLE_HEAVY, show_header=True)
        table.add_column("#", style="dim", width=4)
        table.add_column("Type", width=11)
        table.add_column("Num", width=9)
        table.add_column("Name", min_width=32)

        for idx, it in enumerate(items, 1):
            table.add_row(
                str(idx),
                it.get("item_type", "?"),
                str(it.get("quiz_number") or "-"),
                it.get("text", "Unknown")[:55],
            )
        console.print(f"\n[bold bright_cyan]Module {mod_num}[/]")
        console.print(table)
        if getattr(self.dashboard, "non_interactive", False):
            self.dashboard.log_info("Non-interactive run: selecting all module items")
            if not include_assessments:
                items = [i for i in items if i.get("item_type") != "assessment"]
            return list(items)
        sel = Prompt.ask(
            "[bold cyan]Select items[/] [dim](e.g. 1,3,5-8 or 'all')[/]",
            default="all",
        )
        chosen = Orchestrator._parse_selection(sel, len(items))
        return [items[i] for i in chosen]

    def _reset_module_context(self, mod_num: int):
        self._accumulated_content = ""
        self._topics_scraped = 0
        self.moodle.content_cleaner.clear_module_content(mod_num)

    # ─── Queue & Item Execution ─────────────────────────────

    async def _run_queue(
        self,
        queue: list,
        mod_num: int,
        handle_assessments_inline: bool = False,
        item_batch_size: int = 5,
    ):
        total = len(queue)
        self._dash_call("set_queue", queue, current_index=-1)
        idx_by_id = {id(it): idx for idx, it in enumerate(queue)}

        # Phase 1: Batch-open all learning content topics via Ctrl+Click multi-tab flow
        await self._wait_if_paused()
        topic_items = [it for it in queue if it.get("item_type") == "topic"]
        if topic_items and self._running:
            self.dashboard.set_status("CONTENT", "📖")
            self.dashboard.set_quiz(
                f"📖 Topics (0/{len(topic_items)})", 1, total
            )
            await self.dashboard.update()

            def _on_topic_state(t_item: dict, state: str):
                q_idx = idx_by_id.get(id(t_item))
                if q_idx is not None:
                    self._dash_call("mark_queue_item", q_idx, state)
                if state == "current":
                    qnum = t_item.get("quiz_number") or "?"
                    ttxt = t_item.get("text", "Topic")
                    self.dashboard.set_quiz(f"📖 {qnum} {ttxt[:28]}", (q_idx or 0) + 1, total)

            await self._wait_if_captcha()
            topic_results = await self.moodle.open_topics_multi_tab(
                topic_items,
                mod_num,
                batch_size=item_batch_size,
                retry_batch_size=min(3, item_batch_size),
                on_state=_on_topic_state,
            )
            for t_item, cleaned, done in topic_results:
                qnum = t_item.get("quiz_number") or "?"
                text = t_item.get("text", "Unknown")
                q_idx = idx_by_id.get(id(t_item), -1)
                if cleaned and len(cleaned) > 20:
                    self._accumulated_content += (
                        f"\n\n--- Topic {qnum}: {text} ---\n{cleaned}\n"
                    )
                    self._topics_scraped += 1
                    self._dash_call("set_context_chars", len(self._accumulated_content))
                if done:
                    self._total_content += 1
                    if q_idx >= 0:
                        self._dash_call("mark_queue_item", q_idx, "done")
                    self.dashboard.log_success(
                        f"[{q_idx + 1}/{total}] Topic {qnum} done ✓"
                    )
                else:
                    if q_idx >= 0:
                        self._dash_call("mark_queue_item", q_idx, "failed")
                    self.dashboard.log_error(
                        f"[{q_idx + 1}/{total}] Topic {qnum} incomplete"
                    )
            await self.dashboard.update()

        # Phase 2: Staged multi-tab quiz batching (open 5 -> start 5 -> scrape & Gemini 5 -> mark & verify 5 -> submit 5 -> grade & close 5; retry failed in 3; then 1 by 1)
        await self._wait_if_paused()
        quiz_items = [it for it in queue if it.get("item_type") == "quiz"]
        if quiz_items and self._running:
            self.dashboard.set_status("SOLVING", "▶")
            self.dashboard.set_quiz(
                f"📝 Quizzes (0/{len(quiz_items)})", 1, total
            )
            await self.dashboard.update()
            prior_wrong_map = {}

            def _on_quiz_state(q_item: dict, state: str):
                q_idx = idx_by_id.get(id(q_item))
                if q_idx is not None:
                    self._dash_call("mark_queue_item", q_idx, state)
                qnum = q_item.get("quiz_number") or "?"
                qtxt = q_item.get("text", "Quiz")
                if state == "current":
                    self.dashboard.set_quiz(f"📝 {qnum} {qtxt[:28]}", (q_idx or 0) + 1, total)

            async def _solve_loaded_quiz_fallback(q_item: dict):
                q_idx = idx_by_id.get(id(q_item), -1)
                qnum = q_item.get("quiz_number") or "?"
                qtxt = q_item.get("text", "Unknown")
                self.dashboard.set_status("SOLVING", "▶")
                self.dashboard.set_quiz(f"📝 {qnum} {qtxt[:28]}", q_idx + 1, total)
                await self.dashboard.update()
                override = 1 if id(q_item) in prior_wrong_map else None
                ok = await self._solve_single_quiz(
                    q_item,
                    mod_num,
                    max_reattempts_override=override,
                    initial_wrong_attempts=prior_wrong_map.get(id(q_item)),
                )
                return ok, ok

            async def _run_staged_batch(tab_sessions: list):
                await self._run_staged_quiz_batch_tabs(
                    tab_sessions, mod_num, prior_wrong_map, idx_by_id, total
                )

            await self._wait_if_captcha()
            quiz_results = await self.moodle.open_quizzes_multi_tab(
                quiz_items,
                mod_num,
                process_fn=_solve_loaded_quiz_fallback,
                batch_runner_fn=_run_staged_batch,
                batch_size=item_batch_size,
                retry_batch_size=min(3, item_batch_size),
                on_state=_on_quiz_state,
            )
            for q_item, _, ok in quiz_results:
                qnum = q_item.get("quiz_number") or "?"
                q_idx = idx_by_id.get(id(q_item), -1)
                if ok:
                    self._total_quizzes += 1
                    if q_idx >= 0:
                        self._dash_call("mark_queue_item", q_idx, "done")
                    self.dashboard.log_success(f"[{q_idx + 1}/{total}] Quiz {qnum} completed!")
                else:
                    if q_idx >= 0:
                        self._dash_call("mark_queue_item", q_idx, "failed")
                    self.dashboard.log_error(f"[{q_idx + 1}/{total}] Quiz {qnum} failed")
            await self.dashboard.update()

        # Phase 3: Attempt feedback forms and inline assessments sequentially
        for idx, item in enumerate(queue, 1):
            if not self._running:
                break
            await self._wait_if_paused()
            itype = item.get("item_type", "unknown")
            if itype in ("topic", "quiz"):
                continue

            self._dash_call("mark_queue_item", idx - 1, "current")
            await self._wait_if_captcha()

            qnum = item.get("quiz_number") or "?"
            text = item.get("text", "Unknown")

            if itype == "assessment" and handle_assessments_inline:
                await self._run_assessments([item], mod_num)
                self._dash_call("mark_queue_item", idx - 1, "done")
                continue

            if not await self.moodle.open_item(item, mod_num):
                self._dash_call("mark_queue_item", idx - 1, "failed")
                self.dashboard.log_error(f"[{idx}/{total}] Failed to open {qnum}")
                continue

            if itype == "feedback":
                self.dashboard.set_status("FEEDBACK", "📋")
                self.dashboard.set_quiz(f"📋 {text[:30]}", idx, total)
                await self.dashboard.update()
                if await self.quiz_solver.complete_feedback_form():
                    self._total_content += 1
                    self._dash_call("mark_queue_item", idx - 1, "done")
                    self.dashboard.log_success(f"[{idx}/{total}] Feedback completed ✓")
                else:
                    self._dash_call("mark_queue_item", idx - 1, "failed")

            await self.dashboard.update()

    # ─── Single Quiz Flow + Re-attempt ──────────────────────

    async def _prepare_gemini_context(self, mod_num: int, start_fresh: bool = True) -> str:
        """Start new Gemini chat (optional) and upload module content file."""
        prompt_prefix = ""
        try:
            gemini_page = await self.browser.get_gemini_page()
            if start_fresh:
                await self.gemini.start_new_chat(gemini_page)
            if self._accumulated_content and len(self._accumulated_content) > 50:
                ok = await self.gemini.upload_context_file(
                    gemini_page, self._accumulated_content, mod_num
                )
                if ok:
                    prompt_prefix = "Use the reference study file already uploaded in this chat."
                else:
                    snippet = self._accumulated_content[-6000:]
                    prompt_prefix = f"Reference material:\n{snippet}"
        except Exception as e:
            logger.warning(f"Gemini context prep warning: {e}")
        return prompt_prefix

    @staticmethod
    def _build_retry_feedback_prefix(base_prefix: str, prior_wrong_attempts: List[dict]) -> str:
        """Append 0% wrong-answer feedback to prompt_prefix so Gemini corrects failed choices."""
        if not prior_wrong_attempts:
            return base_prefix
        feedback_parts = [
            "IMPORTANT — PREVIOUS ATTEMPT(S) FAILED! Analyze why the previously marked option(s) lost marks and provide the TRUE accurate option(s) with exact verbatim wording from the screenshot:"
        ]
        for p_idx, prev in enumerate(prior_wrong_attempts[-2:], 1):
            sel_lines = "; ".join(
                f"Q{s['q_num']} ('{s['question'][:60]}'): marked [{s['selected']}]"
                for s in prev.get("selections", [])
            )
            feedback_parts.append(
                f"Attempt {p_idx} scored {prev['grade']}% ({prev['marks']}): {sel_lines or 'no selections recorded'}."
            )
        feedback_parts.append(
            "Do NOT repeat those wrong answers. Check the uploaded study material carefully and copy the exact correct option letter(s) and verbatim option text from the screenshot."
        )
        return f"{base_prefix}\n\n" + "\n".join(feedback_parts) if base_prefix else "\n".join(feedback_parts)

    async def _finalize_quiz_grade(
        self,
        quiz_item: dict,
        mod_num: int,
        quiz_num: str,
        min_grade: float,
        attempt_num: int,
        asked_questions: list,
        selections: list,
        prior_wrong_attempts: list,
    ) -> bool:
        """Read grade on current results tab, save result, update dashboard, and log wrong answers on fail."""
        grade_info = await self.moodle.extract_grade()
        grade = grade_info.get("grade_percentage")

        if grade is None:
            await asyncio.sleep(2.5)
            grade_info = await self.moodle.extract_grade()
            grade = grade_info.get("grade_percentage")

        if grade is None:
            self.dashboard.log_error(f"Quiz {quiz_num}: grade unread — counting as FAILED")
            self.dashboard.quiz_completed(passed=False)
            return False

        marks = grade_info.get("marks") or "N/A"
        passed = grade >= min_grade
        call_with_optional_kwargs(
            self.memory.save_quiz_result,
            mod_num, quiz_num, grade, marks, attempt_num,
            pass_threshold=min_grade,
        )
        self.dashboard.quiz_completed(passed=passed)

        if passed:
            self.dashboard.log_success(f"Quiz {quiz_num} PASSED ({grade}%)")
            return True

        prior_wrong_attempts.append({
            "grade": grade,
            "marks": marks,
            "selections": list(selections),
        })
        self.dashboard.log_warning(f"Quiz {quiz_num} scored {grade}% < {min_grade}% — retrying...")
        if asked_questions:
            self.memory.invalidate_cached_answers(asked_questions)
        return False

    async def _run_staged_quiz_batch_tabs(
        self,
        tab_sessions: list,
        mod_num: int,
        prior_wrong_map: dict,
        idx_by_id: dict,
        total: int,
    ):
        """
        Execute Stages 3 -> 4 -> 5 -> 6 across already-started quiz tabs (Tab 2..M):
        Stage 3: Scrape all tabs + ask Gemini tab-wise
        Stage 4: Mark answers tab-wise + post-mark SS verification + Finish attempt
        Stage 5: Check summary + submit all tabs at once
        Stage 6: Receive grade in all tabs and close in reverse order (Ctrl+W)
        """
        min_grade = self.config.get("quiz.min_pass_grade", 50)
        base_prefix = await self._prepare_gemini_context(mod_num, start_fresh=True)

        # Stage 3: Scrape & query Gemini tab-wise while all attempt tabs load concurrently
        self.dashboard.set_status("SCRAPING QUIZZES", "🔍")
        await self.dashboard.update()
        for sess in tab_sessions:
            if not getattr(self, "_running", True):
                break
            await self._wait_if_paused()
            item = sess["item"]
            qnum = str(item.get("quiz_number") or "?")
            q_idx = idx_by_id.get(id(item), 0)
            prev_wrong = prior_wrong_map.get(id(item), [])
            sess["allow_cache"] = len(prev_wrong) == 0
            sess["prefix"] = self._build_retry_feedback_prefix(base_prefix, prev_wrong)

            await self.moodle.browser.switch_to_tab(sess["tab"])
            await self.moodle.browser.wait_for_page_load(
                min_wait=0.8,
                max_spinner_timeout=240.0,
                http_spinner_timeout=300.0,
                reload_after=120.0,
                label=f"quiz {qnum} attempt",
            )
            if sess.get("needs_start"):
                if not await self.moodle.click_attempt_quiz(wait_for_load=True):
                    sess["failed"] = True
                    continue

            self.dashboard.set_quiz(f"🔍 {qnum} {item.get('text', '')[:26]}", q_idx + 1, total)
            await self.dashboard.update()
            sess["scraped"] = await self.quiz_solver.scrape_and_query_tab(
                quiz_num=qnum,
                allow_cache=sess["allow_cache"],
                cross_verify=False,
                screenshot_only_prompt_prefix=sess["prefix"],
            )

        # Stage 4: Mark answers tab-wise + post-mark SS verify + Finish attempt
        self.dashboard.set_status("MARKING QUIZZES", "✍️")
        await self.dashboard.update()
        for sess in tab_sessions:
            if not getattr(self, "_running", True):
                break
            if sess.get("failed"):
                continue
            await self._wait_if_paused()
            item = sess["item"]
            qnum = str(item.get("quiz_number") or "?")
            q_idx = idx_by_id.get(id(item), 0)
            await self.moodle.browser.switch_to_tab(sess["tab"])
            self.dashboard.set_quiz(f"✍️ {qnum} {item.get('text', '')[:26]}", q_idx + 1, total)
            await self.dashboard.update()
            ok_fin, asked_qs = await self.quiz_solver.mark_tab_and_finish(
                quiz_num=qnum,
                scraped=sess.get("scraped"),
                allow_cache=sess["allow_cache"],
                cross_verify=False,
                screenshot_only_prompt_prefix=sess["prefix"],
            )
            sess["asked"] = asked_qs
            sess["selections"] = list(getattr(self.quiz_solver, "last_selections", []))
            self._total_questions += len(asked_qs)
            if not ok_fin:
                sess["failed"] = True

        # Stage 5: Submit all quizzes at once across tabs (repairing any unanswered summary first)
        self.dashboard.set_status("SUBMITTING ALL", "📤")
        await self.dashboard.update()
        for sess in tab_sessions:
            if not getattr(self, "_running", True):
                break
            if sess.get("failed"):
                continue
            await self._wait_if_paused()
            qnum = str(sess["item"].get("quiz_number") or "?")
            await self.moodle.browser.switch_to_tab(sess["tab"])
            await self._submit_quiz_flow(qnum, sess["prefix"], wait_for_result=False)

        # Stage 6: Collect grades across all tabs and close in reverse order so tab numbers stay valid
        self.dashboard.set_status("COLLECTING GRADES", "🎓")
        await self.dashboard.update()
        for sess in reversed(tab_sessions):
            await self._wait_if_paused()
            item = sess["item"]
            qnum = str(item.get("quiz_number") or "?")
            await self.moodle.browser.switch_to_tab(sess["tab"])
            if not sess.get("failed") and getattr(self, "_running", True):
                await self.moodle.browser.wait_for_page_load(
                    min_wait=1.0,
                    max_spinner_timeout=240.0,
                    http_spinner_timeout=300.0,
                    reload_after=120.0,
                    label=f"grade {qnum}",
                )
                prev_wrong = prior_wrong_map.setdefault(id(item), [])
                sess["passed"] = await self._finalize_quiz_grade(
                    item,
                    mod_num,
                    qnum,
                    min_grade,
                    len(prev_wrong) + 1,
                    sess.get("asked") or [],
                    sess.get("selections") or [],
                    prev_wrong,
                )
            await self.moodle.browser.close_current_tab()
            sess["closed"] = True

        await self.moodle.browser.switch_to_tab(1)

    async def _solve_single_quiz(
        self,
        quiz_item: dict,
        mod_num: int,
        max_reattempts_override: Optional[int] = None,
        initial_wrong_attempts: Optional[list] = None,
    ) -> bool:
        quiz_num = str(quiz_item.get("quiz_number") or "?")
        max_reattempts = (
            max_reattempts_override
            if max_reattempts_override is not None
            else self.config.get("quiz.max_reattempts", 3)
        )
        min_grade = self.config.get("quiz.min_pass_grade", 50)
        prior_wrong_attempts: List[dict] = list(initial_wrong_attempts or [])

        for attempt in range(max_reattempts + 1):
            prompt_prefix = await self._prepare_gemini_context(mod_num)
            prompt_prefix = self._build_retry_feedback_prefix(prompt_prefix, prior_wrong_attempts)

            if not await self.moodle.click_attempt_quiz():
                logger.warning(f"No Attempt button visible for quiz {quiz_num}")
                return False

            _, asked_questions = await self.quiz_solver.solve_quiz_pages(
                quiz_num=quiz_num,
                allow_cache=(attempt == 0 and not prior_wrong_attempts),
                cross_verify=False,
                screenshot_only_prompt_prefix=prompt_prefix,
            )
            self._total_questions += len(asked_questions)

            await self._submit_quiz_flow(quiz_num, prompt_prefix)
            passed = await self._finalize_quiz_grade(
                quiz_item,
                mod_num,
                quiz_num,
                min_grade,
                attempt + 1 + len(initial_wrong_attempts or []),
                asked_questions,
                list(getattr(self.quiz_solver, "last_selections", [])),
                prior_wrong_attempts,
            )
            if passed:
                return True

        return False

    async def _submit_quiz_flow(
        self, quiz_num: str, prompt_prefix: str = "", wait_for_result: bool = True
    ):
        """
        3-phase submission on summary page + confirmation modal.
        Never force-submits after an unanswered-question warning without first returning
        to the attempt and answering the skipped question(s).
        """
        max_repair_cycles = 2
        repair_count = 0
        for _ in range(6):
            if not await self.moodle.is_summary_page():
                await asyncio.sleep(1.0)
                continue

            summary = await self.moodle.check_summary_page()
            if not summary["all_answered"] and repair_count < max_repair_cycles:
                repair_count += 1
                self.dashboard.log_warning(
                    f"Quiz {quiz_num}: unanswered Q{summary['unanswered_numbers']} — returning to complete..."
                )
                if await self.moodle.click_return_to_attempt():
                    await self.quiz_solver.solve_quiz_pages(
                        quiz_num=quiz_num,
                        allow_cache=True,
                        screenshot_only_prompt_prefix=prompt_prefix,
                    )
                    continue

            if await self.moodle.click_submit_all():
                res = (
                    await self.moodle.handle_confirmation_modal(force_submit=False)
                    if wait_for_result
                    else await self.moodle.handle_confirmation_modal(force_submit=False, wait_for_result=False)
                )
                if res == "submitted":
                    return
                if res == "warning":
                    if repair_count < max_repair_cycles:
                        repair_count += 1
                        self.dashboard.log_warning(
                            f"Quiz {quiz_num}: unanswered prompt cancelled — returning to answer..."
                        )
                        if await self.moodle.click_return_to_attempt():
                            await self.quiz_solver.solve_quiz_pages(
                                quiz_num=quiz_num,
                                allow_cache=True,
                                screenshot_only_prompt_prefix=prompt_prefix,
                            )
                            continue
                    # Final fallback only after repair attempts were already tried
                    if await self.moodle.click_submit_all():
                        if wait_for_result:
                            await self.moodle.handle_confirmation_modal(force_submit=True)
                        else:
                            await self.moodle.handle_confirmation_modal(
                                force_submit=True, wait_for_result=False
                            )
                    return

    # ─── Assessment Flow (Permission + Dual Verification) ───

    async def _run_assessments(self, assessments: list, mod_num: int):
        self.dashboard.set_status("ASSESSMENT READY", "🎯")
        await self.dashboard.update()

        await self.dashboard.stop()
        console.print(f"\n[bold yellow]🎯 ASSESSMENT — Module {mod_num}[/]")
        console.print(f"  Content accumulated: [cyan]{len(self._accumulated_content):,}[/] chars")
        if hasattr(self.dashboard, "request_assessment_permission"):
            choice = await self.dashboard.request_assessment_permission()
        elif getattr(self.dashboard, "non_interactive", False):
            self.dashboard.log_info("Non-interactive run: auto-proceeding with assessment")
            choice = "proceed"
        else:
            choice = Prompt.ask("[bold bright_yellow]Assessment[/]", choices=["proceed", "skip"], default="proceed")
        await self.dashboard.start()
        if choice.lower() == "skip":
            self.dashboard.log_info("Assessment skipped by user")
            return

        # Reuse Pro/Extended Thinking selectors from AssessmentHandler on Gemini tab
        assess_helper = AssessmentHandler(self.config, self.moodle.content_cleaner)
        gemini_page = await self.browser.get_gemini_page()

        for item in assessments:
            if not await self.moodle.open_item(item, mod_num):
                continue

            # Prime Gemini Pro + Extended Thinking + module content file
            await self.gemini.start_new_chat(gemini_page)
            await assess_helper._select_pro_model(gemini_page)
            await assess_helper._enable_extended_thinking(gemini_page)
            prompt_prefix = await self._prepare_gemini_context(mod_num, start_fresh=False)

            for attempt in range(2):  # Max 2 attempts, reserve 1 for manual
                if not await self.moodle.click_attempt_quiz():
                    break
                await self.quiz_solver.solve_quiz_pages(
                    quiz_num=f"assess_m{mod_num}_a{attempt+1}",
                    allow_cache=False,
                    cross_verify=True,
                    screenshot_only_prompt_prefix=prompt_prefix,
                )
                await self._submit_quiz_flow(f"assess_m{mod_num}", prompt_prefix)
                grade_info = await self.moodle.extract_grade()
                if grade_info.get("passed"):
                    self.dashboard.log_success(f"Assessment passed: {grade_info.get('grade_percentage')}%")
                    break

    def _finish_summary(self):
        elapsed = time.time() - self._start_time
        self.dashboard.set_status("COMPLETED", "✅")
        self.dashboard.log_success(
            f"All done in {elapsed:.0f}s! {self._total_quizzes} quizzes, "
            f"{self._total_content} content items, {self._total_questions} questions."
        )
        self.activity.log_run_complete(
            self._total_quizzes, self._total_questions, self.dashboard.error_count, elapsed
        )

    def stop(self):
        self._running = False
