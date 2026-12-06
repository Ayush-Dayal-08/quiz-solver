"""Cross-platform tests for DOM engine contracts, memory safety, and OS logic guards."""

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.answer_matcher import AnswerMatcher
from src.auto_login import AutoLogin
from src.browser_manager import BrowserManager
from src.course_finder import CourseFinder
from src.orchestrator import Orchestrator
from src.quiz_scraper import QuizScraper
from src.submission_handler import SubmissionHandler
from src.utils import (
    Config,
    QuizOption,
    QuizQuestion,
    extract_grade_percentage,
    extract_marks,
    hash_question,
    is_in_range,
    matches_quiz_spec,
    parse_quiz_number,
    parse_quiz_spec,
)


class TestQuizNumbers(unittest.TestCase):
    def test_valid_numbers(self):
        self.assertEqual(parse_quiz_number("Quiz : 1.2.3 Green IT"), "1.2.3")
        self.assertEqual(parse_quiz_number("1.2 Green Building"), "1.2")

    def test_malformed_letter_suffix_is_rejected(self):
        self.assertIsNone(parse_quiz_number("Quiz : 1.1.B Cloud Computing"))
        self.assertIsNone(parse_quiz_number("Quiz : 1.1.1.2 Bad"))

    def test_range_padding(self):
        self.assertTrue(is_in_range("1.1.5", "1.1", "1.1"))
        self.assertTrue(is_in_range("1.2.1", "1.1", "1.3"))
        self.assertFalse(is_in_range("2.0.0", "1.1", "1.3"))

    def test_spec(self):
        spec = parse_quiz_spec("1.1.1-1.2.2, 1.5.1")
        self.assertTrue(matches_quiz_spec("1.1.9", spec))
        self.assertTrue(matches_quiz_spec("1.5.1", spec))
        self.assertFalse(matches_quiz_spec("1.3.1", spec))

    def test_grade_and_marks(self):
        self.assertEqual(extract_grade_percentage("5.00 out of 10.00 (50%)"), 50.0)
        self.assertEqual(extract_marks("1.00/2.00"), "1.00/2.00")


class TestAnswerMatcher(unittest.TestCase):
    def setUp(self):
        self.config = Config()
        self.matcher = AnswerMatcher(self.config)
        self.options = [
            QuizOption(0, "A", "String class"),
            QuizOption(1, "B", "Object class"),
            QuizOption(2, "C", "Abstract class"),
            QuizOption(3, "D", "ArrayList class"),
        ]

    def test_letter_match(self):
        result = self.matcher.match("B) Object class", self.options)
        self.assertEqual(result.option.letter, "B")
        self.assertGreaterEqual(result.confidence, 0.85)

    def test_exact_text_match(self):
        result = self.matcher.match("The correct answer is Object class", self.options)
        self.assertIsNotNone(result.option)
        self.assertEqual(result.option.letter, "B")

    def test_no_match(self):
        result = self.matcher.match("I cannot answer this question.", self.options)
        self.assertTrue(result.option is None or result.confidence < 0.6)


class TestMemory(unittest.TestCase):
    def test_atomic_write_corrupt_backup_option_hash_and_threshold(self):
        from src.memory_manager import MemoryManager

        with tempfile.TemporaryDirectory() as tmp:
            import src.memory_manager as mm

            original = mm.MEMORY_DIR
            mm.MEMORY_DIR = Path(tmp)
            try:
                bad_file = Path(tmp) / "site_map.json"
                bad_file.write_text("{broken json", encoding="utf-8")

                memory = MemoryManager()
                backups = list(Path(tmp).glob("site_map.corrupt.*.bak"))
                self.assertEqual(len(backups), 1)
                self.assertEqual(memory.site_map, {})

                opts_ab = [QuizOption(0, "A", "Alpha"), QuizOption(1, "B", "Beta")]
                opts_ba = [QuizOption(0, "A", "Beta"), QuizOption(1, "B", "Alpha")]
                self.assertNotEqual(
                    hash_question("Pick one?", options=opts_ab),
                    hash_question("Pick one?", options=opts_ba),
                )

                memory.cache_answer("What is JVM?", "A", "Java Virtual Machine", 0.9, options=opts_ab)
                self.assertIsNotNone(memory.get_cached_answer("What is JVM?", options=opts_ab))
                self.assertIsNone(memory.get_cached_answer("What is JVM?", options=opts_ba))

                memory.invalidate_cached_answers([("What is JVM?", opts_ab)])
                self.assertIsNone(memory.get_cached_answer("What is JVM?", options=opts_ab))

                memory.save_quiz_result(1, "1.1", 60.0, "6/10", 1, pass_threshold=70.0)
                self.assertFalse(memory.get_quiz_result(1, "1.1")["passed"])
                memory.save_all()
                self.assertTrue((Path(tmp) / "answer_cache.json").exists())
                self.assertFalse(list(Path(tmp).glob("*.tmp")))
            finally:
                mm.MEMORY_DIR = original


