"""
═══════════════════════════════════════════════════════════════
  orchestrator.py — Main State Machine (The Brain) v2
  Two-Mode System:
    Mode 1 (Sequential): topic→quiz→topic→quiz→...→assessment→feedback
    Mode 2 (Selective):  explore→user picks items→process selected

  Core task execution is unchanged — only the flow/orchestration
  is redesigned. Content accumulates progressively so each quiz
  gets more context than the previous one.
═══════════════════════════════════════════════════════════════
"""

import logging
import time

from rich.console import Console
from rich.prompt import Prompt
from rich.table import Table
from rich import box

from src.utils import (
    Config, QuizQuestion, take_screenshot, human_delay,
    call_with_optional_kwargs,
)
from src.browser_manager import BrowserManager
from src.memory_manager import MemoryManager
from src.dashboard import Dashboard
from src.captcha_handler import CaptchaHandler
from src.explorer import Explorer
from src.navigator import Navigator
from src.quiz_scraper import QuizScraper
from src.gemini_helper import GeminiHelper
from src.answer_matcher import AnswerMatcher
from src.submission_handler import SubmissionHandler
from src.auto_login import AutoLogin
from src.activity_logger import ActivityLogger
from src.course_finder import CourseFinder
from src.content_scraper import ContentScraper
from src.assessment_handler import AssessmentHandler

logger = logging.getLogger("quiz_solver")
console = Console()