class TestDomEngineFixes(unittest.TestCase):
    def test_l08_fallback_scores_keywords_and_skips_when_zero_overlap(self):
        cfg = Config()
        orch = Orchestrator.__new__(Orchestrator)
        orch.config = cfg
        orch.activity = MagicMock()
        orch.browser = MagicMock()
        page = MagicMock()
        orch.browser.get_quiz_page = AsyncMock(return_value=page)
        orch.scraper = MagicMock()
        orch.scraper.select_option = AsyncMock(return_value=True)

        q = QuizQuestion(
            question_text="Which protocol encrypts HTTP traffic over TLS?",
            options=[
                QuizOption(0, "A", "SMTP relay"),
                QuizOption(1, "B", "HTTPS protocol with TLS encryption"),
                QuizOption(2, "C", "FTP transfer"),
            ],
            question_number=1,
        )
        with patch("src.orchestrator.human_delay", AsyncMock()):
            ok = asyncio.run(orch._select_fallback(page, q))
        self.assertTrue(ok)
        selected_opt = orch.scraper.select_option.call_args.args[1]
        self.assertEqual(selected_opt.letter, "B")

        q_none = QuizQuestion(
            question_text="Quantum entanglement velocity",
            options=[QuizOption(0, "A", "Alpha"), QuizOption(1, "B", "Beta")],
            question_number=2,
        )
        ok_none = asyncio.run(orch._select_fallback(page, q_none))
        self.assertFalse(ok_none)

    def test_l10_unmatched_quizzes_stay_in_numeric_order(self):
        orch = Orchestrator.__new__(Orchestrator)
        items = [
            {"item_type": "topic", "quiz_number": "1.1.1", "text": "T1"},
            {"item_type": "quiz", "quiz_number": "1.1.1", "text": "Q1"},
            {"item_type": "quiz", "quiz_number": "1.1.2", "text": "Q2 unmatched"},
            {"item_type": "topic", "quiz_number": "1.2.1", "text": "T3"},
        ]
        ordered = orch._build_sequential_list(items)
        self.assertEqual(
            [(x["item_type"], x["quiz_number"]) for x in ordered],
            [("topic", "1.1.1"), ("quiz", "1.1.1"), ("quiz", "1.1.2"), ("topic", "1.2.1")],
        )

    def test_l12_feedback_fails_when_nothing_submitted(self):
        orch = Orchestrator.__new__(Orchestrator)
        orch.navigator = MagicMock()
        orch.navigator.navigate_to_specific_item = AsyncMock(return_value=True)
        orch.activity = MagicMock()
        page = MagicMock()
        page.inner_text = AsyncMock(return_value="Feedback questions page")
        page.evaluate = AsyncMock(side_effect=[False, 0, 0])  # no answer btn, 0 radio groups, 0 selected
        page.query_selector = AsyncMock(return_value=None)
        with patch("src.orchestrator.human_delay", AsyncMock()):
            ok = asyncio.run(orch._process_feedback_form(page, {"text": "Feedback"}))
        self.assertFalse(ok)
        orch.activity.log_warning.assert_called_with("FEEDBACK", "Feedback form not submitted")

    def test_l13_summary_ignores_header_row(self):
        sub = SubmissionHandler(Config())
        header_row = MagicMock()
        header_row.query_selector = AsyncMock(return_value=None)
        header_row.inner_text = AsyncMock(return_value="Question Status")

        q_row = MagicMock()
        cell = MagicMock()
        cell.inner_text = AsyncMock(return_value="Not yet answered")
        q_row.query_selector = AsyncMock(return_value=cell)

        page = MagicMock()
        page.wait_for_load_state = AsyncMock()
        page.query_selector_all = AsyncMock(return_value=[header_row, q_row])
        with patch("src.submission_handler.human_delay", AsyncMock()), patch("src.submission_handler.take_screenshot", AsyncMock()):
            summary = asyncio.run(sub.check_summary_page(page))
        self.assertEqual(summary["total_questions"], 1)
        self.assertEqual(summary["unanswered_count"], 1)

    def test_l16_l18_l23_l26_guards(self):
        cfg = Config()
        # L-16: _scrape_question_from_container respects explicit Answered status
        scraper = QuizScraper(cfg)
        container = MagicMock()
        qtext = MagicMock()
        qtext.inner_text = AsyncMock(return_value="Sample question?")
        status_el = MagicMock()
        status_el.inner_text = AsyncMock(return_value="Answered")
        async def qs(sel):
            if sel in scraper.sel_question_text:
                return qtext
            if sel in scraper.sel_question_status:
                return status_el
            return None
        container.query_selector = AsyncMock(side_effect=qs)
        scraper._extract_options = AsyncMock(return_value=[QuizOption(0, "A", "Opt")])
        q = asyncio.run(scraper._scrape_question_from_container(MagicMock(), container, 1))
        self.assertTrue(q._already_answered)

        # L-18: is_quiz_logged_in returns False when indicators are absent
        bm = BrowserManager(cfg)
        page = MagicMock()
        page.url = "https://amigo.amityonline.com/unknown"
        page.query_selector = AsyncMock(return_value=None)
        bm.get_quiz_page = AsyncMock(return_value=page)
        self.assertFalse(asyncio.run(bm.is_quiz_logged_in()))

        # L-23: CourseFinder reads configured quiz.dashboard_url
        cfg._settings.setdefault("quiz", {})["dashboard_url"] = "https://custom.lms/my/courses"
        cf = CourseFinder(cfg)
        cf._scroll_to_load_all = AsyncMock()
        cf._find_course_by_code = AsyncMock(return_value="https://custom.lms/course/1")
        nav_page = MagicMock()
        nav_page.goto = AsyncMock()
        with patch("src.course_finder.human_delay", AsyncMock()):
            found = asyncio.run(cf.find_course(nav_page, "CSIT120"))
        self.assertEqual(found, "https://custom.lms/course/1")
        self.assertEqual(nav_page.goto.call_args.args[0], "https://custom.lms/my/courses")

        # L-26: AutoLogin.is_login_page skips full body inner_text on non-login Moodle URLs
        al = AutoLogin(cfg)
        moodle_page = MagicMock()
        moodle_page.url = "https://amigo.amityonline.com/course/view.php?id=99"
        moodle_page.query_selector = AsyncMock(return_value=None)
        moodle_page.inner_text = AsyncMock(side_effect=AssertionError("Should not read body on normal course view"))
        self.assertFalse(asyncio.run(al.is_login_page(moodle_page, "quiz")))

    def test_n03_n09_dom_selective_non_interactive_excludes_assessments(self):
        cfg = Config()
        orch = Orchestrator.__new__(Orchestrator)
        orch._running = True
        orch.config = cfg
        orch.activity = MagicMock()
        orch.dashboard = MagicMock()
        orch.dashboard.non_interactive = True
        orch.dashboard.set_status = MagicMock()
        orch.dashboard.log_info = MagicMock()
        orch.dashboard.log_success = MagicMock()
        orch.dashboard.log_error = MagicMock()
        orch.dashboard.set_module = MagicMock()
        orch.dashboard.set_quiz = MagicMock()
        orch.dashboard.error_count = 0
        orch.dashboard.update = AsyncMock()
        orch.browser = MagicMock()
        page = MagicMock()
        page.goto = AsyncMock()
        orch.browser.get_quiz_page = AsyncMock(return_value=page)
        orch.captcha = MagicMock()
        orch.captcha.wait_if_paused = AsyncMock()
        orch._startup = AsyncMock(return_value=True)
        orch._ensure_quiz_logged_in = AsyncMock()
        orch._shutdown = AsyncMock()
        orch._run_start_time = 0.0
        orch._total_questions_answered = 0
        orch.explorer = MagicMock()
        orch.explorer.explore = AsyncMock(return_value={})
        orch.content_scraper = MagicMock()
        orch.memory = MagicMock()
        orch.memory.get_site_map.return_value = {
            "module_name": "Mod 1",
            "items": [
                {"item_type": "topic", "quiz_number": "1.1.1", "text": "T1", "url": "https://x/t1"},
                {"item_type": "assessment", "quiz_number": "1.2", "text": "Assess 1", "url": "https://x/a1"},
            ],
        }
        orch._scrape_and_accumulate = AsyncMock(return_value="body")
        orch._process_content_item = AsyncMock(return_value=True)
        orch._process_assessment_with_permission = AsyncMock(
            side_effect=AssertionError("Assessment must not run when include_assessment=False")
        )
        orch._total_content_completed = 0
        orch._total_quizzes_completed = 0

        with patch("src.orchestrator.Prompt.ask", side_effect=AssertionError("Prompt.ask must not be called")), \
             patch("src.orchestrator.human_delay", AsyncMock()):
            asyncio.run(orch.run_selective("CSIT120", [1], include_assessment=False))

        orch._process_content_item.assert_awaited_once()
        orch._process_assessment_with_permission.assert_not_awaited()

    def test_dom_mode1_sequential_runs_with_site_map(self):
        cfg = Config()
        orch = Orchestrator.__new__(Orchestrator)
        orch._running = True
        orch.config = cfg
        orch.activity = MagicMock()
        orch.dashboard = MagicMock()
        orch.dashboard.non_interactive = True
        orch.dashboard.error_count = 0
        orch.dashboard.update = AsyncMock()
        orch.browser = MagicMock()
        page = MagicMock()
        page.goto = AsyncMock()
        orch.browser.get_quiz_page = AsyncMock(return_value=page)
        orch.captcha = MagicMock()
        orch.captcha.wait_if_paused = AsyncMock()
        orch._startup = AsyncMock(return_value=True)
        orch._ensure_quiz_logged_in = AsyncMock()
        orch._shutdown = AsyncMock()
        orch._run_start_time = 0.0
        orch._total_questions_answered = 0
        orch._total_content_completed = 0
        orch._total_quizzes_completed = 0

        module_map = {
            "module_name": "Mod 1",
            "items": [{"item_type": "topic", "quiz_number": "1.1.1", "text": "T1", "url": "https://x/t1"}],
        }
        orch.explorer = MagicMock()
        orch.explorer.explore = AsyncMock(return_value={"module_1": module_map})
        orch.content_scraper = MagicMock()
        orch.memory = MagicMock()
        orch.memory.get_site_map.return_value = module_map
        orch._scrape_and_accumulate = AsyncMock(return_value="body")
        orch._process_content_item = AsyncMock(return_value=True)

        with patch("src.orchestrator.human_delay", AsyncMock()):
            asyncio.run(orch.run_sequential("CSIT120", [1], include_assessment=False))

        orch.activity.log_exploration.assert_called_once_with(1, 1, 0)
        orch.activity.log_run_complete.assert_called_once()
        orch.memory.log_error.assert_not_called()
        orch._process_content_item.assert_awaited_once()

    def test_l14_results_page_requires_grade_and_excludes_summary(self):
        sub = SubmissionHandler(Config())

        async def _check(body_text: str) -> bool:
            p = MagicMock()
            p.inner_text = AsyncMock(return_value=body_text)
            return await sub.is_results_page(p)

        self.assertFalse(asyncio.run(_check("Summary of attempt\nYour attempt will be recorded")))
        self.assertFalse(asyncio.run(_check("Your attempt is in progress")))
        self.assertTrue(asyncio.run(_check("Your attempt\nFinal grade: 9.00 out of 10.00")))
        self.assertTrue(asyncio.run(_check("Highest grade: 10.00 / 10.00")))
        self.assertTrue(asyncio.run(_check("Overall grade for this quiz: 85%")))

    def test_n03_run_os_non_windows_exits_with_system_exit_not_attribute_error(self):
        import run_os

        with patch.object(sys, "platform", "linux"):
            with self.assertRaises(SystemExit) as ctx:
                run_os.main()
        self.assertIn("Windows-only", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