class Orchestrator:
    """
    The main state machine that drives the quiz-solving automation.

    Two modes:
      Mode 1 (Sequential): Process an entire module in order.
        topic→scrape content→quiz (with accumulated content)→...→assessment→feedback
      Mode 2 (Selective): Explore a module, let user pick specific items.

    Error Recovery:
        - Login page detected → auto-fill credentials → continue
        - Gemini failure → retry with backoff → skip question if persistent
        - CAPTCHA detected → pause → alert user → auto-resume
    """

    def __init__(
        self,
        config: Config,
        browser_manager: BrowserManager,
        memory: MemoryManager,
        dashboard: Dashboard,
    ):
        self.config = config
        self.browser = browser_manager
        self.memory = memory
        self.dashboard = dashboard

        # Initialize components
        self.captcha = CaptchaHandler(config, dashboard)
        self.course_finder = CourseFinder(config)
        self.explorer = Explorer(config, memory)
        self.navigator = Navigator(config, memory, self.explorer)
        self.scraper = QuizScraper(config)
        self.gemini = GeminiHelper(config)
        self.matcher = AnswerMatcher(config)
        self.submitter = SubmissionHandler(config)
        self.auto_login = AutoLogin(config)
        self.activity = ActivityLogger()
        self.content_scraper = ContentScraper()
        self.assessment = AssessmentHandler(config, self.content_scraper)

        # Run configuration
        self._course_url: str = ""
        self._target_modules: list = []
        self._include_assessment: bool = False

        # State
        self._running = False
        self._total_questions_answered = 0
        self._total_quizzes_completed = 0
        self._total_content_completed = 0
        self._run_start_time: float = 0

        # Accumulated content (grows with each topic visited)
        self._accumulated_content: str = ""
        self._topics_scraped: int = 0

    # ═══════════════════════════════════════════════════════════
    #  SHARED STARTUP (browsers + login + course finding)
    # ═══════════════════════════════════════════════════════════

    async def _startup(self, course_code: str, target_modules: list) -> bool:
        """
        Common startup sequence for both modes:
        1. Launch browsers
        2. Login to quiz platform + find course
        3. Login to Gemini
        4. Start CAPTCHA monitor
        Returns True if startup succeeded.
        """
        self._target_modules = target_modules
        self._running = True
        self._run_start_time = time.time()
        self._total_questions_answered = 0
        self._total_quizzes_completed = 0
        self._total_content_completed = 0
        self._accumulated_content = ""
        self._topics_scraped = 0

        # Clean up old context files from previous runs
        self.gemini.cleanup_context_files()

        self.memory.site_map = {}

        self.activity.log_info("START", "Quiz Solver v2 starting",
            f"Course: {course_code}\n"
            f"Modules: {target_modules}")

        # ── Step 1: Launch browsers ──
        self.dashboard.set_status("LAUNCHING BROWSERS", "🚀")
        await self.dashboard.update()
        self.activity.log_info("BROWSER", "Launching dual browser contexts...")

        await self.browser.launch()
        self.activity.log_success("BROWSER", "Both browser contexts launched")

        # ── Step 2: Navigate to dashboard + login + find course ──
        self.dashboard.set_status("FINDING COURSE", "🔍")
        from src.course_finder import DASHBOARD_URL

        self.dashboard.log_info(f"Finding course: {course_code}")
        await self.dashboard.update()
        self.activity.log_info("COURSE", f"Looking for course code: {course_code}")

        await self.browser.navigate_quiz(DASHBOARD_URL)
        quiz_page = await self.browser.get_quiz_page()

        # Auto-login if needed
        logged_in = await self.auto_login.ensure_logged_in(
            quiz_page, "quiz", target_url=DASHBOARD_URL
        )
        if not logged_in:
            self.activity.log_error("LOGIN",
                "Quiz auto-login FAILED. Please check credentials.yaml",
                f"URL: {quiz_page.url}")
            self.dashboard.log_error("Login failed! Check config/credentials.yaml.")
            self.dashboard.set_status("LOGIN FAILED", "❌")
            await self.dashboard.update()
            return False
        else:
            self.activity.log_login("quiz", True, quiz_page.url)
            self.dashboard.log_success("Quiz account: logged in ✓")

        # Find the course by code
        quiz_page = await self.browser.get_quiz_page()
        found_url = await self.course_finder.find_course(quiz_page, course_code)

        if not found_url:
            self.activity.log_error("COURSE",
                f"Course '{course_code}' not found on dashboard!")
            self.dashboard.log_error(f"Course '{course_code}' not found!")
            self.dashboard.set_status("COURSE NOT FOUND", "❌")
            await self.dashboard.update()
            return False

        self._course_url = found_url
        self.activity.log_success("COURSE",
            f"Found course: {course_code}", f"URL: {found_url}")
        self.dashboard.log_success(f"Course found: {course_code} ✓")

        # ── Step 3: Navigate to Gemini + handle login ──
        self.dashboard.log_info("Opening Gemini...")
        self.activity.log_info("BROWSER", "Navigating to Gemini...")

        gemini_page = await self.browser.get_gemini_page()

        # First launch: go directly to Google sign-in page
        # (with Gemini as redirect — after login, lands on Gemini logged in)
        # Check if we have a saved Google session by navigating to Gemini first
        await self.browser.navigate_gemini()
        await human_delay(2.0, 0.5)

        # Check if NOT logged in (Sign in button visible)
        needs_login = await self.auto_login.is_login_page(gemini_page, "gemini")

        if needs_login:
            self.dashboard.log_info("Gemini: signing in to Google...")
            self.activity.log_info("LOGIN", "Gemini not logged in — navigating to Google sign-in")

            # Navigate directly to Google login with Gemini as redirect
            google_login_url = (
                "https://accounts.google.com/v3/signin/identifier"
                "?continue=https://gemini.google.com/signin"
                "?continue%3Dhttps://gemini.google.com/app"
                "&followup=https://gemini.google.com/signin"
                "?continue%3Dhttps://gemini.google.com/app"
                "&passive=1209600"
                "&flowName=GlifWebSignIn&flowEntry=ServiceLogin"
            )
            await gemini_page.goto(google_login_url, wait_until="domcontentloaded", timeout=15000)
            await human_delay(2.0, 0.5)

            # Now perform the Google login (email + password)
            success = await self.auto_login.perform_login(gemini_page, "gemini")

            if not success:
                self.activity.log_warning("LOGIN",
                    "Gemini auto-login failed. Will try to proceed anyway.")
                self.dashboard.log_warning("Gemini login failed — using free mode")
            else:
                # Wait for redirect back to Gemini after login
                try:
                    await gemini_page.wait_for_url("**/gemini.google.com/**", timeout=15000)
                except Exception:
                    pass
                await human_delay(2.0, 0.5)
                self.activity.log_login("gemini", True)
                self.dashboard.log_success("Gemini account: logged in ✓")
        else:
            self.activity.log_login("gemini", True)
            self.dashboard.log_success("Gemini account: logged in ✓")

        # Verify Gemini is ready
        if not await self.gemini.is_gemini_ready(gemini_page):
            self.activity.log_warning("GEMINI",
                "Gemini input not found after login",
                f"URL: {gemini_page.url}")
            self.dashboard.log_warning("Gemini input not found — may need to check login")

        # ── Step 4: Start CAPTCHA monitor ──
        quiz_page = await self.browser.get_quiz_page()
        self.captcha.start(quiz_page)
        self.activity.log_info("CAPTCHA", "CAPTCHA monitor started")

        return True

    async def _shutdown(self):
        """Common shutdown sequence."""
        self._running = False
        self.captcha.stop()
        self.memory.save_all()

        stats = self.memory.get_stats()
        stats["quizzes_passed"] = self.dashboard.quizzes_passed
        stats["quizzes_failed"] = self.dashboard.quizzes_failed
        Dashboard.print_summary(stats)

        await self.browser.close()
        self.activity.log_info("BROWSER", "All browser contexts closed")

    # ═══════════════════════════════════════════════════════════
    #  MODE 1: SEQUENTIAL MODULE PROCESSING
    # ═══════════════════════════════════════════════════════════

    async def run_sequential(
        self,
        course_code: str,
        target_modules: list,
        include_assessment: bool = False,
    ):
        """
        Mode 1: Process module(s) sequentially.

        Flow per module:
          1. Explore module → get ordered items
          2. For each topic-quiz pair:
             a. Navigate to topic → scrape content → accumulate
             b. Navigate to quiz → solve using accumulated content
          3. Assessment → ask user permission → solve with ALL content
          4. Feedback → auto-fill
        """
        self._include_assessment = include_assessment

        self.activity.log_info("MODE", "Running in SEQUENTIAL mode",
            f"Modules: {target_modules}\nAssessment: {include_assessment}")

        try:
            # ── Startup ──
            started = await self._startup(course_code, target_modules)
            if not started:
                return

            # ── Step 5: Explore ──
            self.dashboard.set_status("EXPLORING", "🔍")
            self.dashboard.log_info("Starting exploration phase...")
            await self.dashboard.update()

            quiz_page = await self.browser.get_quiz_page()
            await self._ensure_quiz_logged_in(quiz_page)

            site_map = await self.explorer.explore(
                quiz_page,
                target_modules=target_modules,
            )

            # Log exploration results
            for module_key, module_data in site_map.items():
                items = module_data.get("items", [])
                quiz_count = sum(1 for i in items if i.get("item_type") == "quiz")
                self.activity.log_exploration(
                    int(module_key.replace("module_", "")),
                    len(items), quiz_count
                )

            # ── Step 6: Process each module sequentially ──
            for module_num in target_modules:
                if not self._running:
                    break

                module_key = f"module_{module_num}"
                module_data = self.memory.get_site_map(module_key)

                if not module_data:
                    self.dashboard.log_warning(f"No data found for module {module_num}")
                    continue

                items = module_data.get("items", [])
                module_name = module_data.get("module_name", f"Module {module_num}")

                self.dashboard.set_module(f"Module {module_num} — {module_name[:25]}")
                self.dashboard.log_info(f"Processing Module {module_num}: {module_name}")
                await self.dashboard.update()

                # Reset content accumulation for each module
                self._accumulated_content = ""
                self._topics_scraped = 0

                # Clear previous content file for fresh accumulation
                self.content_scraper.clear_module_content(module_num)

                # Build the ordered sequential list
                ordered = self._build_sequential_list(items)

                total_items = len(ordered)

                self.activity.log_info("QUEUE",
                    f"Module {module_num}: {total_items} items to process",
                    f"Items: {[(i['item_type'], i.get('quiz_number','?')) for i in ordered]}")

                self.dashboard.log_info(f"Queue: {total_items} items (topics + quizzes)")

                # Process each item in order
                for idx, item in enumerate(ordered):
                    if not self._running:
                        break

                    await self.captcha.wait_if_paused()

                    item_type = item.get("item_type", "unknown")
                    item_num = item.get("quiz_number", "?")
                    item_text = item.get("text", "Unknown")
                    item_url = item.get("url") or ""

                    progress = f"[{idx+1}/{total_items}]"

                    # Navigate to the item
                    quiz_page = await self.browser.get_quiz_page()
                    await self._ensure_quiz_logged_in(quiz_page)

                    if item_url:
                        try:
                            await quiz_page.goto(
                                item_url,
                                wait_until="domcontentloaded",
                                timeout=20000,
                            )
                            await human_delay(2.0, 0.5)
                        except Exception as e:
                            logger.warning(f"Navigation error for {item_num}: {e}")
                            self.dashboard.log_error(f"{progress} Failed to navigate to {item_num}")
                            continue

                    quiz_page = await self.browser.get_quiz_page()
                    await self._ensure_quiz_logged_in(quiz_page)
                    self.captcha.update_page(quiz_page)

                    if item_type == "topic":
                        # ── Process topic: scrape content + mark done ──
                        self.dashboard.set_status("CONTENT", "📖")
                        self.dashboard.set_quiz(
                            f"📖 {item_num} {item_text[:30]}",
                            idx + 1, total_items,
                        )
                        await self.dashboard.update()

                        self.activity.log_info("TOPIC", f"{progress} Visiting topic {item_num}: {item_text[:50]}")

                        # Scrape content and accumulate
                        await self._scrape_and_accumulate(
                            quiz_page, item_num, item_text, module_num
                        )

                        # Mark as done
                        success = await self._process_content_item(quiz_page, item)

                        if success:
                            self._total_content_completed += 1
                            self.dashboard.log_success(
                                f"{progress} Topic {item_num} done ✓ "
                                f"(content: {len(self._accumulated_content):,} chars)"
                            )
                        else:
                            self.dashboard.log_warning(f"{progress} Topic {item_num} — could not mark done")

                    elif item_type == "quiz":
                        # ── Process quiz: solve using accumulated content ──
                        self.dashboard.set_status("SOLVING", "▶")
                        self.dashboard.set_quiz(
                            f"📝 {item_num} {item_text[:30]}",
                            idx + 1, total_items,
                        )
                        await self.dashboard.update()

                        self.activity.log_info("QUIZ",
                            f"{progress} Solving quiz {item_num} "
                            f"(using {self._topics_scraped} topics of context)")

                        success = await self._process_single_quiz(quiz_page, item)

                        if success:
                            self._total_quizzes_completed += 1
                            self.dashboard.log_success(
                                f"{progress} Quiz {item_num} completed!"
                            )
                        else:
                            self.dashboard.log_error(f"{progress} Quiz {item_num} failed")

                    elif item_type == "feedback":
                        # ── Process feedback form ──
                        self.dashboard.set_status("FEEDBACK", "📋")
                        self.dashboard.set_quiz(
                            f"📋 {item_text[:35]}",
                            idx + 1, total_items,
                        )
                        await self.dashboard.update()

                        success = await self._process_feedback_form(quiz_page, item)

                        if success:
                            self._total_content_completed += 1
                            self.dashboard.log_success(f"{progress} Feedback form completed!")
                        else:
                            self.dashboard.log_warning(f"{progress} Feedback form — could not complete")

                    await self.dashboard.update()

                # ── Assessment (if enabled) ──
                if include_assessment and self._running:
                    await self._process_assessment_with_permission(module_num)

            # ── Done ──
            elapsed = time.time() - self._run_start_time
            self.dashboard.set_status("COMPLETED", "✅")
            self.dashboard.log_success(
                f"All done! {self._total_quizzes_completed} quizzes, "
                f"{self._total_content_completed} content items, "
                f"{self._total_questions_answered} questions answered."
            )
            await self.dashboard.update()

            self.activity.log_run_complete(
                self._total_quizzes_completed,
                self._total_questions_answered,
                self.dashboard.error_count,
                elapsed
            )

        except KeyboardInterrupt:
            logger.info("Interrupted by user (Ctrl+C)")
            self.dashboard.set_status("INTERRUPTED", "⛔")
            self.dashboard.log_warning("Interrupted by user")

        except Exception as e:
            logger.error(f"Orchestrator error: {e}", exc_info=True)
            self.dashboard.set_status("ERROR", "❌")
            self.dashboard.log_error(f"Critical error: {e}")
            self.memory.log_error("orchestrator_crash", str(e))
            self.activity.log_critical("SYSTEM", f"CRITICAL ERROR: {e}")

        finally:
            await self._shutdown()

    # ═══════════════════════════════════════════════════════════
    #  MODE 2: SELECTIVE PROCESSING
    # ═══════════════════════════════════════════════════════════

    async def run_selective(
        self,
        course_code: str,
        target_modules: list,
        include_assessment: bool = True,
    ):
        """
        Mode 2: Explore module, display items, let user select.
        """
        self.activity.log_info("MODE", "Running in SELECTIVE mode",
            f"Modules: {target_modules}")

        try:
            # ── Startup ──
            started = await self._startup(course_code, target_modules)
            if not started:
                return

            # ── Step 5: Explore ──
            self.dashboard.set_status("EXPLORING", "🔍")
            self.dashboard.log_info("Starting exploration phase...")
            await self.dashboard.update()

            quiz_page = await self.browser.get_quiz_page()
            await self._ensure_quiz_logged_in(quiz_page)

            await self.explorer.explore(
                quiz_page,
                target_modules=target_modules,
            )

            # ── Step 6: Display items and let user select ──
            for module_num in target_modules:
                if not self._running:
                    break

                module_key = f"module_{module_num}"
                module_data = self.memory.get_site_map(module_key)

                if not module_data:
                    console.print(f"[red]No data found for module {module_num}[/]")
                    continue

                items = module_data.get("items", [])
                module_name = module_data.get("module_name", f"Module {module_num}")

                # Display items for user selection (or auto-select all when running headless/non-interactively)
                if getattr(self.dashboard, "non_interactive", False):
                    self.dashboard.log_info(
                        f"Non-interactive run: selecting all {len(items)} item(s) in Module {module_num}"
                    )
                    selectable_items = (
                        list(items)
                        if include_assessment
                        else [i for i in items if i.get("item_type") != "assessment"]
                    )
                    selected_indices = list(range(len(selectable_items)))
                else:
                    console.print()
                    console.print(f"[bold bright_cyan]Module {module_num}: {module_name}[/]")
                    console.print()

                    type_emojis = {
                        "topic": "📖", "quiz": "📝",
                        "assessment": "🎯", "feedback": "📋",
                    }
                    type_colors = {
                        "topic": "blue", "quiz": "green",
                        "assessment": "yellow", "feedback": "magenta",
                    }

                    table = Table(box=box.SIMPLE_HEAVY, show_header=True)
                    table.add_column("#", style="dim", width=4)
                    table.add_column("Type", width=6)
                    table.add_column("Number", width=10)
                    table.add_column("Name", min_width=30)

                    selectable_items = []
                    for i, item in enumerate(items):
                        itype = item.get("item_type", "unknown")
                        emoji = type_emojis.get(itype, "❓")
                        color = type_colors.get(itype, "white")
                        num = item.get("quiz_number", "-")
                        text = item.get("text", "Unknown")

                        table.add_row(
                            str(i + 1),
                            emoji,
                            f"[{color}]{num}[/]",
                            f"[{color}]{text[:55]}[/]",
                        )
                        selectable_items.append(item)

                    console.print(table)
                    console.print()

                    # Get user selection
                    selection_input = Prompt.ask(
                        "[bold cyan]Select items[/] "
                        "[dim](comma-separated numbers, range like 1-5, or 'all')[/]",
                        default="all"
                    )

                    # Parse selection
                    selected_indices = self._parse_selection(selection_input, len(selectable_items))

                if not selected_indices:
                    console.print("[yellow]No items selected. Skipping module.[/]")
                    continue

                selected_items = [selectable_items[i] for i in selected_indices]

                console.print(f"\n[green]Selected {len(selected_items)} item(s). Processing...[/]\n")

                # Reset content accumulation for this module
                self._accumulated_content = ""
                self._topics_scraped = 0
                self.content_scraper.clear_module_content(module_num)

                self.dashboard.set_module(f"Module {module_num} — {module_name[:25]}")
                total_sel = len(selected_items)

                # Process selected items
                for idx, item in enumerate(selected_items):
                    if not self._running:
                        break

                    await self.captcha.wait_if_paused()

                    item_type = item.get("item_type", "unknown")
                    item_num = item.get("quiz_number", "?")
                    item_text = item.get("text", "Unknown")
                    item_url = item.get("url") or ""

                    progress = f"[{idx+1}/{total_sel}]"

                    # Navigate
                    quiz_page = await self.browser.get_quiz_page()
                    await self._ensure_quiz_logged_in(quiz_page)

                    if item_url:
                        try:
                            await quiz_page.goto(
                                item_url,
                                wait_until="domcontentloaded",
                                timeout=20000,
                            )
                            await human_delay(2.0, 0.5)
                        except Exception as e:
                            logger.warning(f"Navigation error for {item_num}: {e}")
                            continue

                    quiz_page = await self.browser.get_quiz_page()
                    await self._ensure_quiz_logged_in(quiz_page)
                    self.captcha.update_page(quiz_page)

                    if item_type == "topic":
                        self.dashboard.set_status("CONTENT", "📖")
                        self.dashboard.set_quiz(f"📖 {item_num}", idx+1, total_sel)
                        await self.dashboard.update()

                        await self._scrape_and_accumulate(quiz_page, item_num, item_text, module_num)
                        success = await self._process_content_item(quiz_page, item)

                        if success:
                            self._total_content_completed += 1
                            self.dashboard.log_success(f"{progress} Topic {item_num} done ✓")

                    elif item_type == "quiz":
                        self.dashboard.set_status("SOLVING", "▶")
                        self.dashboard.set_quiz(f"📝 {item_num}", idx+1, total_sel)
                        await self.dashboard.update()

                        success = await self._process_single_quiz(quiz_page, item)

                        if success:
                            self._total_quizzes_completed += 1
                            self.dashboard.log_success(f"{progress} Quiz {item_num} completed!")
                        else:
                            self.dashboard.log_error(f"{progress} Quiz {item_num} failed")

                    elif item_type == "assessment":
                        self.dashboard.set_status("ASSESSMENT", "🎯")
                        self.dashboard.set_quiz(f"🎯 {item_text[:35]}", idx+1, total_sel)
                        await self.dashboard.update()

                        await self._process_assessment_with_permission(module_num)

                    elif item_type == "feedback":
                        self.dashboard.set_status("FEEDBACK", "📋")
                        self.dashboard.set_quiz(f"📋 {item_text[:35]}", idx+1, total_sel)
                        await self.dashboard.update()

                        success = await self._process_feedback_form(quiz_page, item)

                        if success:
                            self._total_content_completed += 1
                            self.dashboard.log_success(f"{progress} Feedback completed!")

                    await self.dashboard.update()

            # ── Done ──
            elapsed = time.time() - self._run_start_time
            self.dashboard.set_status("COMPLETED", "✅")
            self.dashboard.log_success(
                f"All done! {self._total_quizzes_completed} quizzes, "
                f"{self._total_content_completed} content items."
            )
            await self.dashboard.update()

            self.activity.log_run_complete(
                self._total_quizzes_completed,
                self._total_questions_answered,
                self.dashboard.error_count,
                elapsed
            )

        except KeyboardInterrupt:
            logger.info("Interrupted by user (Ctrl+C)")
            self.dashboard.set_status("INTERRUPTED", "⛔")

        except Exception as e:
            logger.error(f"Orchestrator error: {e}", exc_info=True)
            self.dashboard.set_status("ERROR", "❌")
            self.dashboard.log_error(f"Critical error: {e}")
            self.memory.log_error("orchestrator_crash", str(e))
            self.activity.log_critical("SYSTEM", f"CRITICAL ERROR: {e}")

        finally:
            await self._shutdown()

    # ═══════════════════════════════════════════════════════════
    #  HELPERS: Sequential List Building
    # ═══════════════════════════════════════════════════════════

    def _build_sequential_list(self, items: list) -> list:
        """
        Build the ordered sequential processing list from explored items.

        Order: topics and quizzes sorted by quiz_number (1.1.1, 1.1.2, ...),
        with topic before its matching quiz. Assessment and feedback come last.

        Ignores completion status — always includes everything.
        """
        def sort_key(item):
            num = item.get("quiz_number", "99.99.99")
            try:
                return tuple(int(p) for p in str(num).split("."))
            except (ValueError, AttributeError):
                return (99, 99, 99)

        # Interleave topics and quizzes cleanly by numeric quiz_number order
        # so unmatched quizzes stay in place instead of trailing at the end.
        feedbacks = []
        indexed_work = []
        for idx, item in enumerate(items):
            itype = item.get("item_type", "unknown")
            if itype == "feedback":
                feedbacks.append(item)
            elif itype in ("topic", "quiz"):
                type_rank = 0 if itype == "topic" else 1
                indexed_work.append((sort_key(item), type_rank, idx, item))

        indexed_work.sort(key=lambda row: (row[0], row[1], row[2]))
        ordered = [row[3] for row in indexed_work]

        # Assessment and feedback come last (assessments handled separately)
        ordered.extend(feedbacks)

        return ordered

    @staticmethod
    def _parse_selection(input_str: str, max_count: int) -> list:
        """Parse user selection like '1,3,5-8,all' into 0-based indices."""
        input_str = input_str.strip().lower()

        if input_str == "all":
            return list(range(max_count))

        indices = set()
        for part in input_str.split(","):
            part = part.strip()
            if "-" in part:
                try:
                    start, end = part.split("-", 1)
                    s = int(start.strip()) - 1
                    e = int(end.strip()) - 1
                    for i in range(max(0, s), min(max_count, e + 1)):
                        indices.add(i)
                except ValueError:
                    continue
            else:
                try:
                    idx = int(part) - 1
                    if 0 <= idx < max_count:
                        indices.add(idx)
                except ValueError:
                    continue

        return sorted(indices)

    # ═══════════════════════════════════════════════════════════
    #  HELPERS: Content Accumulation
    # ═══════════════════════════════════════════════════════════

    async def _scrape_and_accumulate(self, page, item_num: str,
                                      item_text: str, module_num: int) -> str:
        """
        Scrape content from a topic page and add to accumulated content.
        Also saves to file via content_scraper.
        Returns the scraped text.
        """
        # Save to file (existing behavior)
        await self.content_scraper.scrape_and_save(
            page, item_num, item_text, module_num
        )

        # Also accumulate in memory for quiz context
        try:
            text = await self.content_scraper._extract_content_text(page)
            cleaned = self.content_scraper._clean_text(text)

            if cleaned and len(cleaned) > 20:
                self._accumulated_content += (
                    f"\n\n--- Topic {item_num}: {item_text} ---\n"
                    f"{cleaned}\n"
                )
                self._topics_scraped += 1
                logger.info(
                    f"Content accumulated: topic {item_num} "
                    f"({len(cleaned):,} chars, total: {len(self._accumulated_content):,} chars)"
                )
                return cleaned

        except Exception as e:
            logger.warning(f"Error accumulating content for {item_num}: {e}")

        return ""

    # ═══════════════════════════════════════════════════════════
    #  HELPERS: Assessment with User Permission
    # ═══════════════════════════════════════════════════════════

    async def _process_assessment_with_permission(self, module_num: int):
        """
        Process module assessment with explicit user permission.
        Pauses and asks user to type 'proceed' before starting.
        """
        module_key = f"module_{module_num}"
        module_data = self.memory.get_site_map(module_key)

        if not module_data:
            return

        items = module_data.get("items", [])
        assessments = [i for i in items if i.get("item_type") == "assessment"]

        if not assessments:
            self.dashboard.log_info(f"No assessments found in module {module_num}")
            return

        self.dashboard.set_status("ASSESSMENT READY", "🎯")
        self.dashboard.log_info(
            f"Assessment found! Content: {len(self._accumulated_content):,} chars "
            f"from {self._topics_scraped} topics"
        )
        await self.dashboard.update()

        # ── Ask user permission ──
        console.print()
        console.print(f"[bold yellow]{'═' * 60}[/]")
        console.print(f"[bold yellow]  🎯 ASSESSMENT — Module {module_num}[/]")
        console.print(f"[bold yellow]{'═' * 60}[/]")
        console.print(f"  Content accumulated: [cyan]{len(self._accumulated_content):,}[/] chars "
                       f"from [cyan]{self._topics_scraped}[/] topics")
        console.print()
        console.print("  [bold]Type 'proceed' to start the assessment,[/]")
        console.print("  [bold]or 'skip' to skip it.[/]")
        console.print()

        if hasattr(self.dashboard, "request_assessment_permission"):
            user_input = await self.dashboard.request_assessment_permission()
        else:
            user_input = Prompt.ask(
                "[bold bright_yellow]Assessment[/]",
                choices=["proceed", "skip"],
                default="proceed",
            )

        if user_input.lower() == "skip":
            self.dashboard.log_info("Assessment skipped by user")
            self.activity.log_info("ASSESS", "Assessment skipped by user")
            return

        # ── Run assessment ──
        self.dashboard.set_status("ASSESSMENT", "🎯")
        self.dashboard.log_info("Starting assessment...")
        await self.dashboard.update()

        for assessment in assessments:
            if not self._running:
                break

            assess_text = assessment.get("text", "Unknown Assessment")
            assess_url = assessment.get("url", "")

            self.activity.log_info("ASSESS",
                f"Starting assessment: {assess_text}",
                f"Module: {module_num}")

            self.dashboard.set_quiz(f"🎯 {assess_text[:40]}", 1, 1)
            await self.dashboard.update()

            # Navigate to assessment page
            quiz_page = await self.browser.get_quiz_page()

            if assess_url:
                try:
                    await quiz_page.goto(
                        assess_url, wait_until="domcontentloaded",
                        timeout=20000
                    )
                    await human_delay(2.0, 0.5)
                except Exception as e:
                    logger.error(f"Could not navigate to assessment: {e}")
                    continue

            # Get Gemini page
            gemini_page = await self.browser.get_gemini_page()

            # Attempt assessment (max 2 tries, preserve 1 for manual)
            for attempt in range(self.assessment.max_attempts):
                self.activity.log_info("ASSESS",
                    f"Assessment attempt {attempt + 1}/{self.assessment.max_attempts}")
                self.dashboard.log_info(
                    f"Assessment attempt {attempt + 1}/{self.assessment.max_attempts}"
                )

                success, grade = await self.assessment.attempt_assessment(
                    quiz_page, gemini_page, assessment, module_num
                )

                if grade is not None:
                    self.activity.log_info("ASSESS", f"Assessment grade: {grade}%")
                    self.dashboard.log_info(f"Assessment grade: {grade}%")

                    if grade >= 80:
                        self.dashboard.log_success(
                            f"Assessment scored {grade}%! "
                            f"Preserving remaining attempts."
                        )
                        self.activity.log_success("ASSESS",
                            f"Assessment passed with {grade}%")
                        break
                    elif attempt < self.assessment.max_attempts - 1:
                        self.dashboard.log_warning(f"Score {grade}% — retrying...")
                        if assess_url:
                            await quiz_page.goto(
                                assess_url,
                                wait_until="domcontentloaded",
                                timeout=20000
                            )
                            await human_delay(2.0, 0.5)
                    else:
                        self.dashboard.log_warning(
                            f"Assessment final score: {grade}% "
                            f"(1 manual attempt preserved)"
                        )
                else:
                    if success:
                        self.dashboard.log_info("Assessment submitted")
                        break
                    else:
                        self.dashboard.log_error("Assessment attempt failed")

    # ═══════════════════════════════════════════════════════════
    #  LOGIN HELPERS
    # ═══════════════════════════════════════════════════════════

    async def _ensure_quiz_logged_in(self, page):
        """Check if we're on a login page and auto-login if needed."""
        if await self.auto_login.is_login_page(page, "quiz"):
            self.activity.log_warning("LOGIN",
                "Session expired — auto-logging in again",
                f"Current URL: {page.url}")
            self.dashboard.log_warning("Session expired — re-logging in...")

            success = await self.auto_login.perform_login(page, "quiz")
            if success:
                self.activity.log_login("quiz", True, page.url)
                self.dashboard.log_success("Re-logged in successfully ✓")
                if self._course_url:
                    await page.goto(self._course_url,
                                    wait_until="domcontentloaded", timeout=20000)
                    await human_delay(1.5, 0.5)
            else:
                self.activity.log_login("quiz", False, page.url)
                self.dashboard.log_error("Re-login FAILED!")
                raise RuntimeError("Could not re-login to quiz platform")

    async def _ensure_gemini_logged_in(self, page):
        """Check Gemini login status and auto-login if needed."""
        if await self.auto_login.is_login_page(page, "gemini"):
            self.activity.log_warning("LOGIN",
                "Gemini session expired — auto-logging in",
                f"Current URL: {page.url}")
            success = await self.auto_login.perform_login(page, "gemini")
            if success:
                self.activity.log_login("gemini", True)
            else:
                self.activity.log_login("gemini", False)

    # ═══════════════════════════════════════════════════════════
    #  CONTENT ITEM PROCESSING
    # ═══════════════════════════════════════════════════════════

    async def _process_content_item(self, page, content_item: dict) -> bool:
        """
        Process a content/topic item:
        1. Page is already navigated to
        2. Wait for content to fully load
        3. Click 'Mark as done' button if present
        4. Return True if completed
        """
        item_num = content_item.get("quiz_number", "?")
        item_text = content_item.get("text", "Unknown")

        self.activity.log_info("CONTENT",
            f"Processing content item {item_num}",
            f"Name: {item_text}")

        try:
            await human_delay(2.0, 0.5)

            # Check if already marked as done
            already_done = await self._check_content_done(page)
            if already_done:
                self.activity.log_success("CONTENT",
                    f"Content {item_num} already completed ✓")
                return True

            # Try to click "Mark as done" button
            marked = await self._click_mark_as_done(page)
            if marked:
                self.activity.log_success("CONTENT",
                    f"Content {item_num} marked as done ✓")
                return True

            # Some content auto-completes just by opening
            await human_delay(2.0, 0.5)
            already_done = await self._check_content_done(page)
            if already_done:
                self.activity.log_success("CONTENT",
                    f"Content {item_num} auto-completed ✓")
                return True

            # Even if no button found, the page was opened (which may be enough)
            self.activity.log_info("CONTENT",
                f"Content {item_num} opened (no 'Mark as done' button found)")
            return True

        except Exception as e:
            logger.warning(f"Error processing content {item_num}: {e}")
            self.activity.log_warning("CONTENT",
                f"Error on content {item_num}: {e}")
            return False

    async def _click_mark_as_done(self, page) -> bool:
        """Click the 'Mark as done' button on a content page."""
        mark_done_selectors = [
            'button:has-text("Mark as done")',
            'input[value="Mark as done"]',
            'a:has-text("Mark as done")',
            'form.togglecompletion button[type="submit"]',
            'form[action*="completion"] button',
            '.activity-completion button',
            'button[data-action="toggle-manual-completion"]',
            '[data-toggletype="manual:mark-done"]',
            '.btn-outline-secondary:has-text("Mark as done")',
            '.completion-button:not(.btn-success)',
        ]

        for selector in mark_done_selectors:
            try:
                btn = await page.query_selector(selector)
                if btn and await btn.is_visible():
                    await btn.click()
                    logger.info(f"✓ Clicked 'Mark as done' via: {selector}")
                    await human_delay(1.5, 0.5)

                    done = await self._check_content_done(page)
                    if done:
                        return True

                    await human_delay(1.0, 0.3)
                    return True
            except Exception:
                continue

        # Fallback: JavaScript click
        try:
            clicked = await page.evaluate("""
                () => {
                    const elements = document.querySelectorAll('button, input[type="submit"], a.btn');
                    for (const el of elements) {
                        const text = (el.textContent || el.value || '').trim().toLowerCase();
                        if (text.includes('mark as done')) {
                            el.click();
                            return true;
                        }
                    }
                    return false;
                }
            """)
            if clicked:
                logger.info("✓ Clicked 'Mark as done' via JavaScript")
                await human_delay(1.5, 0.5)
                return True
        except Exception:
            pass

        return False

    async def _check_content_done(self, page) -> bool:
        """Check if the content page shows a 'Done' status."""
        done_indicators = [
            'button:has-text("Done")',
            '.btn-success:has-text("Done")',
            'span:has-text("Done: View")',
            '.activity-completion .btn-success',
            '[data-toggletype="manual:undo"]',
            'button[data-action="toggle-manual-completion"].btn-success',
        ]

        for selector in done_indicators:
            try:
                el = await page.query_selector(selector)
                if el and await el.is_visible():
                    return True
            except Exception:
                continue

        try:
            text = await page.inner_text("body")
            if "done: view" in text.lower():
                return True
        except Exception:
            pass

        return False

    # ═══════════════════════════════════════════════════════════
    #  FEEDBACK FORM PROCESSING
    # ═══════════════════════════════════════════════════════════

    async def _process_feedback_form(self, page, feedback_item: dict) -> bool:
        """
        Process a feedback form:
        1. Click 'Answer the questions'
        2. Randomly select radio buttons for each question
        3. Click 'Submit your answers'
        4. Click 'Continue'

        These are not graded — random selection is fine.
        """
        item_text = feedback_item.get("text", "Feedback")
        self.activity.log_info("FEEDBACK", f"Processing feedback form: {item_text}")

        try:
            # Check if already completed
            body_text = await page.inner_text("body")
            if "done: submit feedback" in body_text.lower():
                self.activity.log_info("FEEDBACK", "Already completed ✓")
                return True

            # Step 1: Click "Answer the questions"
            answer_btn_selectors = [
                'a:has-text("Answer the questions")',
                'button:has-text("Answer the questions")',
                '.btn-primary:has-text("Answer")',
                'a.btn:has-text("Answer")',
            ]

            clicked = False
            for selector in answer_btn_selectors:
                try:
                    btn = await page.query_selector(selector)
                    if btn and await btn.is_visible():
                        await btn.click()
                        await human_delay(2.0, 0.5)
                        clicked = True
                        break
                except Exception:
                    continue

            if not clicked:
                await page.evaluate("""
                    () => {
                        const links = document.querySelectorAll('a, button');
                        for (const el of links) {
                            if (el.textContent.toLowerCase().includes('answer the questions')) {
                                el.click();
                                return true;
                            }
                        }
                        return false;
                    }
                """)
                await human_delay(2.0, 0.5)

            # Step 2: Randomly select radio buttons
            radio_groups = await page.evaluate("""
                () => {
                    const groups = {};
                    const radios = document.querySelectorAll('input[type="radio"]');
                    radios.forEach(r => {
                        const name = r.getAttribute('name');
                        if (name && !groups[name]) groups[name] = [];
                        if (name) groups[name].push(r.id || r.value);
                    });
                    return Object.keys(groups).length;
                }
            """)

            logger.info(f"Found {radio_groups} feedback question groups")

            # Click random radio for each group (prefer 6-9 for realism)
            selected_groups = await page.evaluate("""
                () => {
                    const groups = {};
                    const radios = document.querySelectorAll('input[type="radio"]');
                    radios.forEach(r => {
                        const name = r.getAttribute('name');
                        if (name) {
                            if (!groups[name]) groups[name] = [];
                            groups[name].push(r);
                        }
                    });

                    let clicked = 0;
                    for (const name in groups) {
                        const options = groups[name];
                        const start = Math.max(0, Math.floor(options.length * 0.5));
                        const end = Math.min(options.length - 1, Math.floor(options.length * 0.9));
                        const idx = start + Math.floor(Math.random() * (end - start + 1));
                        options[idx].click();
                        clicked += 1;
                    }
                    return clicked;
                }
            """)

            if selected_groups:
                await human_delay(1.0, 0.3)
                logger.info(f"✓ Selected random answers for {selected_groups} feedback group(s)")

            # Step 3: Click "Submit your answers"
            submit_selectors = [
                'button:has-text("Submit your answers")',
                'input[value="Submit your answers"]',
                'button[type="submit"]:has-text("Submit")',
                '.btn-primary:has-text("Submit")',
            ]

            submitted = False
            for selector in submit_selectors:
                try:
                    btn = await page.query_selector(selector)
                    if btn and await btn.is_visible():
                        await btn.click()
                        await human_delay(2.0, 0.5)
                        logger.info("✓ Submitted feedback form")
                        submitted = True
                        break
                except Exception:
                    continue

            if not submitted or (radio_groups and not selected_groups):
                logger.warning("Feedback form not submitted — no feedback answers/submit action succeeded")
                self.activity.log_warning("FEEDBACK", "Feedback form not submitted")
                return False

            # Step 4: Click "Continue"
            continue_selectors = [
                'button:has-text("Continue")',
                'a:has-text("Continue")',
                '.btn-primary:has-text("Continue")',
                'input[value="Continue"]',
            ]

            for selector in continue_selectors:
                try:
                    btn = await page.query_selector(selector)
                    if btn and await btn.is_visible():
                        await btn.click()
                        await human_delay(1.5, 0.5)
                        logger.info("✓ Clicked Continue")
                        break
                except Exception:
                    continue

            self.activity.log_success("FEEDBACK", "Feedback form completed ✓")
            return True

        except Exception as e:
            logger.warning(f"Error processing feedback form: {e}")
            self.activity.log_warning("FEEDBACK", f"Error: {e}")
            return False

    # ═══════════════════════════════════════════════════════════
    #  SINGLE QUIZ PROCESSING
    # ═══════════════════════════════════════════════════════════

    async def _process_single_quiz(self, page, quiz_item: dict) -> bool:
        """
        Process a single quiz from landing page to grade check.
        Returns True if the quiz was completed with passing grade.
        """
        quiz_num = quiz_item.get("quiz_number", "?")
        quiz_text = quiz_item.get("text", "Unknown")
        module_num = quiz_item.get("module_number", 0)
        max_reattempts = self.config.get("quiz.max_reattempts", 3)
        min_grade = self.config.get("quiz.min_pass_grade", 50)

        for attempt in range(max_reattempts + 1):
            self.activity.log_quiz_start(quiz_num, quiz_text, attempt + 1)
            logger.info(f"━━━ Quiz {quiz_num} — Attempt {attempt + 1} ━━━")

            # Start fresh Gemini chat before each quiz attempt
            try:
                gemini_page = await self.browser.get_gemini_page()
                await self.gemini.start_new_chat(gemini_page)
                self.activity.log_info("GEMINI", f"New chat started for quiz {quiz_num}")

                # Upload accumulated content as context file
                if self._accumulated_content and len(self._accumulated_content) > 50:
                    upload_ok = await self.gemini.upload_context_file(
                        gemini_page, self._accumulated_content, module_num
                    )
                    if upload_ok:
                        self.activity.log_info("GEMINI",
                            f"Context file uploaded ({len(self._accumulated_content):,} chars)")
                        self.dashboard.log_info(
                            f"📎 Context uploaded ({self._topics_scraped} topics)")
                    else:
                        self.activity.log_warning("GEMINI",
                            "File upload failed — will paste context in prompts")
            except Exception as e:
                logger.warning(f"Could not start new Gemini chat: {e}")

            # Landing Page: Click "Attempt quiz" (on retry, return from results page first)
            page = await self.browser.get_quiz_page()
            await self._ensure_quiz_logged_in(page)

            if attempt > 0:
                quiz_url = quiz_item.get("url") or ""
                if quiz_url:
                    try:
                        await page.goto(quiz_url, wait_until="domcontentloaded", timeout=20000)
                        await human_delay(1.5, 0.5)
                    except Exception as e:
                        logger.warning(f"Could not return to quiz landing page: {e}")

            clicked = await self.navigator.click_attempt_quiz(page)
            if clicked:
                self.activity.log_info("NAV", f"Clicked 'Attempt quiz' for {quiz_num}")
            else:
                if not await self.scraper.is_quiz_page(page):
                    self.activity.log_error("NAV",
                        f"Cannot start quiz {quiz_num} — no 'Attempt' button found",
                        f"URL: {page.url}")
                    await take_screenshot(page, f"cannot_start_{quiz_num}")
                    return False
                else:
                    self.activity.log_info("NAV",
                        f"Already on quiz page for {quiz_num}")

            # Wait for quiz page to load
            await human_delay(1.5, 0.5)
            page = await self.browser.get_quiz_page()

            # Solve all questions (handle pagination)
            self._current_quiz_questions = []
            all_answered = await self._solve_all_pages(page)

            if not all_answered:
                self.activity.log_warning("QUIZ",
                    f"Not all questions were answered for quiz {quiz_num}")

            # Click "Finish attempt"
            page = await self.browser.get_quiz_page()
            finish_clicked = await self.scraper.click_finish_attempt(page)
            if finish_clicked:
                self.activity.log_info("SUBMIT",
                    f"Clicked 'Finish attempt' for {quiz_num}")
            else:
                while await self.scraper.has_next_page(page):
                    self.activity.log_info("NAV",
                        "Found additional quiz page — solving...")
                    await self.scraper.click_next_page(page)
                    await self._solve_all_pages(page)
                finish_clicked = await self.scraper.click_finish_attempt(page)

            if not finish_clicked:
                self.activity.log_error("SUBMIT",
                    f"Could not click 'Finish attempt' for {quiz_num}")
                await take_screenshot(page, f"no_finish_button_{quiz_num}")
                return False

            # Submission Flow (3 phases)
            page = await self.browser.get_quiz_page()
            self.activity.log_info("SUBMIT",
                f"Starting 3-phase submission for {quiz_num}")
            await self._handle_submission_loop(page)

            # Check Grade
            page = await self.browser.get_quiz_page()
            grade_info = await self.submitter.extract_grade(page)
            grade = grade_info.get("grade_percentage")

            if grade is not None:
                marks = grade_info.get("marks", "N/A")
                passed = grade >= min_grade

                self.activity.log_grade(quiz_num, grade, marks, passed)

                call_with_optional_kwargs(
                    self.memory.save_quiz_result,
                    module_num, quiz_num, grade, marks, attempt + 1,
                    pass_threshold=min_grade,
                )

                if passed:
                    self.dashboard.quiz_completed(passed=True)
                    self.dashboard.log_success(f"Quiz {quiz_num} PASSED with {grade}%!")
                    return True
                else:
                    self.dashboard.quiz_completed(passed=False)
                    self.dashboard.log_warning(
                        f"Quiz {quiz_num} scored {grade}% (need ≥{min_grade}%). "
                        f"Re-attempting..."
                    )

                    # Clear cached wrong answers before re-attempt
                    if hasattr(self, '_current_quiz_questions') and self._current_quiz_questions:
                        self.memory.invalidate_cached_answers(self._current_quiz_questions)
                        self.activity.log_info("CACHE",
                            f"Cleared {len(self._current_quiz_questions)} cached answers")

                    continue
            else:
                self.activity.log_warning("GRADE",
                    f"Could not extract grade for quiz {quiz_num}",
                    f"URL: {page.url}")
                await take_screenshot(page, f"no_grade_{quiz_num}")
                self.dashboard.quiz_completed(passed=True)
                return True

        # Exhausted all re-attempts
        self.activity.log_error("QUIZ",
            f"Quiz {quiz_num} — Max re-attempts ({max_reattempts}) exhausted")
        return False

    # ═══════════════════════════════════════════════════════════
    #  SOLVE ALL PAGES (PAGINATION)
    # ═══════════════════════════════════════════════════════════

    async def _solve_all_pages(self, page) -> bool:
        """
        Solve all questions on the current page, handling pagination.
        Returns True if all questions were answered.
        """
        all_answered = True
        answered_any = False
        page_num = 1

        while True:
            await self.captcha.wait_if_paused()

            self.activity.log_info("SCRAPE", f"Scraping questions on page {page_num}...")
            page = await self.browser.get_quiz_page()
            await self._ensure_quiz_logged_in(page)

            # Scrape all questions on this page
            questions = await self.scraper.scrape_all_questions(page)

            if not questions:
                self.activity.log_warning("SCRAPE",
                    f"No questions found on page {page_num}",
                    f"URL: {page.url}")
                await take_screenshot(page, f"no_questions_page_{page_num}")
                break

            self.activity.log_info("SCRAPE",
                f"Found {len(questions)} question(s) on page {page_num}")

            # Solve each question
            for q_idx, question in enumerate(questions):
                await self.captcha.wait_if_paused()

                # Skip already-answered questions
                if getattr(question, '_already_answered', False):
                    self.activity.log_info("SKIP",
                        f"Q{question.question_number} already answered — skipping")
                    continue

                # Log the question
                option_strs = [f"{o.letter}) {o.text[:50]}" for o in question.options]
                self.activity.log_question(
                    question.question_number,
                    question.question_text,
                    option_strs
                )

                self.dashboard.set_question(
                    question.question_text,
                    q_idx + 1,
                    len(questions)
                )
                await self.dashboard.update()

                success = await self._solve_single_question(page, question)
                if success:
                    answered_any = True
                else:
                    all_answered = False

                self._total_questions_answered += 1
                self.dashboard.question_answered()

            # Check for next page
            page = await self.browser.get_quiz_page()
            if await self.scraper.has_next_page(page):
                self.activity.log_info("NAV", f"Moving to quiz page {page_num + 1}")
                await self.scraper.click_next_page(page)
                page_num += 1
                await human_delay(1.0, 0.3)
            else:
                break

        if not answered_any:
            return False
        return all_answered

    # ═══════════════════════════════════════════════════════════
    #  SOLVE SINGLE QUESTION
    # ═══════════════════════════════════════════════════════════

    async def _solve_single_question(self, page, question: QuizQuestion) -> bool:
        """
        Solve a single question: check cache → ask Gemini → match → select.
        Now includes accumulated content as context for Gemini.
        Returns True if an answer was selected.
        """
        q_text = question.question_text

        # Track for possible cache invalidation on quiz failure
        if hasattr(self, '_current_quiz_questions'):
            self._current_quiz_questions.append((q_text, question.options))

        # ── Check answer cache first ──
        cached = call_with_optional_kwargs(
            self.memory.get_cached_answer, q_text, options=question.options
        )
        if cached:
            self.activity.log_info("CACHE",
                f"Found cached answer for Q{question.question_number}",
                f"Cached: {cached['answer_letter']}) {cached['answer_text'][:50]}")

            for opt in question.options:
                if (opt.letter == cached["answer_letter"] or
                        opt.text.strip().lower() == cached["answer_text"].strip().lower()):
                    await human_delay(
                        self.config.get("quiz.delay_before_answer", 1.5), 0.5
                    )
                    success = await self.scraper.select_option(page, opt, question.question_number)
                    if success:
                        self.activity.log_answer_selected(
                            opt.letter, opt.text, from_cache=True)
                        self.dashboard.set_answer(
                            f"{opt.letter}) {opt.text[:40]}", cached["confidence"]
                        )
                        await self.dashboard.update()
                        await human_delay(
                            self.config.get("quiz.delay_after_answer", 1.0), 0.3
                        )
                        return True

        # ── Ask Gemini (with accumulated content as context) ──
        self.activity.log_gemini_request(q_text)
        self.dashboard.log_info(f"Asking Gemini: {q_text[:50]}...")
        await self.dashboard.update()

        gemini_page = await self.browser.get_gemini_page()
        await self._ensure_gemini_logged_in(gemini_page)

        # Build prompt WITH accumulated content context
        prompt = self._build_contextual_prompt(question)

        gemini_start = time.time()
        ai_response = await self.gemini.ask_question_with_prompt(
            gemini_page, prompt
        )
        gemini_elapsed = time.time() - gemini_start

        if not ai_response:
            self.activity.log_error("GEMINI",
                f"Empty response for Q{question.question_number}")
            self.dashboard.log_error("Gemini returned empty response")
            self.memory.log_error("gemini_empty", f"No response for: {q_text[:100]}")
            return await self._select_fallback(page, question)

        self.activity.log_gemini_response(ai_response, gemini_elapsed)

        # ── Match answer ──
        match = self.matcher.match(ai_response, question.options)

        self.activity.log_match(
            match.option.letter if match.option else "?",
            match.option.text if match.option else "N/A",
            match.confidence,
            match.strategy,
            match.reasoning
        )

        self.dashboard.set_answer(
            f"{match.option.letter}) {match.option.text[:40]}" if match.option else "?",
            match.confidence
        )
        await self.dashboard.update()

        if match.is_confident and match.option:
            await human_delay(
                self.config.get("quiz.delay_before_answer", 1.5), 0.5
            )

            page = await self.browser.get_quiz_page()
            success = await self.scraper.select_option(page, match.option, question.question_number)

            if success:
                self.activity.log_answer_selected(
                    match.option.letter, match.option.text)
                call_with_optional_kwargs(
                    self.memory.cache_answer,
                    q_text, match.option.letter, match.option.text, match.confidence,
                    options=question.options,
                )
                self.dashboard.log_success(
                    f"Q{question.question_number}: {match.option.letter}) "
                    f"{match.option.text[:30]}... ({match.confidence:.0%})"
                )
                await human_delay(
                    self.config.get("quiz.delay_after_answer", 1.0), 0.3
                )
                return True
            else:
                self.activity.log_error("ANSWER",
                    f"Failed to click option {match.option.letter}")
                return False
        else:
            # Low confidence — still select but log a warning
            self.activity.log_warning("MATCH",
                f"Low confidence match ({match.confidence:.0%}) for Q{question.question_number}")

            if match.option:
                await human_delay(
                    self.config.get("quiz.delay_before_answer", 1.5), 0.5
                )
                page = await self.browser.get_quiz_page()
                success = await self.scraper.select_option(page, match.option, question.question_number)
                if success:
                    self.activity.log_answer_selected(
                        match.option.letter, match.option.text)
                    call_with_optional_kwargs(
                        self.memory.cache_answer,
                        q_text, match.option.letter, match.option.text, match.confidence,
                        options=question.options,
                    )
                    self.dashboard.log_warning(
                        f"Q{question.question_number}: {match.option.letter}) "
                        f"(LOW confidence: {match.confidence:.0%})"
                    )
                    return success

            return await self._select_fallback(page, question)

    def _build_contextual_prompt(self, question: QuizQuestion) -> str:
        """
        Build a prompt for Gemini.
        
        Priority:
        1. If context file is already UPLOADED → short prompt (just Q + options)
        2. If content exists but upload failed → paste context into prompt (fallback)
        3. No content → standard prompt
        """
        options_text = "\n".join(
            f"{opt.letter}) {opt.text}" for opt in question.options
        )

        # Case 1: Context already uploaded as file — keep prompt short
        if self.gemini._context_uploaded:
            prompt = (
                f"Based on the uploaded reference material, answer this question. "
                f"Reply with ONLY the correct option letter followed by the option text. "
                f"Do not explain.\n\n"
                f"Question: {question.question_text}\n\n"
                f"Options:\n{options_text}"
            )
            return prompt

        # Case 2: Content exists but wasn't uploaded — paste into prompt (fallback)
        if self._accumulated_content and len(self._accumulated_content) > 50:
            # Limit context to last ~8000 chars to avoid overwhelming Gemini
            context = self._accumulated_content
            if len(context) > 8000:
                context = context[-8000:]

            prompt = (
                f"Use the following reference material to answer the question accurately.\n\n"
                f"--- REFERENCE MATERIAL ---\n"
                f"{context}\n"
                f"--- END REFERENCE ---\n\n"
                f"Now answer this multiple-choice question. "
                f"Reply with ONLY the correct option letter followed by the option text. "
                f"Do not explain.\n\n"
                f"Question: {question.question_text}\n\n"
                f"Options:\n{options_text}"
            )
            return prompt

        # Case 3: No context — standard prompt
        template = self.config.get("gemini.prompt_template", "")
        if template:
            prompt = template.format(
                question=question.question_text,
                options=options_text,
            )
        else:
            prompt = (
                f"Answer this multiple-choice question. "
                f"Reply with ONLY the correct option letter followed by the option text. "
                f"Do not explain.\n\n"
                f"Question: {question.question_text}\n\n"
                f"Options:\n{options_text}"
            )

        return prompt


    async def _select_fallback(self, page, question: QuizQuestion) -> bool:
        """
        Fallback when Gemini produces no confident match: score option keyword overlap
        against the question stem. Skip unanswered when no option has overlap instead
        of blindly biasing Option A (L-08).
        """
        import re as _re

        if not question.options:
            return False

        stopwords = {
            "the", "and", "for", "that", "this", "with", "from", "what",
            "which", "when", "where", "how", "are", "was", "were", "will",
            "into", "not", "all", "can", "use", "used", "using", "following",
        }
        q_tokens = {
            t for t in _re.findall(r"[a-z0-9]+", (question.question_text or "").lower())
            if len(t) >= 3 and t not in stopwords
        }
        best_opt = None
        best_score = 0
        if q_tokens:
            for opt in question.options:
                o_tokens = {
                    t for t in _re.findall(r"[a-z0-9]+", (opt.text or "").lower())
                    if len(t) >= 3 and t not in stopwords
                }
                score = len(q_tokens & o_tokens)
                if score > best_score:
                    best_score = score
                    best_opt = opt

        if best_opt is None or best_score <= 0:
            self.activity.log_warning(
                "FALLBACK",
                f"No keyword overlap for Q{question.question_number} — skipping unanswered",
            )
            return False

        self.activity.log_warning(
            "FALLBACK",
            f"Keyword overlap fallback (score={best_score}) for Q{question.question_number}",
            f"Selected: {best_opt.letter}) {best_opt.text[:50]}",
        )
        await human_delay(1.0, 0.3)
        page = await self.browser.get_quiz_page()
        return await self.scraper.select_option(page, best_opt, question.question_number)

    # ═══════════════════════════════════════════════════════════
    #  SUBMISSION LOOP
    # ═══════════════════════════════════════════════════════════

    async def _handle_submission_loop(self, page):
        """
        Handle the submission flow, including returning to answer
        if there are unanswered questions.
        """
        max_loops = 3
        already_tried_reanswer = False

        for loop in range(max_loops):
            page = await self.browser.get_quiz_page()
            self.activity.log_info("SUBMIT",
                f"Submission loop iteration {loop + 1}/{max_loops}",
                f"URL: {page.url}")

            if await self.submitter.is_summary_page(page):
                self.activity.log_page_state("summary_page", page.url)

                summary = await self.submitter.check_summary_page(page)

                if not summary["all_answered"] and not already_tried_reanswer:
                    self.activity.log_warning("SUBMIT",
                        f"Unanswered questions found ({summary['unanswered_count']}) — returning to answer")
                    already_tried_reanswer = True

                    await self.submitter.click_return_to_attempt(page)
                    page = await self.browser.get_quiz_page()
                    await self._solve_all_pages(page)
                    page = await self.browser.get_quiz_page()
                    await self.scraper.click_finish_attempt(page)
                    continue

                if already_tried_reanswer and not summary["all_answered"]:
                    self.activity.log_warning("SUBMIT",
                        "Still shows unanswered after re-answer — FORCE SUBMITTING")

                self.activity.log_info("SUBMIT", "Clicking 'Submit all and finish'...")
                clicked = await self.submitter.click_submit_all(page)

                if clicked:
                    modal_result = await self.submitter.handle_confirmation_modal(page)
                    self.activity.log_submission(
                        f"Phase {loop + 1}", modal_result)

                    if modal_result == "submitted":
                        self.activity.log_success("SUBMIT", "Quiz submitted successfully!")
                        return
                    elif modal_result == "warning":
                        self.activity.log_warning("SUBMIT",
                            "Modal showed warning — force submitting anyway")
                        page = await self.browser.get_quiz_page()
                        await self.submitter.click_submit_all(page)
                        page = await self.browser.get_quiz_page()
                        confirm_sels = self.submitter.sel_confirm_submit
                        for sel in confirm_sels:
                            try:
                                btn = await page.query_selector(sel)
                                if btn and await btn.is_visible():
                                    await btn.click()
                                    await page.wait_for_load_state("domcontentloaded", timeout=15000)
                                    self.activity.log_success("SUBMIT", "Force-submitted!")
                                    return
                            except Exception:
                                continue
                        return
                    else:
                        self.activity.log_error("SUBMIT", "Modal handling failed")
                        return
                else:
                    self.activity.log_error("SUBMIT", "Could not click submit button")
                    return

            elif await self.submitter.is_results_page(page):
                self.activity.log_page_state("results_page", page.url)
                self.activity.log_success("SUBMIT",
                    "Already on results page — submission complete")
                return

            else:
                self.activity.log_warning("SUBMIT",
                    f"Unexpected page in submission loop (iter {loop + 1})",
                    f"URL: {page.url}")
                await take_screenshot(page, f"unexpected_page_submission_{loop}")
                await self.submitter.click_submit_all(page)
                modal_result = await self.submitter.handle_confirmation_modal(page)
                if modal_result == "submitted":
                    return

        self.activity.log_error("SUBMIT",
            f"Submission loop exceeded max iterations ({max_loops})")

    # ═══════════════════════════════════════════════════════════
    #  STOP
    # ═══════════════════════════════════════════════════════════

    def stop(self):
        """Signal the orchestrator to stop gracefully."""
        self._running = False
        self.activity.log_warning("SYSTEM", "Stop signal received")
        logger.info("Stop signal received — finishing current operation...")
