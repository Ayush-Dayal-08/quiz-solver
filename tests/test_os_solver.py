"""
Verification tests for the OS-level quiz solver.

Synthetic-image and mocked-OCR tests (~60+ tests) run unconditionally on Windows
without external fixtures; `TestVisionAndOcr` (9 tests) is fixture-optional and
exercises real Windows OCR when local Moodle screenshots exist in `screenshots/`.
"""

import asyncio
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
import urllib.error
import urllib.request
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
SHOTS = PROJECT_ROOT / "screenshots"

if sys.platform != "win32":
    raise unittest.SkipTest(
        "OS-vision engine tests require Windows (Win32 SendInput + Windows OCR)"
    )


def _has_shots(*names: str) -> bool:
    return all((SHOTS / name).is_file() for name in names)


def shot(name: str) -> Path:
    path = SHOTS / name
    if not path.is_file():
        raise unittest.SkipTest(f"Fixture-optional reference screenshot absent (gitignored): {name}")
    return path


from src.utils import extract_grade_percentage, extract_marks
from src_os.gemini_vision import GeminiVisionHelper, parse_vision_answers
from src_os.os_moodle import OSMoodleController
from src_os.os_orchestrator import OSOrchestrator
from src_os.os_quiz import (
    OSQuizSolver,
    _is_widget_selected,
    extract_visible_questions,
    match_option_in_block,
)
from src_os.os_vision import (
    OcrLine,
    WinOcrWorker,
    classify_viewport_activity,
    detect_captcha_lines,
    detect_page_load_error,
    detect_session_lock_error,
    find_any_text,
    find_blue_button,
    find_text,
    has_green_done_badge,
    images_differ,
    normalize_ocr_qnum,
)


class TestVisionAndOcr(unittest.TestCase):
    """Fixture-optional real-OCR checks against gitignored local screenshots/ captures."""

    ocr = None

    @classmethod
    def tearDownClass(cls):
        if cls.ocr is not None:
            cls.ocr.close()
            cls.ocr = None

    def setUp(self):
        if self.__class__.ocr is None:
            self.__class__.ocr = WinOcrWorker()

    @unittest.skipUnless(
        _has_shots("20260814_190044_999114_quiz_page_2_questions.png"),
        "Fixture-optional: local reference screenshot absent (gitignored)",
    )
    def test_quiz_page_extracts_both_questions_and_matches_options(self):
        path = shot("20260814_190044_999114_quiz_page_2_questions.png")
        with Image.open(path) as img:
            lines = self.ocr.recognize_path_sync(path)
            bbox = (0, 0, img.width, img.height)

            blocks = extract_visible_questions(lines, bbox)
            self.assertEqual([b.q_num for b in blocks], [1, 2])
            self.assertFalse(blocks[0].already_saved)
            self.assertFalse(blocks[1].already_saved)
            self.assertEqual(len(blocks[0].option_lines), 4)
            self.assertEqual(len(blocks[1].option_lines), 2)

            # Match Q1 option inside Q1 block and Q2 option inside Q2 block
            q1_match = match_option_in_block(
                blocks[0], {"letter": "A", "text": "Advanced Research Project Agency Network"}
            )
            q2_match = match_option_in_block(blocks[1], {"letter": "B", "text": "False"})
            self.assertIsNotNone(q1_match)
            self.assertIsNotNone(q2_match)
            self.assertLess(q1_match.cy, blocks[1].y_top)
            self.assertGreater(q2_match.cy, blocks[1].y_top)

            # Finish attempt blue button / OCR detection
            finish_xy = find_blue_button(img, 0, 0, lines, ["Finish attempt", "Finis"])
            self.assertIsNotNone(finish_xy)

    @unittest.skipUnless(
        _has_shots(
            "20260814_190115_479510_summary_page.png",
            "20260814_190123_558256_confirmation_modal.png",
            "20260814_190127_268614_results_page.png",
        ),
        "Fixture-optional: local reference screenshot absent (gitignored)",
    )
    def test_summary_modal_and_results_screenshots(self):
        # Summary page
        sum_path = shot("20260814_190115_479510_summary_page.png")
        with Image.open(sum_path) as sum_img:
            sum_lines = self.ocr.recognize_path_sync(sum_path)
            self.assertIsNotNone(find_text(sum_lines, "Summary of attempt"))
            self.assertIsNotNone(
                find_blue_button(sum_img, 0, 0, sum_lines, ["Submit all and finish"])
            )

        # Confirmation modal
        mod_path = shot("20260814_190123_558256_confirmation_modal.png")
        mod_lines = self.ocr.recognize_path_sync(mod_path)
        self.assertIsNotNone(find_text(mod_lines, "Submit all your answers and finish?"))

        # Results page grade parsing
        res_path = shot("20260814_190127_268614_results_page.png")
        res_lines = self.ocr.recognize_path_sync(res_path)
        page_text = "\n".join(l.text for l in res_lines)
        self.assertEqual(extract_grade_percentage(page_text), 100.0)
        self.assertEqual(extract_marks(page_text), "10.00/10.00")

    @unittest.skipUnless(
        _has_shots("20260814_182805_738284_module_1_card_scan.png"),
        "Fixture-optional: local reference screenshot absent (gitignored)",
    )
    def test_module_card_scan_and_done_badge(self):
        mod_path = shot("20260814_182805_738284_module_1_card_scan.png")
        with Image.open(mod_path) as img:
            lines = self.ocr.recognize_path_sync(mod_path)
            intro_topic = find_text(lines, "1.1.1 Introduction")
            self.assertIsNotNone(intro_topic)
            self.assertTrue(OSMoodleController._looks_like_module_item(intro_topic.text))
            badge_box = (
                max(0, intro_topic.x - 160),
                intro_topic.bottom,
                min(img.width, intro_topic.right + 60),
                min(img.height, intro_topic.bottom + 125),
            )
            self.assertTrue(has_green_done_badge(img, 0, 0, badge_box, lines))

            # Verify adjacent "Quiz : 1.1.1 Introduction" is correctly flagged NOT done ("Todo v")
            intro_quiz = find_text(lines, "Quiz : 1.1.1 Introduction")
            self.assertIsNotNone(intro_quiz)
            quiz_box = (
                max(0, intro_quiz.x - 160),
                intro_quiz.bottom,
                min(img.width, intro_quiz.right + 60),
                min(img.height, intro_quiz.bottom + 125),
            )
            self.assertFalse(has_green_done_badge(img, 0, 0, quiz_box, lines))

    @unittest.skipUnless(
        _has_shots("20261202_210102_653232_os_login_check.png"),
        "Fixture-optional: local reference screenshot absent (gitignored)",
    )
    def test_login_page_captcha_detected(self):
        login_cap = shot("20261202_210102_653232_os_login_check.png")
        if login_cap.exists():
            lines = self.ocr.recognize_path_sync(login_cap)
            self.assertTrue(OSMoodleController._is_login_screen(lines))
            self.assertEqual(detect_captcha_lines(lines), "i'm not a robot")

    @unittest.skipUnless(
        _has_shots(
            "20261202_211042_627042_os_login_pre_submit.png",
            "20261202_210102_653232_os_login_check.png",
        ),
        "Fixture-optional: local reference screenshot absent (gitignored)",
    )
    def test_solved_login_recaptcha_checkmark_and_back_to_back_ocr(self):
        # Exercises back-to-back recognize_image_sync calls (regression for Errno 22 lock)
        # and verifies solved green checkmark on 20261202_211042_627042_os_login_pre_submit.png.
        solved_path = shot("20261202_211042_627042_os_login_pre_submit.png")
        unsolved_path = shot("20261202_210102_653232_os_login_check.png")
        if solved_path.exists() and unsolved_path.exists():
            with Image.open(solved_path) as simg, Image.open(unsolved_path) as uimg:
                slines = self.ocr.recognize_image_sync(simg)
                ulines = self.ocr.recognize_image_sync(uimg)
                r_solved = find_text(slines, "I'm not a robot", min_score=78)
                r_unsolved = find_text(ulines, "I'm not a robot", min_score=78)
                self.assertIsNotNone(r_solved)
                self.assertIsNotNone(r_unsolved)
                self.assertTrue(
                    OSMoodleController._has_recaptcha_checkmark(
                        simg, 0, 0, (r_solved.x - 60, r_solved.y - 25, r_solved.x, r_solved.bottom + 25)
                    )
                )
                self.assertFalse(
                    OSMoodleController._has_recaptcha_checkmark(
                        uimg, 0, 0, (r_unsolved.x - 60, r_unsolved.y - 25, r_unsolved.x, r_unsolved.bottom + 25)
                    )
                )

    @unittest.skipUnless(
        _has_shots("20261202_214214_714676_os_module_2_lookup.png"),
        "Fixture-optional: local reference screenshot absent (gitignored)",
    )
    def test_module_2_never_fuzzy_matches_module_1(self):
        path = shot("20261202_214214_714676_os_module_2_lookup.png")
        if path.exists():
            lines = self.ocr.recognize_path_sync(path)
            self.assertIsNone(
                find_any_text(lines, ["#Module 2", "Module 2 :", "Module 2"], min_score=80)
            )
            mod1 = find_any_text(
                lines, ["#Module 1", "Module 1 :"], min_score=80, x_range=(450, 1920)
            )
            self.assertIsNotNone(mod1)
            self.assertGreater(mod1[1].x, 450)

    @unittest.skipUnless(
        _has_shots(
            "20261202_215450_027478_os_module_2_lookup.png",
            "20261202_215459_957411_os_module_2_not_found.png",
        ),
        "Fixture-optional: local reference screenshot absent (gitignored)",
    )
    def test_inpage_spinner_detected_and_search_bar_excluded(self):
        loading_a = shot("20261202_215450_027478_os_module_2_lookup.png")
        loading_b = shot("20261202_215459_957411_os_module_2_not_found.png")
        if loading_a.exists() and loading_b.exists():
            with Image.open(loading_a) as img_a, Image.open(loading_b) as img_b:
                self.assertEqual(classify_viewport_activity(img_a, img_a), "idle")
                self.assertEqual(classify_viewport_activity(img_a, img_b), "spinner")
                lines = self.ocr.recognize_image_sync(img_a)
                bbox = (0, 0, img_a.width, img_a.height)
                y_min = OSMoodleController._course_cards_y_min(bbox, lines)
                self.assertGreater(y_min, 210)
                self.assertFalse(OSMoodleController._has_rendered_course_cards(bbox, lines))
                self.assertIsNone(
                    find_text(lines, "CS433", min_score=80, y_range=(y_min, img_a.height - 40))
                )

    @unittest.skipUnless(
        _has_shots(
            "20261202_225158_319016_os_module_2_lookup.png",
            "20261202_224205_595176_os_module_2_lookup.png",
        ),
        "Fixture-optional: local reference screenshot absent (gitignored)",
    )
    def test_session_lock_and_module_sidebar_isolation(self):
        lock_path = shot("20261202_225158_319016_os_module_2_lookup.png")
        if lock_path.exists():
            lock_lines = self.ocr.recognize_path_sync(lock_path)
            self.assertTrue(detect_session_lock_error(lock_lines))

        mod3_path = shot("20261202_224205_595176_os_module_2_lookup.png")
        if mod3_path.exists():
            with Image.open(mod3_path) as mimg:
                mlines = self.ocr.recognize_image_sync(mimg)
                bbox = (0, 0, mimg.width, mimg.height)
                x_range = OSMoodleController._main_content_x_range(bbox, mlines)
                self.assertGreater(x_range[0], 350)
                self.assertTrue(OSMoodleController._is_on_module_page(3, bbox, mlines))
                self.assertFalse(OSMoodleController._is_on_module_page(2, bbox, mlines))

    @unittest.skipUnless(
        _has_shots(
            "20261203_092112_708691_os_quiz_1_1_4_p1_s0.png",
            "20261203_092149_644430_os_quiz_1_1_4_p1_s0.png",
            "20261203_091645_898574_os_quiz_1_1_3_p1_s0.png",
        ),
        "Fixture-optional: local reference screenshot absent (gitignored)",
    )
    def test_quiz_114_and_113_extract_all_questions_and_widget_rows(self):
        q114 = shot("20261203_092112_708691_os_quiz_1_1_4_p1_s0.png")
        q114_saved = shot("20261203_092149_644430_os_quiz_1_1_4_p1_s0.png")
        q113 = shot("20261203_091645_898574_os_quiz_1_1_3_p1_s0.png")
        if q114.exists() and q114_saved.exists() and q113.exists():
            with Image.open(q114) as img:
                lines = self.ocr.recognize_image_sync(img)
                blocks = extract_visible_questions(lines, (0, 0, img.width, img.height), image=img)
                self.assertEqual([b.q_num for b in blocks], [1, 2])
                self.assertEqual(len(blocks[0].option_lines), 4)
                self.assertEqual(len(blocks[1].option_lines), 4)
                # Even when OCR drops 'a. PVC', letter 'A' still maps to row 0 (y~559)
                opt_a = match_option_in_block(blocks[1], {"letter": "A", "text": "PVC"})
                self.assertIsNotNone(opt_a)
                self.assertLess(abs(opt_a.cy - 559), 20)

            with Image.open(q114_saved) as simg:
                slines = self.ocr.recognize_image_sync(simg)
                sblocks = extract_visible_questions(slines, (0, 0, simg.width, simg.height), image=simg)
                self.assertEqual([b.q_num for b in sblocks], [1, 2])
                self.assertFalse(sblocks[0].already_saved)
                self.assertTrue(sblocks[1].already_saved)

            with Image.open(q113) as img3:
                lines3 = self.ocr.recognize_image_sync(img3)
                blocks3 = extract_visible_questions(lines3, (0, 0, img3.width, img3.height), image=img3)
                self.assertEqual([b.q_num for b in blocks3], [1, 2])
                self.assertEqual(len(blocks3[0].option_lines), 4)
                self.assertEqual(len(blocks3[1].option_lines), 4)


class TestParsingHelpers(unittest.TestCase):
    def test_parse_single_and_multi_select_vision_answers(self):
        reply = (
            "Q1: A | Advanced Research Project Agency Network\n"
            "Q2: B, D | TCP protocol || UDP protocol"
        )
        parsed = parse_vision_answers(reply, [1, 2])
        self.assertEqual(len(parsed[1]), 1)
        self.assertEqual(parsed[1][0]["letter"], "A")
        self.assertEqual(len(parsed[2]), 2)
        self.assertEqual(
            [opt["text"] for opt in parsed[2]],
            ["TCP protocol", "UDP protocol"],
        )

    def test_single_question_fallback_without_prefix(self):
        parsed = parse_vision_answers("B | False", [3])
        self.assertEqual(parsed[3][0]["letter"], "B")
        self.assertEqual(parsed[3][0]["text"], "False")

    def test_normalize_ocr_qnum_and_captcha(self):
        self.assertEqual(normalize_ocr_qnum("I"), 1)
        self.assertEqual(normalize_ocr_qnum("12"), 12)
        self.assertIsNone(detect_captcha_lines([]))

    def test_images_differ_detects_tab_spinner_animation(self):
        static_a = Image.new("RGB", (300, 80), (40, 40, 40))
        static_b = Image.new("RGB", (300, 80), (40, 40, 40))
        self.assertFalse(images_differ(static_a, static_b))

        # Simulate spinning throbber arc changing inside the tab icon box
        spinning = static_b.copy()
        for x in range(20, 32):
            for y in range(12, 24):
                spinning.putpixel((x, y), (240, 140, 120))
        self.assertTrue(images_differ(static_a, spinning))

    def test_classify_viewport_activity_ignores_caret_and_detects_spinner(self):
        base = Image.new("RGB", (1200, 700), (245, 245, 245))
        self.assertEqual(classify_viewport_activity(base, base.copy()), "idle")

        # Thin 2px blinking cursor caret in Search input -> ignored
        caret = base.copy()
        for y in range(190, 208):
            caret.putpixel((540, y), (20, 20, 20))
            caret.putpixel((541, y), (20, 20, 20))
        self.assertEqual(classify_viewport_activity(base, caret), "idle")

        # Compact rotating spinner circle (~18x18) -> detected as spinner
        spinner = caret.copy()
        for y in range(340, 358):
            for x in range(590, 608):
                if 25 <= (x - 599) ** 2 + (y - 349) ** 2 <= 81:
                    spinner.putpixel((x, y), (110, 110, 110))
        self.assertEqual(classify_viewport_activity(base, spinner), "spinner")

        # Large DOM panel appearing -> detected as transition
        panel = base.copy()
        for y in range(250, 480):
            for x in range(200, 600):
                panel.putpixel((x, y), (30, 80, 160))
        self.assertEqual(classify_viewport_activity(base, panel), "transition")

    def test_find_blue_button_respects_x_range(self):
        img = Image.new("RGB", (800, 300), (255, 255, 255))
        for y in range(100, 140):
            for x in range(80, 200):
                img.putpixel((x, y), (10, 90, 220))
            for x in range(420, 560):
                img.putpixel((x, y), (10, 90, 220))
        btn = find_blue_button(img, 0, 0, [], ["Resume"], y_range=(80, 180), x_range=(380, 620))
        self.assertIsNotNone(btn)
        self.assertGreater(btn[0], 380)

    def test_parse_vision_answers_handles_markdown_bold(self):
        parsed = parse_vision_answers("- **Q1:** D | PDAs\n**Q2.** C | Mercury", [1, 2])
        self.assertEqual(parsed[1][0]["letter"], "D")
        self.assertEqual(parsed[2][0]["letter"], "C")

    def test_sequential_ordering_interleaves_topic_before_quiz(self):
        unordered = [
            {"text": "Module 2 Feedback Form", "item_type": "feedback", "quiz_number": None},
            {"text": "Quiz : 1.1.5 Data Center Building", "item_type": "quiz", "quiz_number": "1.1.5"},
            {"text": "Quiz : 1.1.2 Green Building", "item_type": "quiz", "quiz_number": "1.1.2"},
            {"text": "1.1.2 Green Building", "item_type": "topic", "quiz_number": "1.1.2"},
            {"text": "2nd Module Assessment", "item_type": "assessment", "quiz_number": None},
            {"text": "1.1.5 Data Center Building", "item_type": "topic", "quiz_number": "1.1.5"},
            {"text": "1.1.1 Basic Concept", "item_type": "topic", "quiz_number": "1.1.1"},
            {"text": "Quiz : 1.1.1 Basic Concept", "item_type": "quiz", "quiz_number": "1.1.1"},
        ]
        ordered_interleaved = OSOrchestrator.build_sequential_list(
            unordered, include_assessments=True, topics_first=False
        )
        self.assertEqual(
            [(it["item_type"], it["quiz_number"]) for it in ordered_interleaved],
            [
                ("topic", "1.1.1"),
                ("quiz", "1.1.1"),
                ("topic", "1.1.2"),
                ("quiz", "1.1.2"),
                ("topic", "1.1.5"),
                ("quiz", "1.1.5"),
                ("feedback", None),
                ("assessment", None),
            ],
        )

        ordered_topics_first = OSOrchestrator.build_sequential_list(
            unordered, include_assessments=True, topics_first=True
        )
        self.assertEqual(
            [(it["item_type"], it["quiz_number"]) for it in ordered_topics_first],
            [
                ("topic", "1.1.1"),
                ("topic", "1.1.2"),
                ("topic", "1.1.5"),
                ("quiz", "1.1.1"),
                ("quiz", "1.1.2"),
                ("quiz", "1.1.5"),
                ("feedback", None),
                ("assessment", None),
            ],
        )

    def test_detect_page_load_error_cases(self):
        err_lines = [OcrLine(text="This site can't be reached", x=100, y=100, w=250, h=20)]
        self.assertIsNotNone(detect_page_load_error(err_lines))

        timeout_lines = [OcrLine(text="504 Gateway Time-out", x=100, y=100, w=200, h=20)]
        self.assertIsNotNone(detect_page_load_error(timeout_lines))

        blank_img = Image.new("RGB", (600, 400), (245, 245, 245))
        self.assertEqual(detect_page_load_error([], image=blank_img), "blank page")
        self.assertIsNone(detect_page_load_error([], image=blank_img, allow_blank=True))
        self.assertIsNotNone(detect_page_load_error(timeout_lines, image=blank_img, allow_blank=True))

        ok_lines = [
            OcrLine(text="1.1.1 Basic Concept", x=100, y=100, w=200, h=20),
            OcrLine(text="Learning content body paragraph", x=100, y=140, w=300, h=20),
            OcrLine(text="Mark as done", x=100, y=220, w=120, h=20),
        ]
        self.assertIsNone(detect_page_load_error(ok_lines, image=blank_img))

    def test_submit_quiz_flow_repairs_after_warning_never_blind_submits(self):
        events = []

        class FakeDash:
            def log_warning(self, msg):
                events.append(("warn", msg))

        class FakeMoodle:
            def __init__(self):
                self.modal_calls = 0

            async def is_summary_page(self):
                return True

            async def check_summary_page(self):
                return {"all_answered": True, "unanswered_count": 0, "unanswered_numbers": []}

            async def click_submit_all(self):
                events.append(("submit_all",))
                return True

            async def handle_confirmation_modal(self, force_submit=False):
                self.modal_calls += 1
                events.append(("modal", force_submit))
                return "warning" if self.modal_calls == 1 else "submitted"

            async def click_return_to_attempt(self):
                events.append(("return_to_attempt",))
                return True

        class FakeQuizSolver:
            async def solve_quiz_pages(self, **kwargs):
                events.append(("re_solve", kwargs.get("quiz_num")))
                return True, ["Q1"]

        orch = OSOrchestrator.__new__(OSOrchestrator)
        orch.dashboard = FakeDash()
        orch.moodle = FakeMoodle()
        orch.quiz_solver = FakeQuizSolver()

        asyncio.run(orch._submit_quiz_flow("1.1.4"))
        # Must return_to_attempt and re_solve AFTER warning modal, never force_submit immediately
        self.assertIn(("return_to_attempt",), events)
        self.assertIn(("re_solve", "1.1.4"), events)
        self.assertEqual(events[-1], ("modal", False))


class TestWebDashboard(unittest.TestCase):
    def test_web_mirror_dashboard_serves_html_live_state_and_screenshots(self):
        from src_os.web_dashboard import WebMirrorDashboard

        dash = WebMirrorDashboard(port=0, enable_terminal=False)
        url = dash.start_web()
        self.addCleanup(dash.stop_web)
        self.assertTrue(url.startswith("http://127.0.0.1:"))

        dash.set_course("CSE433")
        dash.set_module("Module 2")
        dash.set_status("SOLVING", "▶")
        dash.set_quiz("📝 1.1.4 Green Data Centers", 7, 56)
        dash.set_question("What uses small amounts in bulbs?", 2, 2)
        dash.set_answer("C | Mercury", 0.90)
        dash.set_gemini_reply("Q1: D | PDAs\nQ2: C | Mercury")
        dash.set_queue(
            [{"quiz_number": "1.1.4", "item_type": "topic", "text": "1.1.4 Green Data Centers"}],
            current_index=0,
        )
        dash.log_success("Quiz 1.1.4 PASSED (100%)")

        with urllib.request.urlopen(f"{url}/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")
            self.assertIn("Quiz Solver", html)

        with urllib.request.urlopen(f"{url}/api/state", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["course_code"], "CSE433")
            self.assertEqual(data["module_name"], "Module 2")
            self.assertEqual(data["status"], "SOLVING")
            self.assertEqual(data["current_answer"], "C | Mercury")
            self.assertIn("Q2: C | Mercury", data["last_gemini_reply"])
            self.assertEqual(len(data["queue_items"]), 1)
            self.assertTrue(any("Quiz 1.1.4 PASSED" in line for line in data["activity_log"]))

        # Latest screenshot endpoint serves valid PNG (if screenshots exist) or 404 cleanly
        shots = list(SHOTS.glob("*.png"))
        if shots:
            with urllib.request.urlopen(f"{url}/api/latest-screenshot", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "image/png")

        # Path traversal attempt must never return a file outside SCREENSHOTS_DIR
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(f"{url}/api/screenshot?name=../../config/credentials.yaml", timeout=5)
        self.assertEqual(ctx.exception.code, 404)

    def test_multi_tab_topic_retry_closes_failed_tab_reopens_from_main(self):
        actions = []
        topics = [
            {"item_type": "topic", "quiz_number": "1.1.1", "text": "1.1.1 Basic Concept"},
            {"item_type": "topic", "quiz_number": "1.1.2", "text": "1.1.2 Green Building"},
            {"item_type": "topic", "quiz_number": "1.1.3", "text": "1.1.3 Green Hardware"},
        ]

        class FakeBrowser:
            def __init__(self):
                self.tab = 1

            async def switch_to_tab(self, index):
                self.tab = index
                actions.append(("switch_tab", index))

            async def close_current_tab(self):
                actions.append(("close_tab", self.tab))
                self.tab = 1

            async def reload_quiz(self, *args, **kwargs):
                actions.append(("RELOAD_FORBIDDEN",))

            async def scroll_to_top(self):
                pass

            async def scroll_down(self, *args, **kwargs):
                pass

            async def wait_for_page_load(self, *args, **kwargs):
                return True

        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.browser = FakeBrowser()
        moodle.dashboard = None
        moodle._recovering_session = False

        tab_calls = {}

        async def fake_open_via_ctrl_click(items, module_num, on_state=None):
            actions.append(("ctrl_click_batch", [i["quiz_number"] for i in items]))
            return list(items)

        async def fake_inspect_tab(module_num, remaining_items):
            item = remaining_items[0]
            qnum = item["quiz_number"]
            tab_calls[qnum] = tab_calls.get(qnum, 0) + 1
            # 1.1.1 fails BOTH Pass 1 and Pass 2 batch retry -> falls back to Pass 3 single-tab
            if qnum == "1.1.1":
                return None, "page_load_error: ERR_TIMED_OUT"
            # 1.1.2 fails Pass 1 -> succeeds in Pass 2 batch retry (never hits single-tab)
            if qnum == "1.1.2" and tab_calls[qnum] == 1:
                return None, "page_load_error: blank page"
            return item, None

        async def fake_read(qnum, text, module_num):
            actions.append(("read_done", qnum))
            return f"Study notes for {qnum} " * 5, True

        async def fake_open_single(item, module_num):
            actions.append(("reopen_from_main", item["quiz_number"]))
            return True

        async def fake_go_back(*args, **kwargs):
            actions.append(("go_back",))

        moodle.open_module_page = lambda m: asyncio.sleep(0, result=True)
        moodle._ctrl_click_topic_batch = fake_open_via_ctrl_click
        moodle._inspect_topic_tab = fake_inspect_tab
        moodle.read_and_complete_topic = fake_read
        moodle.open_item = fake_open_single
        moodle.browser.go_back = fake_go_back

        res = asyncio.run(moodle.open_topics_multi_tab(topics, module_num=2, batch_size=5))
        self.assertEqual(len(res), 3)
        self.assertNotIn(("RELOAD_FORBIDDEN",), actions)
        self.assertIn(("close_tab", 2), actions)
        # Pass 1 opened all 3; Pass 2 retried failed [1.1.1, 1.1.2] in batch before single-tab
        self.assertIn(("ctrl_click_batch", ["1.1.1", "1.1.2", "1.1.3"]), actions)
        self.assertIn(("ctrl_click_batch", ["1.1.1", "1.1.2"]), actions)
        # 1.1.2 recovered in batch retry so only 1.1.1 fell back to single-tab Main Tab
        self.assertNotIn(("reopen_from_main", "1.1.2"), actions)
        self.assertIn(("reopen_from_main", "1.1.1"), actions)
        self.assertIn(("read_done", "1.1.1"), actions)
        self.assertIn(("read_done", "1.1.2"), actions)
        self.assertIn(("read_done", "1.1.3"), actions)

    def test_topic_tab_waits_for_blank_and_closes_only_on_timeout_or_error(self):
        from PIL import ImageDraw

        blank = Image.new("RGB", (1000, 700), (248, 248, 248))
        loaded = Image.new("RGB", (1000, 700), (255, 255, 255))
        ImageDraw.Draw(loaded).rectangle([200, 100, 900, 500], outline=(30, 60, 120), width=3)

        item = {"item_type": "topic", "quiz_number": "1.1.6", "text": "1.1.6 Data Strategy"}

        class FakeBrowser:
            def __init__(self, states):
                self.states = list(states)
                self.idx = 0

            async def wait_for_page_load(self, *args, **kwargs):
                return True

            async def capture_and_ocr(self):
                i = min(self.idx, len(self.states) - 1)
                self.idx += 1
                img, lines = self.states[i]
                return img, (0, 0, img.width, img.height), lines

        ok_lines = [
            OcrLine("1.1.6 Data Strategy", 240, 140, 260, 20),
            OcrLine("Topic notes loaded completely", 240, 200, 320, 20),
            OcrLine("Mark as done", 240, 280, 120, 20),
        ]

        # 1) Blank first two checks -> loads on 3rd check without failing
        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.dashboard = None
        moodle._recovering_session = False
        self.assertGreaterEqual(OSMoodleController.TOPIC_LOAD_MAX_WAIT_SECONDS, 300.0)
        moodle.topic_load_max_wait = 1.5
        moodle.topic_load_poll_interval = 0.01
        moodle.browser = FakeBrowser([(blank, []), (blank, []), (loaded, ok_lines)])
        matched, err = asyncio.run(moodle._inspect_topic_tab(2, [item]))
        self.assertIsNone(err)
        self.assertEqual(matched["quiz_number"], "1.1.6")

        # 2) Explicit on-screen error fails immediately
        moodle.browser = FakeBrowser([(blank, [OcrLine("ERR_TIMED_OUT", 240, 200, 180, 20)])])
        matched, err = asyncio.run(moodle._inspect_topic_tab(2, [item]))
        self.assertIsNone(matched)
        self.assertIn("err_timed_out", err)

        # 3) Always blank beyond deadline closes cleanly
        moodle.topic_load_max_wait = 0.05
        moodle.browser = FakeBrowser([(blank, [])])
        matched, err = asyncio.run(moodle._inspect_topic_tab(2, [item]))
        self.assertIsNone(matched)
        self.assertIn("blank page", err)

    def test_quiz_116_stem_ignores_fake_widgets_and_improves_prompt(self):
        from PIL import ImageDraw

        img = Image.new("RGB", (1400, 800), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        # Simulate dark "If" glyph inside question stem (x=601..609, y=262..276) directly left of stem
        draw.rectangle([601, 262, 609, 276], fill=(35, 35, 35))
        # Simulate 4 aligned Moodle radio circles at x=612..624
        for ry in (310, 344, 376, 409):
            draw.ellipse([610, ry, 623, ry + 13], outline=(40, 40, 40), width=2)

        lines = [
            OcrLine("Question 1", 461, 250, 60, 14),
            OcrLine("Not yet answered", 461, 276, 65, 14),
            OcrLine("If you buy thin clients,", 601, 262, 147, 14),
            OcrLine("can be used to connect your thin clients to the server.", 843, 262, 364, 14),
            OcrLine("Desktop Server", 659, 310, 102, 14),
            OcrLine("Remote Desktop", 659, 344, 108, 13),
            OcrLine("Desktop Client", 659, 376, 96, 14),
            OcrLine("None of these", 659, 409, 93, 11),
            OcrLine("Finish attempt", 1200, 720, 120, 24),
        ]
        blocks = extract_visible_questions(lines, (0, 0, 1400, 800), image=img)
        self.assertEqual(len(blocks), 1)
        self.assertIn("If you buy thin clients", blocks[0].question_text)
        self.assertEqual(len(blocks[0].option_lines), 4)
        self.assertEqual(blocks[0].option_lines[0].text, "Desktop Server")

        prompt = OSQuizSolver._build_vision_prompt("Q1, Q2", "Use the reference study file.")
        self.assertIn("Q1, Q2", prompt)
        self.assertNotIn("ONLY question(s): Q2", prompt)

    def test_summary_without_digit_and_module_rejects_quiz_breadcrumb(self):
        # Summary row says "Not yet answered" even if OCR dropped "1"
        class FakeBrowser:
            async def scroll_to_top(self):
                pass

            async def scroll_down(self, *args, **kwargs):
                pass

            async def capture_and_ocr(self, label=None):
                img = Image.new("RGB", (1400, 800), (255, 255, 255))
                lines = [
                    OcrLine("Summary of attempt", 400, 200, 200, 24),
                    OcrLine("Not yet answered", 857, 440, 130, 18),
                    OcrLine("2", 470, 489, 12, 14),
                    OcrLine("Answer saved", 856, 490, 110, 18),
                    OcrLine("Submit all and finish", 600, 620, 180, 28),
                ]
                return img, (0, 0, 1400, 800), lines

        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.browser = FakeBrowser()
        summary = asyncio.run(moodle.check_summary_page())
        self.assertFalse(summary["all_answered"])

        # Quiz attempt page carrying "#Module 2" breadcrumb must NEVER be mistaken for Module 2 page
        quiz_lines = [
            OcrLine('Green computing / #Module 2 : "GREEN ASSETS" / Quiz : 1.1.6', 420, 95, 520, 16),
            OcrLine("Quiz : 1.1.6 Data Strategy", 440, 130, 280, 24),
            OcrLine("Quiz navigation", 1560, 210, 140, 20),
            OcrLine("Finish attempt", 1563, 281, 110, 16),
        ]
        self.assertFalse(OSMoodleController._is_on_module_page(2, (0, 0, 1920, 1080), quiz_lines))

    def test_gemini_vision_ignores_stale_reply_and_searching_placeholder(self):
        from unittest.mock import patch

        helper = GeminiVisionHelper.__new__(GeminiVisionHelper)
        helper.sel_stop = []
        helper.max_wait = 15

        self.assertTrue(GeminiVisionHelper._is_transient_gemini_text("Understood. Ready for your questions."))
        self.assertTrue(GeminiVisionHelper._is_transient_gemini_text("Searching the web"))
        self.assertFalse(GeminiVisionHelper._is_transient_gemini_text("Q1: D | Yes\nQ2: B | Policy Legislation"))

        states = [
            ("Understood. Ready for your questions.", 1),
            ("Searching the web", 2),
            ("Q1: D | Yes\nQ2: B | Policy Legislation", 2),
            ("Q1: D | Yes\nQ2: B | Policy Legislation", 2),
        ]
        idx = {"i": 0}

        class FakePage:
            async def query_selector_all(self, sel):
                cur = min(idx["i"], len(states) - 1)
                return [object()] * states[cur][1]

            async def query_selector(self, sel):
                return None

        async def fake_extract(page):
            cur = min(idx["i"], len(states) - 1)
            val = states[cur][0]
            idx["i"] += 1
            return val

        helper._extract_latest_response = fake_extract
        helper._clean_response = lambda s: s

        async def fast_sleep(_):
            return None

        with patch("src_os.gemini_vision.asyncio.sleep", side_effect=fast_sleep):
            out = asyncio.run(
                helper._wait_for_fresh_response(
                    FakePage(), prev_text="Understood. Ready for your questions.", prev_count=1
                )
            )
        self.assertIn("Q1: D | Yes", out)
        self.assertIn("Q2: B | Policy Legislation", out)

    def test_solve_visible_batch_refreshes_coords_on_shift_and_skips_fallback_cache(self):
        from unittest.mock import patch
        from src_os.os_quiz import VisibleQuestion

        img = Image.new("RGB", (1400, 900), (255, 255, 255))
        # Q2 shifted +40px down after Q1 got clicked ('Clear my choice' appeared)
        shifted_lines = [
            OcrLine("Question 2", 461, 593, 70, 14),
            OcrLine("Not yet answered", 461, 619, 65, 14),
            OcrLine("Step Task Forces does not include", 601, 610, 260, 14),
            OcrLine("a. Redesign", 630, 734, 90, 14),
            OcrLine("b. Policy Legislation", 630, 767, 130, 14),
            OcrLine("Finish attempt", 1200, 820, 120, 24),
        ]

        q1 = VisibleQuestion(
            q_num=1,
            y_top=240,
            y_bottom=460,
            already_saved=False,
            question_text="The Policy & Legislation of StEP program deals with...",
            option_lines=[OcrLine("a. No", 630, 310, 50, 14), OcrLine("d. Yes", 630, 409, 50, 14)],
            widget_points={},
        )
        q2_initial = VisibleQuestion(
            q_num=2,
            y_top=550,
            y_bottom=750,
            already_saved=False,
            question_text="Step Task Forces does not include",
            option_lines=[
                OcrLine("a. Redesign", 630, 694, 90, 14),
                OcrLine("b. Policy Legislation", 630, 727, 130, 14),
            ],
            widget_points={},
        )

        clicks = []
        cached_calls = []

        class FakeMem:
            answer_cache = {"empty_bad": {"question": ""}}

            def get_cached_answer(self, q):
                return None

            def cache_answer(self, *args):
                cached_calls.append(args)

        class FakeBrowser:
            def focus_quiz(self):
                return True

            async def get_gemini_page(self):
                return object()

            async def capture_and_ocr(self, label=None):
                return img, (0, 0, 1400, 900), shifted_lines

        class FakeGemini:
            async def ask_with_screenshot(self, page, path, prompt):
                return "Q1: D | Yes\nQ2: B | Policy Legislation"

        solver = OSQuizSolver(None, FakeBrowser(), None, FakeGemini(), FakeMem(), dashboard=None)

        async def no_delay(*args, **kwargs):
            return None

        def rec_click(x, y):
            clicks.append((x, y))

        with patch("src_os.os_quiz.question_jitter_delay", side_effect=no_delay), \
             patch("src_os.os_quiz.click_at", side_effect=rec_click), \
             patch("src_os.os_quiz.asyncio.sleep", side_effect=no_delay):
            solved = asyncio.run(solver._solve_visible_batch([q1, q2_initial], "shot.png", True, False, ""))

        self.assertEqual(solved, {1, 2})
        # Empty corrupted cache entry was purged automatically
        self.assertNotIn("empty_bad", solver.memory.answer_cache)
        # Q2 click must land on shifted y (~774, NOT stale pre-click y~734!)
        self.assertEqual(len(clicks), 2)
        self.assertGreater(clicks[1][1], 750)
        self.assertEqual(len(solver.last_selections), 2)
        self.assertIn("Yes", solver.last_selections[0]["selected"])

        # Fallback guesses when Gemini returns empty must NEVER click blind Option A or write to answer_cache (O-09)
        cached_calls.clear()
        clicks.clear()
        solver.gemini.ask_with_screenshot = lambda *args, **kwargs: asyncio.sleep(0, result="")
        with patch("src_os.os_quiz.question_jitter_delay", side_effect=no_delay), \
             patch("src_os.os_quiz.click_at", side_effect=rec_click), \
             patch("src_os.os_quiz.asyncio.sleep", side_effect=no_delay):
            solved_empty = asyncio.run(solver._solve_visible_batch([q1], "shot.png", True, False, ""))
        self.assertEqual(solved_empty, set())
        self.assertEqual(clicks, [])
        self.assertEqual(cached_calls, [])

    def test_orchestrator_retry_sends_prior_wrong_selections_and_disables_cache(self):
        seen_calls = []

        class FakeCfg:
            def get(self, key, default=None):
                return {"quiz.max_reattempts": 1, "quiz.min_pass_grade": 50}.get(key, default)

        class FakeDash:
            def quiz_completed(self, passed):
                pass

            def log_success(self, msg):
                pass

            def log_warning(self, msg):
                pass

        class FakeMem:
            def save_quiz_result(self, *args):
                pass

            def invalidate_cached_answers(self, qs):
                pass

        class FakeMoodle:
            def __init__(self):
                self.grades = [0.0, 100.0]

            async def click_attempt_quiz(self):
                return True

            async def extract_grade(self):
                g = self.grades.pop(0)
                return {"grade_percentage": g, "marks": f"{g/50:.2f}/2.00"}

        class FakeQuizSolver:
            def __init__(self):
                self.last_selections = []

            async def solve_quiz_pages(self, **kwargs):
                seen_calls.append(kwargs)
                self.last_selections = [
                    {"q_num": 1, "question": "Step Task Forces", "selected": "A: Redesign"}
                ]
                return True, ["Step Task Forces"]

        orch = OSOrchestrator.__new__(OSOrchestrator)
        orch.config = FakeCfg()
        orch.dashboard = FakeDash()
        orch.memory = FakeMem()
        orch.moodle = FakeMoodle()
        orch.quiz_solver = FakeQuizSolver()
        orch._total_questions = 0
        orch._prepare_gemini_context = lambda mod_num: asyncio.sleep(0, result="Use uploaded study file.")
        orch._submit_quiz_flow = lambda qn, pp="": asyncio.sleep(0)

        passed = asyncio.run(orch._solve_single_quiz({"quiz_number": "2.1.5"}, mod_num=2))
        self.assertTrue(passed)
        self.assertEqual(len(seen_calls), 2)
        self.assertTrue(seen_calls[0]["allow_cache"])
        self.assertFalse(seen_calls[1]["allow_cache"])
        self.assertIn("scored 0.0%", seen_calls[1]["screenshot_only_prompt_prefix"])
        self.assertIn("A: Redesign", seen_calls[1]["screenshot_only_prompt_prefix"])

    def test_gemini_vision_rejects_error_text_and_never_clicks_stop_button(self):
        err_samples = [
            "Gemini said\nYou stopped this response",
            "Gemini said\n\nI seem to be encountering an error. Can I try something else for you?",
            "I encountered an error doing what you asked. Could you try again?",
            "I'm having a hard time fulfilling your request. Can I help you with something else instead?",
            "Sorry, something went wrong. Please try your request again.",
        ]
        for msg in err_samples:
            self.assertTrue(GeminiVisionHelper._is_gemini_error_text(msg), msg)
            self.assertEqual(parse_vision_answers(msg, [2]), {})

        # Partial real answer even with trailing stop notice must still count as parsed
        self.assertFalse(GeminiVisionHelper._is_gemini_error_text("Q1: D | 50\nQ2: C | Neon"))

        # _click_send must NEVER click a button whose aria-label says Stop
        helper = GeminiVisionHelper.__new__(GeminiVisionHelper)
        helper.sel_send = [".send-button", "button[aria-label*='Send' i]"]
        clicked = []

        class FakeBtn:
            def __init__(self, name, label):
                self.name = name
                self.label = label

            async def is_enabled(self):
                return True

            async def get_attribute(self, attr):
                return self.label if attr == "aria-label" else ""

            async def inner_text(self):
                return ""

            async def click(self):
                clicked.append(self.name)

        class FakePage:
            async def wait_for_selector(self, sel, timeout=5000, state="visible"):
                if sel == ".send-button":
                    return FakeBtn("stop_btn", "Stop generating response")
                return FakeBtn("send_btn", "Send message")

            @property
            def keyboard(self):
                raise AssertionError("keyboard Enter should not be needed when real Send button exists")

        ok = asyncio.run(helper._click_send(FakePage()))
        self.assertTrue(ok)
        self.assertEqual(clicked, ["send_btn"])

    def test_post_mark_verification_detects_slip_and_remarks_target_option(self):
        from PIL import ImageDraw
        from unittest.mock import patch

        def make_quiz_img(selected_idx: int):
            im = Image.new("RGB", (1400, 900), (235, 250, 249))
            d = ImageDraw.Draw(im)
            ys = [550, 583, 616, 649]
            for idx, ry in enumerate(ys):
                d.ellipse([610, ry - 7, 623, ry + 6], outline=(55, 65, 80), width=2)
                if idx == selected_idx:
                    d.ellipse([613, ry - 4, 620, ry + 3], fill=(40, 50, 70))
            return im

        wrong_img = make_quiz_img(selected_idx=0)  # Slipped on A instead of B!
        right_img = make_quiz_img(selected_idx=1)  # Fixed on B!

        self.assertTrue(_is_widget_selected(wrong_img, 0, 0, 616, 550))
        self.assertFalse(_is_widget_selected(wrong_img, 0, 0, 616, 583))

        ocr_lines = [
            OcrLine("Question 2", 461, 470, 70, 14),
            OcrLine("Not yet answered", 461, 496, 65, 14),
            OcrLine("Step Task Forces does not include", 601, 485, 260, 14),
            OcrLine("Redesign", 659, 543, 90, 14),
            OcrLine("Policy Legislation", 659, 576, 130, 14),
            OcrLine("Recycle", 659, 609, 75, 14),
            OcrLine("Research", 659, 642, 80, 14),
            OcrLine("Finish attempt", 1200, 820, 120, 24),
        ]

        shots = [wrong_img, right_img]
        clicks = []

        class FakeBrowser:
            def focus_quiz(self):
                return True

            async def capture_and_ocr(self, label=None):
                im = shots.pop(0) if len(shots) > 1 else shots[0]
                return im, (0, 0, 1400, 900), ocr_lines

        solver = OSQuizSolver(None, FakeBrowser(), None, None, None, dashboard=None)

        async def no_sleep(_):
            return None

        with patch("src_os.os_quiz.click_at", side_effect=lambda x, y: clicks.append((x, y))), \
             patch("src_os.os_quiz.asyncio.sleep", side_effect=no_sleep):
            verified = asyncio.run(
                solver._verify_and_repair_marked_answers(
                    {2: [{"letter": "B", "text": "Policy Legislation"}]},
                    expected_qnums=[2],
                )
            )

        self.assertEqual(verified, {2})
        self.assertEqual(len(clicks), 1)
        self.assertLess(abs(clicks[0][1] - 583), 6)

    def test_solve_visible_batch_falls_back_to_ocr_text_when_vision_errors(self):
        from unittest.mock import patch
        from src_os.os_quiz import VisibleQuestion

        img = Image.new("RGB", (1400, 900), (255, 255, 255))
        lines = [
            OcrLine("Question 1", 461, 250, 70, 14),
            OcrLine("Not yet answered", 461, 276, 65, 14),
        ]
        q1 = VisibleQuestion(
            q_num=1,
            y_top=240,
            y_bottom=460,
            already_saved=False,
            question_text="The Policy & Legislation of StEP program deals with...",
            option_lines=[
                OcrLine("a. No", 630, 310, 50, 14),
                OcrLine("d. Yes", 630, 409, 50, 14),
            ],
            widget_points={},
        )
        clicks = []
        text_prompts = []

        class FakeMem:
            answer_cache = {}
            def get_cached_answer(self, q):
                return None
            def cache_answer(self, *args):
                pass

        class FakeBrowser:
            def focus_quiz(self):
                return True
            async def get_gemini_page(self):
                return object()
            async def capture_and_ocr(self, label=None):
                return img, (0, 0, 1400, 900), lines

        class FakeGemini:
            async def ask_with_screenshot(self, page, path, prompt):
                return ""

            async def ask_question_with_prompt(self, page, prompt):
                text_prompts.append(prompt)
                return "Q1: B | Yes"

        solver = OSQuizSolver(None, FakeBrowser(), None, FakeGemini(), FakeMem(), dashboard=None)

        async def no_delay(*args, **kwargs):
            return None

        with patch("src_os.os_quiz.question_jitter_delay", side_effect=no_delay), \
             patch("src_os.os_quiz.click_at", side_effect=lambda x, y: clicks.append((x, y))), \
             patch("src_os.os_quiz.asyncio.sleep", side_effect=no_delay):
            solved = asyncio.run(solver._solve_visible_batch([q1], "shot.png", True, False, ""))

        self.assertEqual(solved, {1})
        self.assertEqual(len(text_prompts), 1)
        self.assertIn("The Policy & Legislation of StEP program deals with", text_prompts[0])
        self.assertEqual(clicks[0][1], 409 + 7)  # Option d. Yes!

    def test_quiz_multi_tab_5_then_3_then_1_flow(self):
        actions = []
        quizzes = [
            {"item_type": "quiz", "quiz_number": f"1.1.{i}", "text": f"Quiz : 1.1.{i}"}
            for i in range(1, 7)
        ]

        class FakeBrowser:
            def __init__(self):
                self.tab = 1

            async def switch_to_tab(self, index):
                self.tab = index

            async def close_current_tab(self):
                actions.append(("close_tab", self.tab))
                self.tab = 1

            async def go_back(self, *args, **kwargs):
                pass

        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.browser = FakeBrowser()
        moodle.dashboard = None
        moodle._recovering_session = False

        tab_attempts = {}

        async def fake_ctrl_click(items, module_num, on_state=None, inline_fn=None):
            actions.append(("ctrl_click_batch", [i["quiz_number"] for i in items]))
            return list(items)

        async def fake_inspect(module_num, remaining_items):
            it = remaining_items[0]
            qn = it["quiz_number"]
            tab_attempts[qn] = tab_attempts.get(qn, 0) + 1
            # Pass 1: 1.1.1..1.1.4 fail (4 failed -> must retry as batches [3, 1]); 1.1.5, 1.1.6 load ok
            if tab_attempts[qn] == 1 and qn in {"1.1.1", "1.1.2", "1.1.3", "1.1.4"}:
                return None, "page_load_error: blank page"
            # Pass 2: 1.1.1 still fails in 3-tab batch -> falls back to Pass 3 1-by-1
            if tab_attempts[qn] == 2 and qn == "1.1.1":
                return None, "page_load_error: ERR_TIMED_OUT"
            return it, None

        async def fake_solve_loaded(item):
            actions.append(("solved_quiz", item["quiz_number"]))
            return True, True

        async def fake_open_single(item, module_num):
            actions.append(("reopen_from_main", item["quiz_number"]))
            return True

        moodle.open_module_page = lambda m: asyncio.sleep(0, result=True)
        moodle._ctrl_click_topic_batch = fake_ctrl_click
        moodle._inspect_topic_tab = fake_inspect
        moodle.open_item = fake_open_single

        res = asyncio.run(
            moodle.open_quizzes_multi_tab(
                quizzes,
                module_num=2,
                process_fn=fake_solve_loaded,
                batch_size=5,
                retry_batch_size=3,
            )
        )
        batches = [a[1] for a in actions if a[0] == "ctrl_click_batch"]
        # Pass 1: [5, 1]; Pass 2 failed 4 retried in batches of [3, 1]; Pass 3: only 1.1.1 single-tab!
        self.assertEqual(
            batches,
            [
                ["1.1.1", "1.1.2", "1.1.3", "1.1.4", "1.1.5"],
                ["1.1.6"],
                ["1.1.1", "1.1.2", "1.1.3"],
                ["1.1.4"],
            ],
        )
        reopens = [a[1] for a in actions if a[0] == "reopen_from_main"]
        self.assertEqual(reopens, ["1.1.1"])
        self.assertEqual(len([r for r in res if r[2]]), 6)

    def test_orchestrator_run_queue_batches_quizzes_5_then_3_then_1(self):
        calls = []

        class FakeDash:
            def set_status(self, *args): pass
            def set_quiz(self, *args): pass
            def log_success(self, *args): pass
            def log_error(self, *args): pass
            async def update(self): pass

        class FakeMoodle:
            async def wait_if_captcha(self): pass

            async def open_topics_multi_tab(self, items, mod_num, batch_size=5, retry_batch_size=3, on_state=None):
                calls.append(("topics", len(items), batch_size, retry_batch_size))
                return [(it, "clean notes " * 5, True) for it in items]

            async def open_quizzes_multi_tab(
                self, items, mod_num, process_fn=None, batch_runner_fn=None, batch_size=5, retry_batch_size=3, on_state=None
            ):
                calls.append(("quizzes", len(items), batch_size, retry_batch_size))
                out = []
                for it in items:
                    payload, ok = await process_fn(it)
                    out.append((it, payload, ok))
                return out

        class FakeQuizSolver:
            async def complete_feedback_form(self):
                return True

        orch = OSOrchestrator.__new__(OSOrchestrator)
        orch._running = True
        orch.dashboard = FakeDash()
        orch.moodle = FakeMoodle()
        orch.quiz_solver = FakeQuizSolver()
        orch._accumulated_content = ""
        orch._topics_scraped = 0
        orch._total_content = 0
        orch._total_quizzes = 0
        orch._solve_single_quiz = lambda item, mod_num, **kwargs: asyncio.sleep(0, result=True)

        queue = [
            {"item_type": "topic", "quiz_number": "1.1.1", "text": "Topic 1"},
            {"item_type": "quiz", "quiz_number": "1.1.1", "text": "Quiz 1"},
            {"item_type": "quiz", "quiz_number": "1.1.2", "text": "Quiz 2"},
        ]
        asyncio.run(orch._run_queue(queue, mod_num=2))
        self.assertEqual(calls[0], ("topics", 1, 5, 3))
        self.assertEqual(calls[1][:4], ("quizzes", 2, 5, 3))
        self.assertEqual(orch._total_quizzes, 2)

    def test_quiz_6_stage_batch_pipeline_open_start_scrape_mark_submit_grade_close(self):
        events = []

        class FakeBrowser:
            def __init__(self):
                self.tab = 1

            async def switch_to_tab(self, index):
                self.tab = index

            async def close_current_tab(self):
                events.append(("close_tab", self.tab))
                self.tab = 1

            async def wait_for_page_load(self, *args, **kwargs):
                return True

            async def go_back(self, *args, **kwargs):
                pass

        class FakeDash:
            def set_status(self, *args): pass
            def set_quiz(self, *args): pass
            def quiz_completed(self, passed): pass
            def log_success(self, *args): pass
            def log_warning(self, *args): pass
            def log_error(self, *args): pass
            def set_queue(self, *args, **kwargs): pass
            def mark_queue_item(self, *args): pass
            async def update(self): pass

        class FakeCfg:
            def get(self, key, default=None):
                return {"quiz.max_reattempts": 1, "quiz.min_pass_grade": 50}.get(key, default)

        class FakeMem:
            def save_quiz_result(self, *args): pass
            def invalidate_cached_answers(self, *args): pass

        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.browser = FakeBrowser()
        moodle.dashboard = None
        moodle._recovering_session = False
        moodle._multi_tab_supported = True

        quizzes = [
            {"item_type": "quiz", "quiz_number": "1.1.1", "text": "Quiz 1.1.1"},
            {"item_type": "quiz", "quiz_number": "1.1.2", "text": "Quiz 1.1.2"},
        ]

        async def fake_ctrl_click(items, mod_num, on_state=None, inline_fn=None):
            events.append(("open_batch", [i["quiz_number"] for i in items]))
            return list(items)

        async def fake_inspect(mod_num, rem):
            return rem[0], None

        async def fake_click_attempt(wait_for_load=True):
            events.append(("start", moodle.browser.tab))
            return True

        async def fake_scrape(quiz_num, allow_cache=True, cross_verify=False, screenshot_only_prompt_prefix=""):
            events.append(("scrape_gemini", moodle.browser.tab, quiz_num))
            return {"pending": [], "specs_by_q": {}, "from_cache_qs": set(), "from_fallback_qs": set(), "at_bottom": True}

        async def fake_mark_finish(quiz_num, scraped, allow_cache=True, cross_verify=False, screenshot_only_prompt_prefix=""):
            events.append(("mark_verify_finish", moodle.browser.tab, quiz_num))
            return True, ["Question text"]

        async def fake_is_summary():
            return True

        async def fake_check_summary():
            return {"all_answered": True, "unanswered_count": 0, "unanswered_numbers": []}

        async def fake_submit_all():
            events.append(("submit", moodle.browser.tab))
            return True

        async def fake_modal(force_submit=False, wait_for_result=True):
            events.append(("confirm_modal", moodle.browser.tab, wait_for_result))
            return "submitted"

        # First quiz fails Pass 1 with 0% -> triggers Pass 2 batch retry; second passes 100%
        grades = {"1.1.1": [0.0, 100.0], "1.1.2": [100.0]}

        async def fake_extract_grade_for_tab():
            # Tab 3 is 1.1.2 on Pass 1, Tab 2 is 1.1.1 on Pass 1 and Pass 2
            qn = "1.1.2" if moodle.browser.tab == 3 else "1.1.1"
            g = grades[qn].pop(0)
            events.append(("grade", moodle.browser.tab, qn, g))
            return {"grade_percentage": g, "marks": f"{g/50:.2f}/2.00"}

        moodle._ctrl_click_topic_batch = fake_ctrl_click
        moodle._inspect_topic_tab = fake_inspect
        moodle.wait_if_captcha = lambda: asyncio.sleep(0)
        moodle.click_attempt_quiz = fake_click_attempt
        moodle.is_summary_page = fake_is_summary
        moodle.check_summary_page = fake_check_summary
        moodle.click_submit_all = fake_submit_all
        moodle.handle_confirmation_modal = fake_modal
        moodle.extract_grade = fake_extract_grade_for_tab
        moodle.open_module_page = lambda m: asyncio.sleep(0, result=True)

        class FakeQuizSolver:
            last_selections = [{"q_num": 1, "question": "Q", "selected": "A: X"}]
            scrape_and_query_tab = staticmethod(fake_scrape)
            mark_tab_and_finish = staticmethod(fake_mark_finish)

        orch = OSOrchestrator.__new__(OSOrchestrator)
        orch._running = True
        orch.config = FakeCfg()
        orch.dashboard = FakeDash()
        orch.memory = FakeMem()
        orch.moodle = moodle
        orch.quiz_solver = FakeQuizSolver()
        orch._total_questions = 0
        orch._total_quizzes = 0
        orch._prepare_gemini_context = lambda mod_num, start_fresh=True: asyncio.sleep(0, result="Use file.")

        asyncio.run(orch._run_queue(quizzes, mod_num=2))

        # Verify strict Pass 1 lockstep stage ordering across tabs 2 & 3 BEFORE reverse close!
        pass1_idx_close3 = events.index(("close_tab", 3))
        pass1_idx_close2 = events.index(("close_tab", 2))
        self.assertLess(events.index(("open_batch", ["1.1.1", "1.1.2"])), events.index(("start", 2)))
        self.assertLess(events.index(("start", 3)), events.index(("scrape_gemini", 2, "1.1.1")))
        self.assertLess(events.index(("scrape_gemini", 3, "1.1.2")), events.index(("mark_verify_finish", 2, "1.1.1")))
        self.assertLess(events.index(("mark_verify_finish", 3, "1.1.2")), events.index(("submit", 2)))
        self.assertLess(events.index(("confirm_modal", 3, False)), pass1_idx_close3)
        self.assertLess(pass1_idx_close3, pass1_idx_close2)
        # Pass 2 retried failed 1.1.1 cleanly via Ctrl+Click batch!
        self.assertIn(("open_batch", ["1.1.1"]), events)
        self.assertEqual(orch._total_quizzes, 2)

    def test_build_sequential_list_and_unattended_multi_course_flags(self):
        from unittest.mock import patch
        import run_os

        sample = [
            {"item_type": "topic", "quiz_number": "1.1.1", "text": "Topic 1"},
            {"item_type": "quiz", "quiz_number": "1.1.1", "text": "Quiz 1"},
            {"item_type": "feedback", "quiz_number": None, "text": "Module 2 Feedback"},
            {"item_type": "assessment", "quiz_number": None, "text": "Module Assessment"},
        ]
        only_tq = OSOrchestrator.build_sequential_list(
            sample, include_assessments=False, include_feedbacks=False
        )
        self.assertEqual([i["item_type"] for i in only_tq], ["topic", "quiz"])

        with patch.object(
            sys,
            "argv",
            [
                "run_os.py",
                "--mode", "1",
                "--code", "CSIT120, CSIT127",
                "--modules", "2,3,4,5",
                "--no-assessment",
                "--no-feedback",
                "-y",
            ],
        ):
            args = run_os.parse_args()
            inputs = run_os.get_interactive_inputs(args)
        self.assertEqual(inputs["mode"], 1)
        self.assertEqual(inputs["courses"], ["CSIT120", "CSIT127"])
        self.assertEqual(inputs["modules"], [2, 3, 4, 5])
        self.assertFalse(inputs["include_assessment"])
        self.assertFalse(inputs["include_feedback"])

    def test_orchestrator_multi_course_unattended_skips_feedback_and_assessment(self):
        events = []

        class FakeDash:
            quizzes_passed = 0
            quizzes_failed = 0
            def set_mode(self, *args): pass
            def set_status(self, *args): pass
            def set_course(self, c): events.append(("dash_course", c))
            def set_module(self, m): events.append(("dash_mod", m))
            def log_warning(self, *args): pass
            async def update(self): pass

        class FakeGemini:
            def cleanup_context_files(self):
                events.append(("cleanup_context",))

        class FakeMem:
            def __init__(self):
                self.site_map = {}

            def get_site_map(self, k):
                return self.site_map.get(k)

            def save_all(self): pass
            def get_stats(self):
                return {}

        class FakeCleaner:
            def clear_module_content(self, mod_num):
                pass

        done_modules = set()

        class FakeMoodle:
            dashboard_url = "https://example.local"
            content_cleaner = FakeCleaner()

            async def find_and_open_course(self, code):
                done_modules.clear()
                events.append(("open_course", code))
                return True

            async def explore_modules(self, mods, force=False):
                events.append(("explore", list(mods)))
                for m in mods:
                    is_done = m in done_modules
                    orch.memory.site_map[f"module_{m}"] = {
                        "items": [
                            {"item_type": "topic", "quiz_number": f"{m}.1.1", "text": "Topic", "is_completed": is_done},
                            {"item_type": "quiz", "quiz_number": f"{m}.1.1", "text": "Quiz", "is_completed": is_done},
                            {"item_type": "feedback", "quiz_number": None, "text": "Feedback", "is_completed": False},
                            {"item_type": "assessment", "quiz_number": None, "text": "Assessment", "is_completed": False},
                        ]
                    }

        orch = OSOrchestrator.__new__(OSOrchestrator)
        orch._running = True
        orch.dashboard = FakeDash()
        orch.gemini = FakeGemini()
        orch.memory = FakeMem()
        orch.moodle = FakeMoodle()
        orch._accumulated_content = ""
        orch._topics_scraped = 0
        orch._total_content = 0
        orch._total_quizzes = 0
        orch._total_questions = 0
        orch._start_time = 0.0

        async def fake_startup(code):
            done_modules.clear()
            events.append(("startup", code))
            return True

        async def fake_run_queue(ordered, mod_num, **kwargs):
            done_modules.add(mod_num)
            events.append(("queue", mod_num, [i["item_type"] for i in ordered]))

        async def fake_run_assess(*args, **kwargs):
            events.append(("FORBIDDEN_ASSESSMENT",))

        async def fake_shutdown():
            events.append(("shutdown",))

        orch._startup = fake_startup
        orch._run_queue = fake_run_queue
        orch._run_assessments = fake_run_assess
        orch._shutdown = fake_shutdown
        orch._dash_call = lambda *args, **kwargs: None
        orch._finish_summary = lambda: None

        asyncio.run(
            orch.run_sequential(
                ["CSIT120", "CSIT127"],
                [2, 3],
                include_assessment=False,
                include_feedback=False,
            )
        )
        # Launches browser ONCE on CSIT120, switches directly to CSIT127, clears context between courses
        self.assertEqual([e for e in events if e[0] == "startup"], [("startup", "CSIT120")])
        self.assertIn(("open_course", "CSIT127"), events)
        self.assertIn(("cleanup_context",), events)
        self.assertNotIn(("FORBIDDEN_ASSESSMENT",), events)
        queues = [e for e in events if e[0] == "queue"]
        self.assertEqual(len(queues), 4)
        for _, _, types in queues:
            self.assertEqual(types, ["topic", "quiz"])


class LongRunResilienceAndVerificationTests(unittest.TestCase):
    """Tests for minimized bounds guard, h=32 radio widgets, Gemini filters, verification catch-up, & per-subject specs."""

    def test_capture_region_handles_minimized_or_inverted_bbox(self):
        from PIL import Image
        import src_os.os_vision as os_vision
        from src_os.os_browser import OSBrowserManager

        calls = []

        def fake_grab(bbox=None):
            calls.append(bbox)
            if bbox is not None:
                l, t, r, b = bbox
                if r <= l or b <= t:
                    raise ValueError("Coordinate 'right' is less than 'left'")
            return Image.new("RGB", (64, 64), (255, 255, 255))

        with patch.object(os_vision.ImageGrab, "grab", side_effect=fake_grab):
            img = os_vision.capture_region((-31992, -31994, -32000, -32000))
            self.assertEqual(img.size, (64, 64))
            img2 = os_vision.capture_region((500, 300, 490, 290))
            self.assertEqual(img2.size, (64, 64))

        mgr = OSBrowserManager(config=MagicMock())
        mgr.quiz_hwnd = 999
        rect_seq = [(-32000, -32000, -32000, -32000), (0, 0, 1920, 1080)]
        with (
            patch("src_os.os_browser.user32.IsIconic", side_effect=[1, 0]),
            patch("src_os.os_browser.focus_and_maximize") as mock_focus,
            patch(
                "src_os.os_browser.get_client_screen_rect",
                side_effect=lambda _h: rect_seq.pop(0) if len(rect_seq) > 1 else rect_seq[0],
            ),
        ):
            l, t, r, b = mgr.get_chrome_loading_strip_rect()
            self.assertGreater(r, l)
            self.assertGreater(b, t)
            mock_focus.assert_called_with(999)
            self.assertGreaterEqual(mock_focus.call_count, 1)

    def test_detect_focused_selected_radio_h32_and_preserves_options(self):
        from PIL import Image, ImageDraw
        from src_os.os_quiz import _detect_option_widgets, _is_widget_selected, extract_visible_questions
        from src_os.os_vision import OcrLine

        img = Image.new("RGB", (1400, 800), (231, 249, 248))
        draw = ImageDraw.Draw(img)
        ys = [315, 348, 381, 414]
        # Draw 3 normal unfocused radios (w=20, h=19) and 1 focused selected radio on option b (h=32 with blue focus ring + dark inner dot)
        for idx, cy in enumerate(ys):
            if idx == 1:
                # Blue focus border extending h=32 (cy-16 .. cy+15) + radio ring + dark filled inner dot
                draw.rounded_rectangle([602, cy - 16, 626, cy + 15], radius=4, outline=(26, 115, 232), width=2)
                draw.ellipse([606, cy - 9, 625, cy + 9], outline=(80, 90, 110), width=2)
                draw.ellipse([611, cy - 4, 620, cy + 4], fill=(60, 70, 90))
            else:
                draw.ellipse([606, cy - 9, 625, cy + 9], outline=(118, 118, 118), width=2)

        widgets = _detect_option_widgets(img, 0, 0, 595, 645, 250, 500)
        self.assertEqual(len(widgets), 4, f"Expected all 4 radios including h=32 focused radio, got {widgets}")
        self.assertTrue(_is_widget_selected(img, 0, 0, *widgets[1]))
        self.assertFalse(_is_widget_selected(img, 0, 0, *widgets[0]))

        # Also test OCR line preservation if WinOCR reads '@ b.' or missing one widget
        lines = [
            OcrLine("Question 1", x=450, y=240, w=100, h=18),
            OcrLine("Which is right?", x=595, y=250, w=200, h=20),
            OcrLine("O a. First", x=607, y=307, w=100, h=16),
            OcrLine("b. Second", x=640, y=340, w=110, h=16),
            OcrLine("O c. Third", x=607, y=373, w=100, h=16),
            OcrLine("O d. Fourth", x=607, y=406, w=110, h=16),
        ]
        blocks = extract_visible_questions(lines, (0, 0, 1400, 800), image=img)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(len(blocks[0].option_lines), 4)
        self.assertIn("b. Second", blocks[0].option_lines[1].text)

    def test_gemini_vision_filters_ready_png_and_uses_90s_wait(self):
        from src_os.gemini_vision import GeminiVisionHelper

        self.assertTrue(GeminiVisionHelper._is_transient_gemini_text("Ready. Send the first question."))
        self.assertTrue(GeminiVisionHelper._is_transient_gemini_text("Gemini said\n\nReady. Send your multiple-choice questions."))
        self.assertTrue(GeminiVisionHelper._is_transient_gemini_text("20261203_194535_431244_vision_q_2_2_2_p1_s0.png"))
        self.assertFalse(GeminiVisionHelper._is_transient_gemini_text("Q1: a | Terminal emulation"))

        helper = GeminiVisionHelper.__new__(GeminiVisionHelper)
        helper.max_wait = 45
        helper._extract_latest_response = AsyncMock(return_value="Ready. Send the first question.")
        helper._count_response_nodes = AsyncMock(return_value=1)
        helper._wait_until_not_generating = AsyncMock()
        helper._type_prompt = AsyncMock(return_value=True)
        helper._click_send = AsyncMock(return_value=True)
        helper._wait_for_fresh_response = AsyncMock(return_value="Q1: B | Answer")

        res = asyncio.run(helper.ask_question_with_prompt(MagicMock(), "Q1: test"))
        self.assertEqual(res, "Q1: B | Answer")
        helper._wait_for_fresh_response.assert_awaited_once()

    def test_is_on_module_page_and_summary_ignores_left_sidebar(self):
        from PIL import Image
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        # Module 3 subpage where cards scrolled slightly below viewport but right nav pill '#Module 2' & 'Course' exist
        bbox = (0, 0, 1920, 932)
        lines = [
            OcrLine("2.3.5 Topic", x=53, y=200, w=120, h=14),
            OcrLine("Course", x=530, y=437, w=50, h=14),
            OcrLine("Grades", x=610, y=437, w=50, h=14),
            OcrLine("#Module 3 : Constructor, Wrapper, String and Math Class", x=529, y=498, w=540, h=24),
            OcrLine("< #Module 2 : Package...", x=1470, y=506, w=140, h=14),
            OcrLine("#Module 4 : Interface >", x=1630, y=506, w=140, h=14),
        ]
        self.assertTrue(OSMoodleController._is_on_module_page(3, bbox, lines))

        # Summary page with left sidebar containing "Quiz : 2.1.2" on same Y as Question 1 "Not yet answered"
        sum_lines = [
            OcrLine("2.1.1 Intro", x=50, y=300, w=120, h=14),
            OcrLine("Quiz : 2.1.2 Data Comm", x=50, y=460, w=160, h=14),
            OcrLine("Summary of attempt", x=450, y=280, w=200, h=22),
            OcrLine("Question", x=470, y=360, w=80, h=16),
            OcrLine("1", x=470, y=460, w=16, h=16),
            OcrLine("Not yet answered", x=860, y=460, w=140, h=16),
            OcrLine("Submit all and finish", x=900, y=620, w=160, h=30),
        ]
        browser = MagicMock()
        browser.scroll_to_top = AsyncMock()
        browser.scroll_down = AsyncMock()
        browser.capture_and_ocr = AsyncMock(return_value=(Image.new("RGB", (1920, 932)), bbox, sum_lines))
        ctrl = OSMoodleController.__new__(OSMoodleController)
        ctrl.browser = browser

        summary = asyncio.run(ctrl.check_summary_page())
        self.assertFalse(summary["all_answered"])
        self.assertEqual(summary["unanswered_numbers"], [1])

    def test_verify_and_complete_course_and_module_error_isolation(self):
        events = []

        class FakeMem:
            def __init__(self):
                self.site_map = {}

            def get_site_map(self, key):
                return self.site_map.get(key)

            def get_stats(self):
                return {"total_quizzes": 0, "passed_quizzes": 0, "cached_answers": 0}

        mod3_scan_calls = [0]

        class FakeMoodle:
            def __init__(self, mem):
                self.mem = mem
                self.content_cleaner = MagicMock()
                self.browser = MagicMock()
                self.browser.switch_to_tab = AsyncMock()
                self.browser.focus_quiz = MagicMock()

            async def find_and_open_course(self, code):
                events.append(("open_course", code))
                return True

            async def explore_modules(self, mods, force=False):
                for m in mods:
                    if m == 2:
                        self.mem.site_map["module_2"] = {
                            "items": [{"item_type": "topic", "text": "2.1 T", "quiz_number": "2.1", "module_number": 2}]
                        }
                    elif m == 3:
                        mod3_scan_calls[0] += 1
                        done_first = mod3_scan_calls[0] >= 3
                        self.mem.site_map["module_3"] = {
                            "items": [
                                {"item_type": "topic", "text": "3.1 T", "quiz_number": "3.1", "module_number": 3, "is_completed": done_first},
                                {"item_type": "quiz", "text": "Quiz 3.1", "quiz_number": "3.1", "module_number": 3, "is_completed": done_first},
                                {"item_type": "assessment", "text": "3rd Module Assessment", "quiz_number": None, "module_number": 3, "is_completed": False},
                                {"item_type": "feedback", "text": "Module 3 Feedback Form", "quiz_number": None, "module_number": 3, "is_completed": False},
                            ]
                        }

            async def scan_course_overview_progress(self, mods):
                events.append(("overview_check", list(mods)))
                return {m: 75 for m in mods}

        orch = OSOrchestrator.__new__(OSOrchestrator)
        orch._running = True
        orch.gemini = MagicMock()
        orch.memory = FakeMem()
        orch.moodle = FakeMoodle(orch.memory)
        orch._accumulated_content = ""
        orch._topics_scraped = 0
        orch._total_content = 0
        orch._total_quizzes = 0
        orch._total_questions = 0
        orch._start_time = 0.0
        orch.dashboard = MagicMock()
        orch.dashboard.update = AsyncMock()

        async def fake_startup(code):
            events.append(("startup", code))
            return True

        async def fake_run_queue(ordered, mod_num, **kwargs):
            if mod_num == 2 and ("failed_once", 2) not in events:
                events.append(("failed_once", 2))
                raise RuntimeError("Simulated module 2 failure")
            events.append(("queue", mod_num, [i["item_type"] for i in ordered]))
            if mod_num == 3:
                # Mark topic+quiz as done on catch-up simulation
                mod3_scan_calls[0] = 3

        orch._startup = fake_startup
        orch._run_queue = fake_run_queue
        orch._run_assessments = AsyncMock()
        orch._shutdown = AsyncMock()
        orch._dash_call = lambda *args, **kwargs: None
        orch._finish_summary = lambda: None

        asyncio.run(
            orch.run_sequential(
                ["CSIT120", "CSIT127"],
                {"CSIT120": [2, 3], "CSIT127": [3]},
                include_assessment=False,
                include_feedback=False,
            )
        )
        # Module 2 crash did not abort Module 3 or CSIT127!
        self.assertIn(("open_course", "CSIT127"), events)
        self.assertIn(("overview_check", [2, 3]), events)
        self.assertIn(("overview_check", [3]), events)
        # Verification catch-up ran Module 3's undone topic/quiz without assessments or feedback
        mod3_queues = [e for e in events if e[0] == "queue" and e[1] == 3]
        self.assertTrue(len(mod3_queues) >= 2)

    def test_parse_course_specs_per_subject_and_uniform(self):
        from run_os import parse_course_specs

        courses, mod_map = parse_course_specs(["CSIT120:2,3", "CSIT127:3,4,5"], None)
        self.assertEqual(courses, ["CSIT120", "CSIT127"])
        self.assertEqual(mod_map, {"CSIT120": [2, 3], "CSIT127": [3, 4, 5]})

        courses2, mod_map2 = parse_course_specs(["CSIT120:2,3;CSIT127:3,4,5"], None)
        self.assertEqual(courses2, ["CSIT120", "CSIT127"])
        self.assertEqual(mod_map2, {"CSIT120": [2, 3], "CSIT127": [3, 4, 5]})

        courses3, mod_map3 = parse_course_specs(["CSIT120,CSIT127"], "2,3;3,4,5")
        self.assertEqual(courses3, ["CSIT120", "CSIT127"])
        self.assertEqual(mod_map3, {"CSIT120": [2, 3], "CSIT127": [3, 4, 5]})

        courses4, mod_map4 = parse_course_specs(["CSIT120,CSIT127"], "2,3,4,5")
        self.assertEqual(courses4, ["CSIT120", "CSIT127"])
        self.assertEqual(mod_map4, {"CSIT120": [2, 3, 4, 5], "CSIT127": [2, 3, 4, 5]})


class FullMapAuditGlitchesTests(unittest.TestCase):
    """TDD tests for glitches uncovered during whole-file-map audit."""

    def test_match_option_at_prefix_wrong_tab_guard_and_finished_words(self):
        from src_os.os_quiz import VisibleQuestion, extract_visible_questions, match_option_in_block
        from src_os.os_vision import OcrLine

        # 1. @ b. prefix matches letter B when text slightly truncated/short,
        #    but a completely unrelated long text ("Terminal emulation") against real options refuses blind click!
        vb = VisibleQuestion(
            q_num=1,
            y_top=200,
            y_bottom=480,
            already_saved=False,
            question_text="Which transmission mode works both ways simultaneously?",
            option_lines=[
                OcrLine("O a. Simplex", 607, 315, 95, 16),
                OcrLine("@ b. Half-duplex", 607, 348, 120, 16),
                OcrLine("O c. Full-duplex", 607, 381, 120, 16),
            ],
        )
        self.assertIsNone(match_option_in_block(vb, {"letter": "A", "text": "Terminal emulation"}))
        hit_at = match_option_in_block(vb, {"letter": "B", "text": ""})
        self.assertIsNotNone(hit_at)
        self.assertIn("Half-duplex", hit_at.text)

        # 2. Option starting with "Finished goods" must NOT be stripped by 'finis' filter
        lines = [
            OcrLine("Question 1", x=450, y=240, w=100, h=18),
            OcrLine("What is ready for sale?", x=600, y=250, w=200, h=18),
            OcrLine("O a. Finished goods", x=607, y=310, w=140, h=16),
            OcrLine("O b. Raw materials", x=607, y=345, w=140, h=16),
        ]
        blocks = extract_visible_questions(lines, (0, 0, 1400, 800))
        self.assertEqual(len(blocks), 1)
        self.assertTrue(any("Finished goods" in o.text for o in blocks[0].option_lines))

    def test_open_module_ignores_not_visible_unless_and_attempt_scrolls(self):
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        # Course overview card with "Not visible unless: #Module 5" and a scrolled-down "Re-attempt quiz"
        lines = [
            OcrLine("VIRTUAL PROGRAMMING LAB", x=1200, y=780, w=220, h=18),
            OcrLine("Not visible unless: #Module 5", x=1240, y=895, w=180, h=12),
        ]
        filtered = OSMoodleController._filter_module_card_lines(lines)
        self.assertFalse(any("Module 5" in l.text for l in filtered))

        # Test click_attempt_quiz scrolling down to find Re-attempt quiz
        top_lines = [OcrLine("Summary of your previous attempts", x=500, y=200, w=300, h=20)]
        scrolled_lines = [OcrLine("Re-attempt quiz", x=700, y=500, w=150, h=30)]
        img = Image.new("RGB", (1400, 900), (255, 255, 255))
        cap_calls = [0]

        class FakeBrowser:
            async def capture_and_ocr(self, label=None):
                cap_calls[0] += 1
                ls = top_lines if cap_calls[0] == 1 else scrolled_lines
                return img, (0, 0, 1400, 900), ls

            async def scroll_down(self, notches=5):
                pass

            async def wait_for_page_load(self, **kwargs):
                pass

        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.browser = FakeBrowser()
        clicks = []
        with patch("src_os.os_moodle.click_at", side_effect=lambda x, y: clicks.append((x, y))), \
             patch("src_os.os_moodle.asyncio.sleep", AsyncMock()):
            ok = asyncio.run(moodle.click_attempt_quiz(wait_for_load=True))
        self.assertTrue(ok)
        self.assertEqual(len(clicks), 1)
        self.assertEqual(clicks[0], (775, 515))

    def test_verify_and_repair_refreshes_coords_for_second_question(self):
        from PIL import ImageDraw

        def mk(ys):
            im = Image.new("RGB", (1400, 900), (235, 250, 249))
            d = ImageDraw.Draw(im)
            for ry in ys:
                d.ellipse([610, ry - 7, 623, ry + 6], outline=(55, 65, 80), width=2)
            return im

        # Before Q1 repaired: Q2 options sit at y=550, 583; after Q1 repaired, Q2 shifts +40px to 590, 623
        img_before = mk([315, 348, 550, 583])
        img_after_q1 = mk([315, 348, 590, 623])
        lines_before = [
            OcrLine("Question 1", 461, 240, 70, 14),
            OcrLine("Stem 1?", 601, 255, 160, 14),
            OcrLine("a. One", 659, 308, 70, 14),
            OcrLine("b. Two", 659, 341, 70, 14),
            OcrLine("Question 2", 461, 470, 70, 14),
            OcrLine("Stem 2?", 601, 485, 160, 14),
            OcrLine("a. Alpha", 659, 543, 80, 14),
            OcrLine("b. Beta", 659, 576, 80, 14),
        ]
        lines_after = [
            OcrLine("Question 1", 461, 240, 70, 14),
            OcrLine("Stem 1?", 601, 255, 160, 14),
            OcrLine("a. One", 659, 308, 70, 14),
            OcrLine("b. Two", 659, 341, 70, 14),
            OcrLine("Question 2", 461, 510, 70, 14),
            OcrLine("Stem 2?", 601, 525, 160, 14),
            OcrLine("a. Alpha", 659, 583, 80, 14),
            OcrLine("b. Beta", 659, 616, 80, 14),
        ]
        caps = [(img_before, lines_before), (img_after_q1, lines_after), (img_after_q1, lines_after)]
        clicks = []

        class FakeBrowser:
            def focus_quiz(self):
                return False

            async def capture_and_ocr(self, label=None):
                im, ls = caps.pop(0) if len(caps) > 1 else caps[0]
                return im, (0, 0, 1400, 900), ls

        solver = OSQuizSolver(None, FakeBrowser(), None, None, None, dashboard=None)
        with patch("src_os.os_quiz.click_at", side_effect=lambda x, y: clicks.append((x, y))), \
             patch("src_os.os_quiz.asyncio.sleep", AsyncMock()):
            asyncio.run(
                solver._verify_and_repair_marked_answers(
                    {
                        1: [{"letter": "A", "text": "One"}],
                        2: [{"letter": "B", "text": "Beta"}],
                    },
                    expected_qnums=[1, 2],
                    max_verify_passes=1,
                )
            )
        # Q2 click must use shifted y (~623), NOT stale 583
        self.assertEqual(len(clicks), 2)
        self.assertLess(abs(clicks[1][1] - 623), 6, f"Expected shifted Q2 click near 623, got {clicks}")

    def test_gemini_vision_upload_context_uses_fresh_90s_wait(self):
        helper = GeminiVisionHelper.__new__(GeminiVisionHelper)
        helper._context_uploaded = False
        helper.sel_file_upload = []
        helper.sel_send = []
        helper.sel_stop = []
        helper._extract_latest_response = AsyncMock(return_value="")
        helper._count_response_nodes = AsyncMock(return_value=0)
        helper._wait_until_not_generating = AsyncMock()
        helper._type_prompt = AsyncMock(return_value=True)
        helper._click_send = AsyncMock(return_value=True)
        helper._wait_for_fresh_response = AsyncMock(return_value="Ready.")
        self.addCleanup(
            lambda: (Path(__file__).resolve().parent.parent / "data" / "module_99_content.txt").unlink(missing_ok=True)
        )

        fake_fi = MagicMock()
        fake_fi.set_input_files = AsyncMock()
        fake_page = MagicMock()
        fake_page.query_selector_all = AsyncMock(return_value=[fake_fi])
        fake_page.query_selector = AsyncMock(return_value=object())
        fake_page.evaluate = AsyncMock(return_value=True)

        with patch("src_os.gemini_vision.asyncio.sleep", AsyncMock()), \
             patch("src.utils.human_delay", AsyncMock()):
            ok = asyncio.run(helper.upload_context_file(fake_page, "Topic study material " * 10, module_num=99))
        self.assertTrue(ok)
        helper._wait_for_fresh_response.assert_awaited_once()

    def test_staged_batch_closes_tabs_on_exception_and_no_tab(self):
        from src_os.os_moodle import OSMoodleController

        events = []

        class FakeBrowser:
            def __init__(self):
                self.tab = 1

            async def switch_to_tab(self, index):
                self.tab = index
                events.append(("switch", index))

            async def close_current_tab(self):
                events.append(("close", self.tab))
                self.tab = 1

            async def wait_for_page_load(self, **kwargs):
                return True

        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.browser = FakeBrowser()
        moodle.dashboard = None
        moodle._recovering_session = False
        moodle._multi_tab_supported = True

        async def fake_ctrl_click(items, mod_num, on_state=None, inline_fn=None):
            return list(items)

        inspect_calls = [0]

        async def fake_inspect(mod_num, rem):
            inspect_calls[0] += 1
            if inspect_calls[0] == 1:
                return rem[0], None  # Tab 2 opened OK
            return None, "no_tab"    # Tab 3 missing!

        moodle._ctrl_click_topic_batch = fake_ctrl_click
        moodle._inspect_topic_tab = fake_inspect
        moodle.click_attempt_quiz = AsyncMock(return_value=True)

        async def exploding_runner(tab_sessions):
            raise RuntimeError("Stage 3 crash")

        items = [
            {"item_type": "quiz", "quiz_number": "1.1", "text": "Q1"},
            {"item_type": "quiz", "quiz_number": "1.2", "text": "Q2"},
        ]
        with self.assertRaises(RuntimeError):
            asyncio.run(moodle._run_staged_quiz_pass(items, module_num=2, batch_size=5, batch_runner_fn=exploding_runner))
        # Tab 2 that already opened BEFORE no_tab/crash MUST be closed and returned to Tab 1!
        self.assertIn(("close", 2), events)
        self.assertEqual(events[-1], ("switch", 1))

    def test_open_started_module_card_never_clicks_adjacent_and_scroll_top_recovers(self):
        from PIL import ImageDraw
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        # 1. Started Card '#Module 2' (15% complete, NO blue button) adjacent to '#Module 3' (blue Let's Start)
        img = Image.new("RGB", (1920, 932), (245, 247, 250))
        d = ImageDraw.Draw(img)
        # Draw blue Let's Start button on Card #Module 3 at x=890..1120, y=640..680
        d.rectangle([890, 640, 1120, 680], fill=(10, 90, 240))
        bbox = (0, 0, 1920, 932)
        overview_lines = [
            OcrLine("#Module 2 : Package", 554, 513, 244, 24),
            OcrLine("15% complete", 554, 675, 95, 14),
            OcrLine("#Module 3 :", 880, 513, 137, 19),
            OcrLine("Let's Start", 972, 650, 70, 14),
            OcrLine("#Module 4 : Interface", 1206, 512, 251, 20),
        ]
        mod2_opened_lines = [
            OcrLine("Course Menu", 24, 127, 100, 14),
            OcrLine("#Module 2 : Package and Exception in Java", 529, 498, 520, 24),
            OcrLine("2.1.1 Packages", 550, 720, 140, 16),
            OcrLine("To do", 550, 780, 50, 14),
        ]

        shots = [(img, bbox, overview_lines), (img, bbox, overview_lines), (img, bbox, mod2_opened_lines)]
        clicks = []

        class FakeBrowser:
            async def wait_for_page_load(self, **kwargs):
                return True

            async def scroll_to_top(self):
                pass

            async def scroll_down(self, **kwargs):
                pass

            async def go_back(self, **kwargs):
                pass

            def save_image(self, *args):
                return ""

            async def capture_and_ocr(self, label=None):
                return shots.pop(0) if len(shots) > 1 else shots[0]

        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.browser = FakeBrowser()
        moodle.dashboard = None
        moodle._recovering_session = False

        with patch("src_os.os_moodle.click_at", side_effect=lambda x, y: clicks.append((x, y))), \
             patch("src_os.os_moodle.asyncio.sleep", AsyncMock()):
            ok = asyncio.run(moodle.open_module_page(2))

        self.assertTrue(ok)
        self.assertEqual(len(clicks), 1)
        # Must click INSIDE Module 2 card (x <= 845), NEVER Module 3's blue button at x >= 880!
        self.assertLess(clicks[0][0], 850, f"Clicked adjacent Module 3 button at {clicks[0]} instead of Module 2!")

        # 2. Scrolled down inside #Module 2 (header scrolled off top) -> scroll_to_top recovers immediately without overview!
        bottom_mod2 = [
            OcrLine("Course Menu", 24, 127, 100, 14),
            OcrLine("2.3.5 Final topic", 550, 400, 160, 16),
            OcrLine("Important Links", 600, 820, 140, 18),
        ]
        scroll_tops = [0]
        shots2 = [(img, bbox, bottom_mod2), (img, bbox, mod2_opened_lines)]

        class FakeBrowser2(FakeBrowser):
            async def scroll_to_top(self):
                scroll_tops[0] += 1

            async def capture_and_ocr(self, label=None):
                return shots2.pop(0) if len(shots2) > 1 else shots2[0]

        moodle2 = OSMoodleController.__new__(OSMoodleController)
        moodle2.browser = FakeBrowser2()
        moodle2.dashboard = None
        moodle2._recovering_session = False
        clicks2 = []
        with patch("src_os.os_moodle.click_at", side_effect=lambda x, y: clicks2.append((x, y))):
            ok2 = asyncio.run(moodle2.open_module_page(2))
        self.assertTrue(ok2)
        self.assertEqual(scroll_tops[0], 1)
        self.assertEqual(clicks2, [], "Should recover inside #Module 2 via scroll_to_top without clicking Overview!")

    def test_scan_course_rejects_my_courses_introduction_card_and_retries(self):
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        img = Image.new("RGB", (1920, 932), (245, 247, 250))
        bbox = (0, 0, 1920, 932)
        # Exact OCR lines observed when CSIT132 'Introduction to Data Base...' tricked My courses check
        my_courses_lines = [
            OcrLine("My courses", 308, 91, 106, 18),
            OcrLine("Course overview", 308, 121, 164, 16),
            OcrLine("Sort by course name v", 318, 233, 156, 14),
            OcrLine("Object Oriented Programming", 658, 502, 230, 16),
            OcrLine("using Java (CSIT120)-Semester", 659, 524, 246, 18),
            OcrLine("55% Course Completed", 658, 613, 161, 14),
            OcrLine("View Course", 835, 660, 74, 9),
            OcrLine("Network Basics (CSIT127)-", 989, 500, 206, 15),
            OcrLine("View Course", 1165, 660, 74, 9),
            OcrLine("Introduction to Data Base", 1319, 502, 194, 12),
            OcrLine("Management Systems (CSIT132)-", 1319, 524, 258, 18),
            OcrLine("View Course", 1495, 660, 74, 9),
        ]
        csit120_opened_lines = [
            OcrLine("Course Menu", 24, 127, 100, 14),
            OcrLine("Object Oriented Programming Using Java (CSIT120)-Semester III", 530, 310, 560, 24),
            OcrLine("55% complete", 530, 380, 110, 14),
            OcrLine("Activities", 690, 445, 70, 14),
            OcrLine("#Module 1 : Java Basics", 550, 520, 220, 20),
        ]

        self.assertFalse(OSMoodleController._is_course_page_lines("CSIT120", my_courses_lines))
        self.assertTrue(OSMoodleController._is_course_page_lines("CSIT120", csit120_opened_lines))

        shots = [
            (img, bbox, my_courses_lines),  # scan 1 on My courses
            (img, bbox, my_courses_lines),  # 1st click aborted back to My courses -> MUST NOT accept!
            (img, bbox, csit120_opened_lines),  # 2nd click actually opens CSIT120
        ]
        wait_kwargs_list = []
        clicks = []

        class FakeBrowser:
            async def wait_for_page_load(self, **kwargs):
                wait_kwargs_list.append(kwargs)
                return True

            async def scroll_to_top(self):
                pass

            async def scroll_down(self, **kwargs):
                pass

            async def capture_and_ocr(self, label=None):
                return shots.pop(0) if len(shots) > 1 else shots[0]

        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.browser = FakeBrowser()
        moodle.dashboard = None
        moodle._recovering_session = False

        with patch("src_os.os_moodle.click_at", side_effect=lambda x, y: clicks.append((x, y))), \
             patch("src_os.os_moodle.asyncio.sleep", AsyncMock()):
            ok = asyncio.run(moodle._scan_and_click_course("CSIT120", max_scrolls=1, wait_first=False))

        self.assertTrue(ok)
        self.assertEqual(len(clicks), 2, f"Expected retry click after My courses stayed open, got {clicks}")
        self.assertTrue(all(820 <= cx <= 930 for cx, _ in clicks), f"Clicks {clicks} did not target CSIT120 View Course")
        self.assertTrue(all(kw.get("reload_after") is None for kw in wait_kwargs_list), wait_kwargs_list)

    def test_wait_for_page_load_settles_on_loaded_content_despite_tab_spinner(self):
        from src_os.os_browser import OSBrowserManager
        from src_os.os_vision import OcrLine

        mgr = OSBrowserManager.__new__(OSBrowserManager)
        mgr.quiz_hwnd = 12345
        mgr.dashboard = None
        mgr.config = type("C", (), {"get": lambda self, k, d=None: d})()
        mgr.ocr = type("O", (), {"recognize_image": AsyncMock(return_value=[OcrLine("#Module 3", 530, 200, 120, 20)])})()
        mgr.focus_quiz = lambda: False
        mgr.get_chrome_loading_strip_rect = lambda: (8, 6, 135, 82)
        mgr.get_quiz_content_rect = lambda: (0, 96, 1280, 800)

        reloads = []
        mgr.reload_quiz = AsyncMock(side_effect=lambda **kw: reloads.append(kw))

        strip_a = Image.new("RGB", (127, 76), (255, 255, 255))
        strip_b = Image.new("RGB", (127, 76), (255, 255, 255))
        strip_b.paste((10, 90, 240), (15, 15, 35, 35))  # tab spinner keeps animating >15px!
        vp_idle = Image.new("RGB", (1280, 704), (245, 247, 250))

        # Case A: tab spinner stays busy while viewport is idle and ready_check sees content loaded
        strip_idx = [0]
        def fake_capture(rect):
            if rect[3] - rect[1] < 100:
                strip_idx[0] += 1
                return strip_a if strip_idx[0] % 2 else strip_b
            return vp_idle

        now = [1000.0]
        def fake_time():
            now[0] += 1.0
            return now[0]

        with patch("src_os.os_browser.capture_region", side_effect=fake_capture), \
             patch("src_os.os_browser.asyncio.sleep", AsyncMock()), \
             patch("src_os.os_browser.time.time", side_effect=fake_time):
            ok = asyncio.run(
                mgr.wait_for_page_load(
                    timeout=35.0,
                    reload_after=10.0,
                    min_wait=0.1,
                    poll_interval=0.05,
                    label="Module 3",
                    ready_check=lambda _img, _bbox, lines: any("Module 3" in l.text for l in lines),
                )
            )
        self.assertTrue(ok)
        self.assertEqual(reloads, [], "Should not Ctrl+R reload when ready_check already sees page content!")
        self.assertLess(now[0], 1010.0, "Should exit promptly once content is ready instead of waiting reload_after!")

        # Case B: viewport had a transition then stayed idle while tab spinner lingered -> settle without Ctrl+R
        vp_changed = Image.new("RGB", (1280, 704), (30, 50, 120))
        vp_calls = [0]
        def fake_capture_transition(rect):
            if rect[3] - rect[1] < 100:
                strip_idx[0] += 1
                return strip_a if strip_idx[0] % 2 else strip_b
            vp_calls[0] += 1
            return vp_idle if vp_calls[0] != 2 else vp_changed

        now_b = [2000.0]
        def fake_time_b():
            now_b[0] += 1.0
            return now_b[0]

        with patch("src_os.os_browser.capture_region", side_effect=fake_capture_transition), \
             patch("src_os.os_browser.inspect_viewport_activity", side_effect=[("transition", (0, 0, 1280, 704), 50000)] + [("idle", None, 0)] * 30), \
             patch("src_os.os_browser.asyncio.sleep", AsyncMock()), \
             patch("src_os.os_browser.time.time", side_effect=fake_time_b):
            ok_b = asyncio.run(
                mgr.wait_for_page_load(timeout=35.0, reload_after=10.0, min_wait=0.1, poll_interval=0.05, label="Course")
            )
        self.assertTrue(ok_b)
        self.assertEqual(reloads, [], "Should not Ctrl+R reload after viewport already painted new page!")

    def test_focus_and_maximize_uses_topmost_toggle_and_target_thread_attach(self):
        from src_os import os_input

        events = []
        class FakeUser32:
            def IsIconic(self, hwnd): return 0
            def ShowWindow(self, hwnd, cmd): events.append(("ShowWindow", hwnd, cmd)); return 1
            def GetForegroundWindow(self): return 999  # simulates Windows Terminal blocking focus
            def GetWindowThreadProcessId(self, hwnd, _): return 111 if hwnd == 999 else 222
            def AttachThreadInput(self, a, b, attach): events.append(("Attach", a, b, attach)); return 1
            def SetWindowPos(self, hwnd, insert_after, *args):
                val = getattr(insert_after, "value", insert_after)
                events.append(("SetWindowPos", hwnd, val))
                return 1
            def BringWindowToTop(self, hwnd): events.append(("BringWindowToTop", hwnd)); return 1
            def SetForegroundWindow(self, hwnd): events.append(("SetForegroundWindow", hwnd)); return 0
            def SwitchToThisWindow(self, hwnd, alt_tab): events.append(("SwitchToThisWindow", hwnd, alt_tab))

        class FakeKernel32:
            def GetCurrentThreadId(self): return 333

        with patch.object(os_input, "user32", FakeUser32()), patch.object(os_input, "kernel32", FakeKernel32()):
            os_input.focus_and_maximize(555)

        swp = [e for e in events if e[0] == "SetWindowPos"]
        self.assertGreaterEqual(len(swp), 2, f"Expected TOPMOST -> NOTOPMOST SetWindowPos, got {events}")
        self.assertTrue(
            any(e == ("Attach", 333, 222, True) for e in events)
            and any(e == ("Attach", 333, 222, False) for e in events),
            f"Expected target Chrome thread attach & detach: {events}",
        )
        self.assertIn(("SwitchToThisWindow", 555, True), events)

    def test_is_on_module_page_recovers_when_ocr_drops_heading_and_rejects_feedback_page(self):
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        bbox = (0, 0, 1920, 932)
        # Exact OCR lines from 20261204_124816_097744_os_module_3_verify_fail.png (Windows OCR skipped '#Module 3' heading)
        mod3_dropped_heading = [
            OcrLine("#Module 3 : Constructor, Wr...", 50, 233, 206, 14),
            OcrLine("0 3.1.1 Constructors", 53, 317, 130, 11),
            OcrLine("O Quiz : 3.1.1 Constructors", 53, 351, 172, 12),
            OcrLine("0 3.1.2 Object & Object Reference", 53, 385, 223, 14),
            OcrLine("Object Oriented Programming Using Java (CSIT120)-", 554, 329, 621, 26),
            OcrLine("55% complete", 553, 395, 82, 12),
            OcrLine("Grades", 610, 437, 46, 10),
            OcrLine("Activities", 689, 436, 60, 11),
            OcrLine("*Module 4: Int... >", 1621, 506, 113, 10),
            OcrLine("Introduction to Constructor", 553, 619, 221, 13),
            OcrLine("Todo v", 567, 799, 48, 9),
            OcrLine("3.1.1 Constructors", 700, 730, 112, 10),
            OcrLine("Quiz : 1.1.2 Object & Object Reference", 638, 906, 236, 13),
            OcrLine("Quiz : 3.1.1 Constructors", 1096, 730, 152, 11),
            OcrLine("3.1.3 Types of Constructors", 1085, 906, 174, 13),
            OcrLine("3.1.2 Object & Object Reference", 1489, 730, 198, 13),
            OcrLine("Quiz : 3.1.3 Types of Constructors", 1481, 906, 213, 13),
        ]
        # Exact OCR lines from 20261204_125009_919481 (Module 3 Feedback Form subpage)
        feedback_subpage = [
            OcrLine("Course Menu", 24, 127, 104, 12),
            OcrLine("Object Oriented Programming Using Java (CSIT120J-Semester Ill I #ModuIe 3 : Constructor, Wrapper, String and StringBuffer Class in Java / Module 3 Feedback Form", 529, 86, 939, 13),
            OcrLine("Module 3 Feedback Form", 575, 114, 230, 14),
            OcrLine("TO do: View", 537, 163, 67, 9),
            OcrLine("Answer the following questions on a scale of 1-10", 593, 340, 300, 14),
            OcrLine("Previous Activity", 280, 680, 100, 14),
            OcrLine("Next Section >", 860, 680, 100, 14),
        ]
        # Course overview (must stay False for every module)
        overview_lines = [
            OcrLine("Course Menu", 24, 127, 104, 12),
            OcrLine("Course Objectives & Learning Outcomes", 650, 500, 280, 16),
            OcrLine("#Module 1 : OOP", 1206, 520, 200, 20),
            OcrLine("Let's Start", 600, 680, 70, 14),
        ]

        self.assertTrue(OSMoodleController._is_on_module_page(3, bbox, mod3_dropped_heading))
        self.assertFalse(OSMoodleController._is_on_module_page(2, bbox, mod3_dropped_heading))
        self.assertFalse(OSMoodleController._is_on_module_page(4, bbox, mod3_dropped_heading))
        self.assertFalse(OSMoodleController._is_on_module_page(3, bbox, feedback_subpage))
        self.assertFalse(OSMoodleController._is_on_module_page(3, bbox, overview_lines))


class NightModeTests(unittest.TestCase):
    def test_night_mode_cli_preset_quiet_unattended_and_config_overrides(self):
        import run_os

        with patch("sys.argv", ["run_os.py", "--code", "CSIT120:2,3", "CSIT127:3,4,5", "--night"]):
            args = run_os.parse_args()
        self.assertTrue(args.night)

        with patch("run_os.Dashboard.print_banner"), patch("sys.argv", ["run_os.py", "--code", "CSIT120:2,3", "CSIT127:3,4,5", "--night"]):
            args = run_os.parse_args()
            inputs = run_os.get_interactive_inputs(args)

        self.assertEqual(inputs["mode"], 1)
        self.assertFalse(inputs["include_assessment"])
        self.assertFalse(inputs["include_feedback"])
        self.assertTrue(inputs["night_mode"])

        class FakeCfg:
            def __init__(self):
                self.data = {"captcha": {"sound_alert": True}, "gemini": {"max_wait_seconds": 45}, "quiz": {"max_reattempts": 3}}
            def get(self, key, default=None):
                cur = self.data
                for part in key.split("."):
                    if not isinstance(cur, dict) or part not in cur:
                        return default
                    cur = cur[part]
                return cur

        cfg = FakeCfg()
        run_os.apply_night_config_overrides(cfg)
        self.assertTrue(cfg.get("night.enabled"))
        self.assertFalse(cfg.get("captcha.sound_alert"))
        self.assertGreaterEqual(cfg.get("gemini.max_wait_seconds"), 120)
        self.assertGreaterEqual(cfg.get("quiz.max_reattempts"), 4)

    def test_open_module_page_uses_left_course_menu_sidebar_fallback(self):
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        img = Image.new("RGB", (1920, 932), (245, 247, 250))
        bbox = (0, 0, 1920, 932)
        # Main area has overview banner WITHOUT Module 3 card, but left Course Menu sidebar has '#Module 3'
        overview_missing_card = [
            OcrLine("Course Menu", 24, 127, 100, 14),
            OcrLine("#Module 1 : Intro", 50, 220, 180, 14),
            OcrLine("#Module 2 : Packages", 50, 255, 190, 14),
            OcrLine("#Module 3 : Constructor", 50, 290, 195, 14),
            OcrLine("Course Objectives", 600, 380, 200, 18),
            OcrLine("Let's Start", 600, 620, 90, 14),
        ]
        mod3_opened = [
            OcrLine("Course Menu", 24, 127, 100, 14),
            OcrLine("#Module 3 : Constructor", 530, 495, 260, 22),
            OcrLine("3.1.1 Constructors", 550, 720, 140, 16),
            OcrLine("To do", 550, 780, 50, 14),
        ]

        shots = [(img, bbox, overview_missing_card)] * 9 + [(img, bbox, mod3_opened)]
        clicks = []

        class FakeBrowser:
            async def wait_for_page_load(self, **kwargs): return True
            async def scroll_to_top(self): pass
            async def scroll_down(self, **kwargs): pass
            async def go_back(self, **kwargs): pass
            def save_image(self, *args): return ""
            async def capture_and_ocr(self, label=None):
                return shots.pop(0) if len(shots) > 1 else shots[0]

        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.browser = FakeBrowser()
        moodle.dashboard = None
        moodle._recovering_session = False
        moodle.config = MagicMock()
        moodle.config.get.return_value = False

        with patch("src_os.os_moodle.click_at", side_effect=lambda x, y: clicks.append((x, y))), \
             patch("src_os.os_moodle.asyncio.sleep", AsyncMock()):
            ok = asyncio.run(moodle.open_module_page(3))

        self.assertTrue(ok)
        self.assertEqual(len(clicks), 1)
        self.assertLess(clicks[0][0], 300, f"Expected left Course Menu sidebar click (<300), got {clicks}")

    def test_night_mode_black_screen_guard_waits_for_display_wake(self):
        from src_os.os_browser import OSBrowserManager

        mgr = OSBrowserManager.__new__(OSBrowserManager)
        mgr.quiz_hwnd = 999
        mgr.config = type("C", (), {"get": lambda self, k, d=None: True if k == "night.enabled" else d})()
        mgr.focus_quiz = lambda: True
        mgr.get_quiz_content_rect = lambda: (0, 75, 1280, 720)
        mgr.ocr = type("O", (), {"recognize_image": AsyncMock(return_value=[])})()

        black_img = Image.new("RGB", (1280, 645), (0, 0, 0))
        ok_img = Image.new("RGB", (1280, 645), (245, 247, 250))
        frames = [black_img, black_img, ok_img]

        with patch("src_os.os_browser.capture_region", side_effect=lambda _b: frames.pop(0) if len(frames) > 1 else frames[0]), \
             patch("src_os.os_browser.asyncio.sleep", AsyncMock()):
            img, _, _ = asyncio.run(mgr.capture_and_ocr())

        self.assertGreater(img.getextrema()[0][1], 200, "Expected black screen guard to wait for non-black frame")

    def test_night_mode_multi_pass_verify_and_final_dead_items_retry_with_morning_report(self):
        import tempfile
        from src_os.os_orchestrator import OSOrchestrator

        with tempfile.TemporaryDirectory() as tmpdir:
            orch = OSOrchestrator.__new__(OSOrchestrator)
            orch._running = True
            orch._start_time = 0.0
            orch._accumulated_content = ""
            orch._topics_scraped = 0
            orch._total_quizzes = 0
            orch._total_content = 0
            orch._total_questions = 0
            orch.config = MagicMock()
            orch.config.get.side_effect = lambda k, d=None: {
                "night.enabled": True,
                "night.verify_passes": 3,
                "night.verify_cooldown": 0.0,
                "night.final_pass_cooldown": 0.0,
                "quiz.min_pass_grade": 50,
            }.get(k, d)

            logs = []
            dash = MagicMock()
            dash.error_count = 0
            dash.log_info.side_effect = lambda m: logs.append(("INFO", m))
            dash.log_success.side_effect = lambda m: logs.append(("OK", m))
            dash.log_warning.side_effect = lambda m: logs.append(("WARN", m))
            dash.log_error.side_effect = lambda m: logs.append(("ERR", m))
            dash.update = AsyncMock()
            orch.dashboard = dash
            orch.activity = MagicMock()
            orch.gemini = MagicMock()
            orch._shutdown = AsyncMock()

            mem_store = {}
            class FakeMem:
                site_map = {}
                def has_site_map(self, k): return k in mem_store
                def get_site_map(self, k): return mem_store.get(k)
                def set_site_map(self, k, items): mem_store[k] = {"items": items}
                def clear(self): mem_store.clear()
            orch.memory = FakeMem()

            cur_course = [""]
            explore_calls = []
            m3_final_unlocked = [False]
            t311_attempts = [0]

            class FakeMoodle:
                content_cleaner = MagicMock()
                async def explore_modules(self, mods, force=False):
                    for m in mods:
                        explore_calls.append((cur_course[0], m, force))
                        if cur_course[0] == "CSIT120" and m == 2:
                            mem_store[f"module_{m}"] = {"items": [{"item_type": "quiz", "quiz_number": "2.1.1", "text": "Quiz 2.1.1", "is_completed": True}]}
                        elif cur_course[0] == "CSIT120" and m == 3:
                            if not m3_final_unlocked[0]:
                                mem_store[f"module_{m}"] = {"items": []}  # locked/dead on initial & verify passes
                            else:
                                mem_store[f"module_{m}"] = {"items": [{"item_type": "topic", "quiz_number": "3.1.1", "text": "3.1.1 DeadNowAlive", "is_completed": False}]}
                        elif cur_course[0] == "CSIT127" and m == 3:
                            done_t311 = t311_attempts[0] >= 3
                            mem_store[f"module_{m}"] = {"items": [{"item_type": "topic", "quiz_number": "3.1.1", "text": "3.1.1 Stubborn", "is_completed": done_t311}]}

                async def scan_course_overview_progress(self, mods):
                    if cur_course[0] == "CSIT120":
                        return {2: 100, 3: 100 if m3_final_unlocked[0] else None}
                    return {3: 90}

            orch.moodle = FakeMoodle()

            async def fake_activate(code, is_first=False):
                cur_course[0] = code
                mem_store.clear()
                # When final dead pass revisits CSIT120, simulate CSIT120 M3 having unlocked
                if not is_first and code == "CSIT120":
                    m3_final_unlocked[0] = True
                return True

            async def fake_run_queue(ordered, mod_num, **kwargs):
                for it in ordered:
                    if cur_course[0] == "CSIT127" and it.get("quiz_number") == "3.1.1":
                        t311_attempts[0] += 1
                    elif cur_course[0] == "CSIT120" and mod_num == 3:
                        mem_store["module_3"]["items"][0]["is_completed"] = True

            orch._activate_course = fake_activate
            orch._run_queue = fake_run_queue

            with patch("src_os.os_orchestrator.LOGS_DIR", new=Path(tmpdir)), \
                 patch("src_os.os_orchestrator.asyncio.sleep", AsyncMock()):
                asyncio.run(
                    orch.run_sequential(
                        ["CSIT120", "CSIT127"],
                        {"CSIT120": [2, 3], "CSIT127": [3]},
                        include_assessment=False,
                        include_feedback=False,
                        night_mode=True,
                    )
                )

            reports = list(Path(tmpdir).glob("night_report_*.md"))
            self.assertEqual(len(reports), 1, f"Expected 1 night report in {tmpdir}, got {reports}")
            report_text = reports[0].read_text(encoding="utf-8")
            self.assertIn("CSIT120", report_text)
            self.assertIn("CSIT127", report_text)
            # Final dead-things pass must revisit CSIT120 Module 3 after finishing CSIT127!
            self.assertTrue(any(m[0] == "CSIT120" and m[1] == 3 for m in explore_calls[-4:]), explore_calls)

    def test_return_to_course_overview_escapes_quiz_page_via_course_breadcrumb_or_reopen(self):
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        img = Image.new("RGB", (1920, 932), (245, 247, 250))
        bbox = (0, 0, 1920, 932)
        # Case 1: Stuck on Quiz 2.3.2 result page (has breadcrumb CSIT120 / #Module 2 / Quiz : 2.3.2, NO Course/Grades/Activities tabs)
        quiz_232_page = [
            OcrLine("2.3.1 Implementation of finally", 53, 450, 210, 14),
            OcrLine("Quiz : 2.3.1 Implementation", 53, 490, 210, 14),
            OcrLine("2.3.2 Fundamentals of throwing", 53, 530, 210, 14),
            OcrLine("Object Oriented Programming Using Java (CSIT120)-Semester III / #Module 2 : Package and Exception in Java / Quiz : 2.3.2", 420, 92, 950, 14),
            OcrLine("Done: View", 420, 240, 80, 14),
            OcrLine("Re-attempt quiz", 450, 515, 110, 16),
            OcrLine("Highest grade: 10.00 / 10.00.", 450, 620, 200, 16),
        ]
        course_overview_lines = [
            OcrLine("Course Menu", 24, 127, 100, 14),
            OcrLine("Course Objectives", 600, 380, 200, 18),
            OcrLine("#Module 3 : Constructor", 880, 513, 210, 20),
            OcrLine("Let's Start", 950, 645, 90, 14),
        ]
        mod3_opened = [
            OcrLine("Course Menu", 24, 127, 100, 14),
            OcrLine("#Module 3 : Constructor, Wrapper", 530, 498, 420, 22),
            OcrLine("3.1.1 Constructors", 550, 720, 150, 16),
            OcrLine("To do", 550, 780, 50, 14),
        ]

        shots = [
            (img, bbox, quiz_232_page),
            (img, bbox, quiz_232_page),
            (img, bbox, course_overview_lines),
            (img, bbox, course_overview_lines),
            (img, bbox, mod3_opened),
        ]
        clicks = []

        class FakeBrowser:
            async def wait_for_page_load(self, **kwargs): return True
            async def scroll_to_top(self): pass
            async def scroll_down(self, **kwargs): pass
            async def go_back(self, **kwargs): pass
            def save_image(self, *args): return ""
            async def capture_and_ocr(self, label=None):
                return shots.pop(0) if len(shots) > 1 else shots[0]

        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.browser = FakeBrowser()
        moodle.dashboard = None
        moodle._recovering_session = False
        moodle._current_course_code = "CSIT120"
        moodle.config = MagicMock()
        moodle.config.get.return_value = False
        moodle.find_and_open_course = AsyncMock(return_value=False)

        with patch("src_os.os_moodle.click_at", side_effect=lambda x, y: clicks.append((x, y))), \
             patch("src_os.os_moodle.asyncio.sleep", AsyncMock()):
            ok = asyncio.run(moodle.open_module_page(3))

        self.assertTrue(ok)
        self.assertGreaterEqual(len(clicks), 2)
        # First click must hit the Course segment of the breadcrumb near top (y ~ 99, before '#Module 2')
        self.assertLess(clicks[0][1], 160, f"Expected top Course breadcrumb click, got {clicks[0]}")

        # Case 2: No Course tab AND no breadcrumb on page -> falls back to find_and_open_course(self._current_course_code)
        plain_stuck_page = [
            OcrLine("Your attempts", 450, 200, 120, 16),
            OcrLine("Attempt 3", 450, 280, 90, 16),
        ]
        moodle2 = OSMoodleController.__new__(OSMoodleController)
        moodle2.browser = type("FB", (FakeBrowser,), {"capture_and_ocr": AsyncMock(return_value=(img, bbox, plain_stuck_page))})()
        moodle2.dashboard = None
        moodle2._recovering_session = False
        moodle2._current_course_code = "CSIT120"
        moodle2.config = MagicMock()
        moodle2.config.get.return_value = False
        moodle2.find_and_open_course = AsyncMock(return_value=True)

        ok_reopen = asyncio.run(moodle2._return_to_course_overview())
        self.assertTrue(ok_reopen)
        moodle2.find_and_open_course.assert_awaited_once_with("CSIT120")

    def test_login_via_amity_portal_navigates_sso_and_closes_extra_tab_if_opened(self):
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        img = Image.new("RGB", (1920, 932), (245, 247, 250))
        bbox = (0, 0, 1920, 932)

        home_lines = [
            OcrLine("Apply Now", 1315, 50, 95, 24),
            OcrLine("Login/Register", 1480, 50, 140, 24),
            OcrLine("Student Support", 1680, 50, 140, 24),
        ]
        register_modal_lines = [
            OcrLine("Join India's No. 1 Online University", 720, 140, 480, 40),
            OcrLine("Register", 770, 225, 110, 26),
            OcrLine("Student Login", 950, 225, 130, 26),
            OcrLine("Full Name", 700, 320, 140, 24),
        ]
        student_login_modal_lines = [
            OcrLine("Amity University Online Student Login", 700, 130, 460, 40),
            OcrLine("Register", 770, 225, 110, 26),
            OcrLine("Student Login", 950, 225, 130, 26),
            OcrLine("Login With Email", 720, 290, 160, 20),
            OcrLine("Login With OTP", 950, 290, 150, 20),
            OcrLine("Email Id/Form Id", 690, 360, 180, 24),
            OcrLine("Password", 690, 440, 120, 24),
            OcrLine("Forgot Password?", 680, 500, 160, 20),
            OcrLine("Log In", 860, 555, 90, 30),
        ]
        digital_campus_lines = [
            OcrLine("AmityOnline Digital Campus", 450, 40, 260, 24),
            OcrLine("Platform Overview", 760, 40, 180, 24),
            OcrLine("Home", 300, 150, 70, 20),
            OcrLine("AMIGO Learning Portal", 1180, 330, 190, 26),
        ]
        amigo_my_courses_lines = [
            OcrLine("My courses", 308, 91, 106, 18),
            OcrLine("Course overview", 308, 121, 164, 16),
            OcrLine("Sort by course name", 318, 233, 156, 14),
            OcrLine("View Course", 835, 660, 74, 9),
        ]

        moodle_login_lines = [
            OcrLine("Welcome to AMIGO", 760, 180, 220, 24),
            OcrLine("Username", 750, 280, 100, 18),
            OcrLine("Password", 750, 350, 100, 18),
            OcrLine("Log in", 820, 510, 80, 24),
        ]
        # Test full flow: Moodle login -> navigate https://amityonline.com/ -> Register/Student Login -> Digital Campus -> Tab 2 AMIGO
        shots_by_tab = {
            1: [
                (img, bbox, moodle_login_lines),
                (img, bbox, home_lines),
                (img, bbox, register_modal_lines),
                (img, bbox, student_login_modal_lines),
                (img, bbox, digital_campus_lines),
                (img, bbox, digital_campus_lines),
            ],
            2: [(img, bbox, amigo_my_courses_lines)],
        }
        clicks, typed, tab_ops = [], [], []
        active_tab = [1]

        class FakeBrowser:
            async def navigate_quiz(self, url, wait_seconds=2.0): tab_ops.append(("nav", url))
            async def wait_for_page_load(self, **kwargs): return True
            async def switch_to_tab(self, idx):
                active_tab[0] = idx
                tab_ops.append(("switch", idx))
            async def close_current_tab(self):
                tab_ops.append(("close", active_tab[0]))
                active_tab[0] = 1
            def save_image(self, *args): return ""
            async def capture_and_ocr(self, label=None):
                q = shots_by_tab[active_tab[0]]
                return q.pop(0) if len(q) > 1 else q[0]

        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.browser = FakeBrowser()
        moodle.dashboard = None
        moodle.dashboard_url = "https://amigo.amityonline.com/my/courses.php"
        moodle._credentials = {"quiz": {"username": "student@example.com", "password": "secret"}}
        moodle._recovering_session = False
        moodle.config = MagicMock()
        moodle.config.get.return_value = True

        with patch("src_os.os_moodle.click_at", side_effect=lambda x, y: clicks.append((x, y))), \
             patch("src_os.os_moodle.type_human", side_effect=lambda txt: typed.append(txt)), \
             patch("src_os.os_moodle.hotkey"), \
             patch("src_os.os_moodle.press_key"), \
             patch("src_os.os_moodle.asyncio.sleep", AsyncMock()):
            ok = asyncio.run(moodle._login_via_amity_portal())

        self.assertTrue(ok)
        self.assertEqual(typed, ["student@example.com", "secret"])
        self.assertIn(("nav", "https://amityonline.com/"), tab_ops)
        # Never click Forgot Password? (y ~ 510) or Login With OTP (x ~ 1025, y ~ 300)
        for cx, cy in clicks:
            self.assertFalse(492 <= cy <= 525 and cx < 850, f"Accidentally clicked Forgot Password at {(cx, cy)}")
        # Must click AMIGO Learning Portal in right tile grid & close stale Tab 1 when Tab 2 opened AMIGO
        self.assertTrue(any(cx >= 1150 and 300 <= cy <= 360 for cx, cy in clicks), clicks)
        self.assertIn(("close", 1), tab_ops, tab_ops)

    def test_ensure_quiz_logged_in_and_session_lock_prefer_amity_portal_over_captcha(self):
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        img = Image.new("RGB", (1920, 932), (245, 247, 250))
        bbox = (0, 0, 1920, 932)
        moodle_login_captcha = [
            OcrLine("Welcome to", 800, 180, 150, 24),
            OcrLine("Enter your details to login", 750, 220, 250, 18),
            OcrLine("Username", 750, 280, 100, 18),
            OcrLine("Password", 750, 350, 100, 18),
            OcrLine("I'm not a robot", 820, 440, 160, 20),
            OcrLine("Log in", 820, 510, 80, 24),
        ]

        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.browser = MagicMock()
        moodle.browser.capture_and_ocr = AsyncMock(return_value=(img, bbox, moodle_login_captcha))
        moodle.browser.reset_quiz_session = AsyncMock()
        moodle.dashboard = None
        moodle.dashboard_url = "https://amigo.amityonline.com/my/courses.php"
        moodle._credentials = {"quiz": {"username": "student@example.com", "password": "secret"}}
        moodle._recovering_session = False
        moodle._current_course_code = "CSE433"
        moodle.config = MagicMock()
        moodle.config.get.side_effect = lambda k, d=None: True if k in ("night.enabled", "auth.prefer_portal_sso") else d

        moodle._login_via_amity_portal = AsyncMock(return_value=True)
        moodle._wait_for_login_captcha_and_submit = AsyncMock(side_effect=AssertionError("Should NOT block on Moodle CAPTCHA when portal SSO succeeds!"))
        moodle.find_and_open_course = AsyncMock(return_value=True)

        with patch("src_os.os_moodle.asyncio.sleep", AsyncMock()):
            ok = asyncio.run(moodle.ensure_quiz_logged_in())
        self.assertTrue(ok)
        moodle._login_via_amity_portal.assert_awaited_once()

        # Session lock recovery must also reset & sign in via portal SSO without waiting on CAPTCHA
        lock_lines = [OcrLine("Unable to obtain lock for session id xyz", 200, 200, 420, 20)]
        ok_rec = asyncio.run(moodle.recover_if_session_locked(lines=lock_lines, reopen_course=True))
        self.assertTrue(ok_rec)
        self.assertGreaterEqual(moodle.browser.reset_quiz_session.await_count, 1)
        moodle.find_and_open_course.assert_awaited_with("CSE433")

    def test_web_dashboard_analytics_timeline_averages_eta_and_svg_chart(self):
        import json
        import urllib.request
        from web.bridge import DashboardBridge as WebMirrorDashboard

        now = [1000.0]
        with patch("web.bridge.time.time", side_effect=lambda: now[0]):
            dash = WebMirrorDashboard(port=0, enable_terminal=False)
            dash.set_job_plan(total_modules=4, completed_modules=1)
            dash.set_module("CSIT120 • Module 2")
            dash.set_queue(
                [
                    {"item_type": "topic", "quiz_number": "2.1.1", "text": "Intro"},
                    {"item_type": "topic", "quiz_number": "2.1.2", "text": "Packages"},
                    {"item_type": "quiz", "quiz_number": "2.1.1", "text": "Quiz Intro"},
                    {"item_type": "quiz", "quiz_number": "2.1.2", "text": "Quiz Packages"},
                ],
                current_index=-1,
            )
            now[0] = 1020.0
            dash.mark_queue_item(0, "done")
            now[0] = 1030.0
            dash.mark_queue_item(1, "done")
            now[0] = 1075.0
            dash.mark_queue_item(2, "done")
            dash.quiz_completed(passed=True)
            now[0] = 1120.0
            dash.mark_queue_item(3, "done")
            dash.quiz_completed(passed=True)

            url = dash.start_web()
            try:
                html = urllib.request.urlopen(url, timeout=3).read().decode("utf-8")
                self.assertIn("timeChartSvg", html)
                self.assertIn("valAvgQuiz", html)
                self.assertIn("valJobEta", html)
                self.assertIn("valJobTotal", html)

                state = json.loads(urllib.request.urlopen(f"{url}/api/state", timeout=3).read().decode("utf-8"))
                a = state["analytics"]
                self.assertEqual(a["tasks_done"], 4)
                self.assertEqual(a["topics_done"], 2)
                self.assertEqual(a["quizzes_done"], 2)
                self.assertEqual(a["avg_topic_sec"], 15.0)
                self.assertEqual(a["avg_quiz_sec"], 45.0)
                self.assertEqual(a["avg_task_sec"], 30.0)
                self.assertEqual(a["job_progress_pct"], 50.0)
                self.assertEqual(a["est_total_job_sec"], 240.0)
                self.assertEqual(a["job_eta_sec"], 120.0)
                self.assertEqual(len(a["timeline"]), 4)
                self.assertEqual([pt["elapsed_s"] for pt in a["timeline"]], [20.0, 30.0, 75.0, 120.0])
            finally:
                dash.stop_web()

    def test_sso_portal_rejects_pg_courses_false_ready_and_clicks_amigo_card_fallback(self):
        from PIL import Image
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        # 1. Homepage lines like 'PG Courses' / 'All Courses' must NEVER look like AMIGO My Courses
        homepage_lines = [
            OcrLine("THE WORLD'S", 54, 147, 290, 34),
            OcrLine("DIGITAL CAMPUS", 57, 198, 355, 33),
            OcrLine("Apply Now", 1548, 45, 63, 12),
            OcrLine("G'gin/Register", 1649, 45, 89, 12),
            OcrLine("Student Support", 1772, 45, 97, 12),
            OcrLine("Discover Our In-Demand Online Programs", 55, 640, 383, 18),
            OcrLine("PG Courses", 120, 693, 70, 13),
            OcrLine("All Courses", 54, 693, 60, 13),
        ]
        self.assertFalse(OSMoodleController._is_amigo_ready_screen(homepage_lines))
        self.assertTrue(OSMoodleController._is_portal_screen(homepage_lines))

        # 2. Digital Campus dashboard where WinRT OCR only reads 'AMIGO' on tile (not white footer text)
        dc_lines = [
            OcrLine("Platform Overview", 600, 120, 140, 16),
            OcrLine("Post Your Queries", 420, 460, 120, 18),
            OcrLine("AMIGO", 704, 139, 75, 20),
            OcrLine("beSocial", 698, 275, 88, 18),
        ]
        nav = OSMoodleController.__new__(OSMoodleController)
        nav.config = MagicMock()
        nav.config.get.return_value = True
        nav.dashboard = None
        nav.dashboard_url = "https://amigo.amityonline.com/my/courses.php"
        nav._credentials = {"quiz": {"username": "u@amityonline.com", "password": "pw"}}
        nav._recovering_session = False

        login_lines = [
            OcrLine("Hi, Welcome to AMIGO", 900, 120, 220, 22),
            OcrLine("Username", 900, 160, 90, 18),
            OcrLine("Password", 900, 220, 90, 18),
            OcrLine("Log in", 900, 340, 80, 25),
        ]
        modal_lines = [
            OcrLine("Login With Email", 200, 230, 120, 20),
            OcrLine("Email Id/Form Id", 180, 300, 140, 22),
            OcrLine("Password", 180, 360, 90, 22),
            OcrLine("Log In", 240, 470, 100, 30),
        ]
        ready_lines = [
            OcrLine("Amigo Dashboard", 150, 40, 130, 20),
            OcrLine("Course overview", 260, 140, 160, 24),
        ]
        img = Image.new("RGB", (1920, 932), color=(255, 255, 255))
        bbox = (0, 0, 1920, 932)
        screens = [login_lines, homepage_lines, modal_lines, dc_lines, ready_lines]
        idx = {"i": 0}

        async def fake_cap(label=None):
            i = min(idx["i"], len(screens) - 1)
            return img, bbox, screens[i]

        async def fake_nav(url, wait_seconds=2.0):
            idx["i"] = 1

        async def fake_wait(*args, **kwargs):
            return True

        nav.browser = MagicMock()
        nav.browser.capture_and_ocr = AsyncMock(side_effect=fake_cap)
        nav.browser.navigate_quiz = AsyncMock(side_effect=fake_nav)
        nav.browser.wait_for_page_load = AsyncMock(side_effect=fake_wait)
        nav.browser.switch_to_tab = AsyncMock()
        nav.browser.close_current_tab = AsyncMock()
        clicks = []

        def fake_click(x, y):
            clicks.append((x, y))
            if idx["i"] == 1 and x > 1600:
                idx["i"] = 2
            elif idx["i"] == 2 and y >= 450:
                idx["i"] = 3
            elif idx["i"] == 3 and 700 <= x <= 790:
                idx["i"] = 4

        with (
            patch("src_os.os_moodle.click_at", side_effect=fake_click),
            patch("src_os.os_moodle.hotkey"),
            patch("src_os.os_moodle.press_key"),
            patch("src_os.os_moodle.type_human"),
            patch("src_os.os_moodle.human_delay", new=AsyncMock()),
        ):
            ok = asyncio.run(nav.ensure_quiz_logged_in())

        self.assertTrue(ok)
        # Navigated once to amityonline.com, never bounced back after reaching Digital Campus
        self.assertEqual(nav.browser.navigate_quiz.await_count, 1)
        # Clicked near AMIGO card (704+37=741, 139+10=149)
        self.assertTrue(any(700 <= x <= 790 and 130 <= y <= 170 for x, y in clicks), f"clicks={clicks}")

    def test_sso_portal_never_clicks_login_with_otp_and_switches_to_email_password(self):
        from PIL import Image
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        img = Image.new("RGB", (600, 620), color=(255, 255, 255))
        bbox = (0, 0, 600, 620)
        # Modal stuck on OTP sub-tab (no Password box) -> must click 'Login With Email', never OTP
        otp_subtab_lines = [
            OcrLine("Amity University Online", 103, 46, 374, 33),
            OcrLine("Student Login", 177, 79, 225, 33),
            OcrLine("Register", 169, 142, 64, 17),
            OcrLine("Student Login", 282, 142, 111, 17),
            OcrLine("Enter your details here to login to your account", 78, 194, 425, 18),
            OcrLine("Login With Email", 152, 228, 133, 17),
            OcrLine("C) Login With OTP", 306, 224, 155, 24),
            OcrLine("Mobile No.", 148, 303, 100, 14),
            OcrLine("Send OTP", 240, 484, 100, 23),
        ]
        # Email sub-tab where faint placeholder 'Email Id/Form Id' was missed by OCR
        email_no_placeholder_lines = [
            OcrLine("Amity University Online", 103, 46, 374, 33),
            OcrLine("Student Login", 177, 79, 225, 33),
            OcrLine("Register", 169, 142, 64, 17),
            OcrLine("Student Login", 282, 142, 111, 17),
            OcrLine("Enter your details here to login to your account", 78, 194, 425, 18),
            OcrLine("Login With OTP", 338, 228, 122, 17),
            OcrLine("Password", 52, 381, 73, 13),
            OcrLine("Forgot Password?", 38, 441, 171, 18),
            OcrLine("Log In", 255, 484, 70, 23),
        ]
        ready_lines = [
            OcrLine("Amigo Dashboard", 150, 40, 130, 20),
            OcrLine("Course overview", 260, 140, 160, 24),
        ]

        nav = OSMoodleController.__new__(OSMoodleController)
        nav.config = MagicMock()
        nav.config.get.return_value = True
        nav.dashboard = None
        nav.dashboard_url = "https://amigo.amityonline.com/my/courses.php"
        nav._credentials = {"quiz": {"username": "student@example.com", "password": "secret"}}
        nav._recovering_session = False

        screens = [otp_subtab_lines, email_no_placeholder_lines, ready_lines]
        idx = {"i": 0}
        clicks, typed = [], []

        async def fake_cap(label=None):
            return img, bbox, screens[min(idx["i"], len(screens) - 1)]

        def fake_click(x, y):
            clicks.append((x, y))
            # Never allow OTP click
            if 300 <= x <= 470 and 205 <= y <= 255:
                raise AssertionError(f"Clicked 'Login With OTP' zone at {(x, y)}! clicks={clicks}")
            if idx["i"] == 0 and 145 <= x <= 290 and 220 <= y <= 255:
                idx["i"] = 1
            elif idx["i"] == 1 and y >= 470:
                idx["i"] = 2

        nav.browser = MagicMock()
        nav.browser.capture_and_ocr = AsyncMock(side_effect=fake_cap)
        nav.browser.navigate_quiz = AsyncMock()
        nav.browser.wait_for_page_load = AsyncMock(return_value=True)

        with (
            patch("src_os.os_moodle.click_at", side_effect=fake_click),
            patch("src_os.os_moodle.hotkey"),
            patch("src_os.os_moodle.press_key"),
            patch("src_os.os_moodle.type_human", side_effect=lambda t: typed.append(t)),
            patch("src_os.os_moodle.human_delay", new=AsyncMock()),
            patch("src_os.os_moodle.asyncio.sleep", new=AsyncMock()),
        ):
            ok = asyncio.run(nav._login_via_amity_portal())

        self.assertTrue(ok)
        self.assertEqual(typed, ["student@example.com", "secret"])
        self.assertTrue(any(145 <= x <= 290 and 220 <= y <= 255 for x, y in clicks), f"clicks={clicks}")

    def test_sso_portal_real_1920x932_scale_targets_email_not_password_box(self):
        from PIL import Image
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        img = Image.new("RGB", (1920, 932), color=(245, 247, 250))
        bbox = (0, 0, 1920, 932)
        # Exact OCR observed on 1920x932 Chrome (pre-error): Email cy=455 (440..470), Password cy=502 (487..517)
        # Note: faint placeholders 'Email Id/Form Id' & 'Password' are omitted, radio line merged with OTP,
        # and 'Forgot Password?' OCR'd as 'ot Password?'
        modal_1920 = [
            OcrLine("Amity University Online", 843, 285, 234, 21),
            OcrLine("Student Login", 890, 307, 140, 20),
            OcrLine("Register", 885, 345, 40, 11),
            OcrLine("Log n", 997, 344, 28, 11),
            OcrLine("Enter your details here to Login to your account", 827, 376, 266, 12),
            OcrLine("Logn With Email (D Login Wth OTP", 873, 396, 194, 15),
            OcrLine("au Line.ccm", 811, 450, 143, 10),
            OcrLine("ot Password?", 829, 535, 80, 9),
            OcrLine("Log In", 938, 562, 44, 15),
        ]
        ready_lines = [
            OcrLine("Amigo Dashboard", 150, 40, 130, 20),
            OcrLine("Course overview", 260, 140, 160, 24),
        ]

        nav = OSMoodleController.__new__(OSMoodleController)
        nav.config = MagicMock()
        nav.config.get.return_value = True
        nav.dashboard = None
        nav.dashboard_url = "https://amigo.amityonline.com/my/courses.php"
        nav._credentials = {"quiz": {"username": "ayushdayal@amityonline.com", "password": "secret"}}
        nav._recovering_session = False

        idx = {"i": 0}
        events = []

        async def fake_cap(label=None):
            return img, bbox, modal_1920 if idx["i"] == 0 else ready_lines

        def fake_click(x, y):
            events.append(("click", x, y))
            if y >= 555:
                idx["i"] = 1

        nav.browser = MagicMock()
        nav.browser.capture_and_ocr = AsyncMock(side_effect=fake_cap)
        nav.browser.navigate_quiz = AsyncMock()
        nav.browser.wait_for_page_load = AsyncMock(return_value=True)

        with (
            patch("src_os.os_moodle.click_at", side_effect=fake_click),
            patch("src_os.os_moodle.hotkey"),
            patch("src_os.os_moodle.press_key"),
            patch("src_os.os_moodle.type_human", side_effect=lambda t: events.append(("type", t))),
            patch("src_os.os_moodle.human_delay", new=AsyncMock()),
            patch("src_os.os_moodle.asyncio.sleep", new=AsyncMock()),
        ):
            ok = asyncio.run(nav._login_via_amity_portal())

        self.assertTrue(ok)
        # First typed string (username) MUST follow a click inside Email box (440..470), NOT Password box (487..517)
        email_click = events[0]
        pass_click = next(ev for i, ev in enumerate(events) if ev[0] == "click" and i > 0 and events[i - 1] == ("type", "ayushdayal@amityonline.com"))
        self.assertTrue(440 <= email_click[2] <= 470, f"Username clicked y={email_click[2]} outside Email box 440..470! events={events}")
        self.assertTrue(487 <= pass_click[2] <= 517, f"Password clicked y={pass_click[2]} outside Password box 487..517! events={events}")

    def test_sso_portal_dismisses_chrome_autofill_popup_and_clicks_left_safe_zone(self):
        from PIL import Image
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        # Crop at exact 1920x932 scale with left margin x=128..445 and center cx=286
        img = Image.new("RGB", (606, 434), color=(245, 247, 250))
        bbox = (0, 0, 606, 434)
        modal_pre = [
            OcrLine("Amity University Online", 169, 37, 234, 21),
            OcrLine("Student Login", 216, 58, 140, 20),
            OcrLine("Register", 210, 97, 41, 11),
            OcrLine("Log n", 323, 96, 28, 11),
            OcrLine("Enter your details here to Login to your account", 153, 128, 266, 12),
            OcrLine("Logn With Email (D Login Wth OTP", 199, 148, 194, 15),
            OcrLine("Email Id/Form Id", 136, 195, 85, 10),
            OcrLine("Password", 136, 243, 50, 10),
            OcrLine("Forgot Password?", 136, 277, 85, 10),
            OcrLine("Log In", 264, 305, 44, 15),
        ]
        ready_lines = [
            OcrLine("Amigo Dashboard", 150, 40, 130, 20),
            OcrLine("Course overview", 260, 140, 160, 24),
        ]

        nav = OSMoodleController.__new__(OSMoodleController)
        nav.config = MagicMock()
        nav.config.get.return_value = True
        nav.dashboard = None
        nav.dashboard_url = "https://amigo.amityonline.com/my/courses.php"
        nav._credentials = {"quiz": {"username": "ayushdayal@amityonline.com", "password": "secret"}}
        nav._recovering_session = False

        idx = {"i": 0}
        events = []

        async def fake_cap(label=None):
            return img, bbox, modal_pre if idx["i"] == 0 else ready_lines

        def fake_click(x, y):
            events.append(("click", x, y))
            # Chrome 'Manage passwords...' popup zone below Email covers x=225..457, y=220..325
            if len(events) >= 3 and 225 <= x <= 457 and 220 <= y <= 325:
                raise AssertionError(f"Clicked inside Chrome 'Manage passwords...' popup zone {(x, y)}! events={events}")
            if 300 <= y <= 325 and 130 <= x < 225:
                idx["i"] = 1

        nav.browser = MagicMock()
        nav.browser.capture_and_ocr = AsyncMock(side_effect=fake_cap)
        nav.browser.navigate_quiz = AsyncMock()
        nav.browser.wait_for_page_load = AsyncMock(return_value=True)

        with (
            patch("src_os.os_moodle.click_at", side_effect=fake_click),
            patch("src_os.os_moodle.hotkey"),
            patch("src_os.os_moodle.press_key", side_effect=lambda vk: events.append(("key", vk))),
            patch("src_os.os_moodle.type_human", side_effect=lambda t: events.append(("type", t))),
            patch("src_os.os_moodle.human_delay", new=AsyncMock()),
            patch("src_os.os_moodle.asyncio.sleep", new=AsyncMock()),
        ):
            ok = asyncio.run(nav._login_via_amity_portal())

        self.assertTrue(ok)
        # Must click neutral header text (y <= 145) before Log In to dismiss password dropdown cleanly
        type_pw_idx = events.index(("type", "secret"))
        post_pw_clicks = [ev for ev in events[type_pw_idx + 1:] if ev[0] == "click"]
        self.assertTrue(
            len(post_pw_clicks) >= 2 and post_pw_clicks[0][2] <= 145,
            f"Expected neutral blur click on modal header before Log In submit! events={events}",
        )

    def test_cloudflare_tunnel_token_auth_and_telegram_startup_ping(self):
        import io
        import json
        import tempfile
        import urllib.error
        import urllib.request
        from pathlib import Path
        from src_os.web_dashboard import WebMirrorDashboard

        dash = WebMirrorDashboard(port=0, enable_terminal=False)
        url = dash.start_web()
        try:
            # 1. Local direct request succeeds without token
            res_local = json.loads(urllib.request.urlopen(f"{url}/api/state", timeout=3).read().decode("utf-8"))
            self.assertEqual(res_local["web_url"], url)

            # 2. Mock Cloudflare tunnel process yielding temporary trycloudflare.com URL
            fake_proc = MagicMock()
            fake_proc.poll.return_value = None
            fake_proc.stdout = io.StringIO(
                "2026-12-05T05:00:00Z INF Requesting new quick Tunnel on trycloudflare.com...\n"
                "2026-12-05T05:00:02Z INF +----------------------------------------------------------------+\n"
                "2026-12-05T05:00:02Z INF |  https://quiz-live-remote-test.trycloudflare.com               |\n"
                "2026-12-05T05:00:02Z INF +----------------------------------------------------------------+\n"
            )
            with (
                patch("web.tunnel._find_cloudflared_exe", return_value=r"C:\Program Files (x86)\cloudflared\cloudflared.exe"),
                patch("web.tunnel.subprocess.Popen", return_value=fake_proc),
            ):
                tunnel_url = dash.start_tunnel(timeout=3.0)

            self.assertIsNotNone(tunnel_url)
            self.assertIn("https://quiz-live-remote-test.trycloudflare.com/?token=", tunnel_url)
            token = tunnel_url.split("?token=", 1)[1]
            self.assertGreaterEqual(len(token), 12)

            # 3. Tunneled requests (CF-Connecting-IP header) require valid token, query/cookie/header accepted
            req_unauth = urllib.request.Request(f"{url}/api/state", headers={"CF-Connecting-IP": "1.2.3.4"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_unauth, timeout=3)
            self.assertEqual(ctx.exception.code, 403)

            # Opening /?token=... sets HttpOnly cookie and serves HTML containing token JS propagation
            req_root = urllib.request.Request(f"{url}/?token={token}", headers={"CF-Connecting-IP": "1.2.3.4"})
            with urllib.request.urlopen(req_root, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                set_cookie = resp.headers.get("Set-Cookie", "")
                self.assertIn(f"quiz_dash_token={token}", set_cookie)
                html = resp.read().decode("utf-8")
                self.assertIn("X-Dash-Token", html)

            # Subsequent tunneled /api/state works with Cookie or X-Dash-Token
            req_hdr = urllib.request.Request(
                f"{url}/api/state", headers={"CF-Connecting-IP": "1.2.3.4", "X-Dash-Token": token}
            )
            state_remote = json.loads(urllib.request.urlopen(req_hdr, timeout=3).read().decode("utf-8"))
            self.assertEqual(state_remote["tunnel_url"], tunnel_url)

            # 4. Telegram startup notification resolves chat_id from getUpdates, persists it, and sends link
            with tempfile.TemporaryDirectory() as tmpd:
                tmp_path = Path(tmpd)
                chat_cache = tmp_path / "telegram_chat_id.txt"
                sent_payloads = []

                class _FakeResp:
                    def __init__(self, obj):
                        self._data = json.dumps(obj).encode("utf-8")

                    def read(self):
                        return self._data

                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False

                def fake_urlopen(req, timeout=8):
                    req_url = req.full_url if hasattr(req, "full_url") else str(req)
                    if "/getUpdates" in req_url:
                        return _FakeResp({"ok": True, "result": [{"update_id": 1, "message": {"chat": {"id": 987654321, "type": "private"}}}]})
                    if "/sendMessage" in req_url:
                        body = json.loads(req.data.decode("utf-8"))
                        sent_payloads.append((req_url, body))
                        return _FakeResp({"ok": True, "result": {"message_id": 42}})
                    raise AssertionError(f"Unexpected URL: {req_url}")

                with (
                    patch("web.tunnel._load_telegram_config", return_value=("123456:TESTTOKEN", None)),
                    patch("web.tunnel._telegram_chat_cache_path", return_value=chat_cache),
                    patch("web.tunnel.urllib.request.urlopen", side_effect=fake_urlopen),
                ):
                    ok = dash.notify_telegram_start(
                        tunnel_url=tunnel_url,
                        courses=["CSE433", "CSIT120"],
                        mode_label="Night (Mode 1)",
                    )

                self.assertTrue(ok)
                self.assertEqual(chat_cache.read_text(encoding="utf-8").strip(), "987654321")
                self.assertEqual(len(sent_payloads), 1)
                self.assertIn("bot123456:TESTTOKEN/sendMessage", sent_payloads[0][0])
                self.assertEqual(sent_payloads[0][1]["chat_id"], "987654321")
                self.assertIn(tunnel_url, sent_payloads[0][1]["text"])
                self.assertIn("CSE433", sent_payloads[0][1]["text"])
        finally:
            dash.stop_web()
            fake_proc.terminate.assert_called_once()

    def test_explore_modules_force_reloads_current_module_page_before_rescan(self):
        from PIL import Image, ImageDraw
        from src_os.os_moodle import OSMoodleController
        from src_os.os_vision import OcrLine

        bbox = (0, 0, 1280, 720)
        # Green 'Done' pixel badge below card vs gray 'To do' badge
        stale_img = Image.new("RGB", (1280, 720), (245, 247, 250))
        ImageDraw.Draw(stale_img).rectangle([310, 260, 390, 285], fill=(200, 205, 212))  # gray To do

        fresh_img = Image.new("RGB", (1280, 720), (245, 247, 250))
        ImageDraw.Draw(fresh_img).rectangle([310, 260, 390, 285], fill=(22, 163, 74))  # green Done

        stale_lines = [
            OcrLine("#Module 3 : Constructors", 290, 120, 260, 24),
            OcrLine("Quiz : 3.1.3 Types of Constructors", 300, 220, 260, 22),
            OcrLine("To do", 320, 265, 50, 16),
        ]
        fresh_lines = [
            OcrLine("#Module 3 : Constructors", 290, 120, 260, 24),
            OcrLine("Quiz : 3.1.3 Types of Constructors", 300, 220, 260, 22),
            OcrLine("Done", 320, 265, 50, 16),
        ]

        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle._recovering_session = False
        moodle.config = MagicMock()
        moodle.config.get.return_value = False
        moodle.dashboard = None
        moodle.memory = MagicMock()
        moodle.memory.has_site_map.return_value = True

        state = {"reloaded": False}

        async def fake_cap(label=None):
            if state["reloaded"]:
                return fresh_img, bbox, fresh_lines
            return stale_img, bbox, stale_lines

        async def fake_reload(wait=True, label="reloaded page"):
            state["reloaded"] = True
            return True

        moodle.browser = MagicMock()
        moodle.browser.capture_and_ocr = AsyncMock(side_effect=fake_cap)
        moodle.browser.wait_for_page_load = AsyncMock(return_value=True)
        moodle.browser.scroll_to_top = AsyncMock()
        moodle.browser.scroll_down = AsyncMock()
        moodle.browser.reload_quiz = AsyncMock(side_effect=fake_reload)
        moodle.browser.save_image = MagicMock()

        res = asyncio.run(moodle.explore_modules([3], force=True))
        moodle.browser.reload_quiz.assert_awaited()
        items = res["module_3"]["items"]
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["is_completed"], f"Expected refreshed Done=True after reload_quiz! items={items}")

    def test_live_chrome_view_updates_from_capture_and_wait_without_disk_spam(self):
        import io
        import os
        import tempfile
        import time
        from src_os.os_browser import OSBrowserManager
        from src_os.web_dashboard import WebMirrorDashboard

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_shots = Path(tmpdir)
            stale_shot = tmp_shots / "20261205_111802_OS_LOGIN_CHECK.png"
            Image.new("RGB", (800, 600), (15, 15, 15)).save(stale_shot, format="PNG")
            old_ts = time.time() - 120.0
            os.utime(stale_shot, (old_ts, old_ts))

            dash = WebMirrorDashboard(port=0, enable_terminal=False)
            url = dash.start_web()
            self.addCleanup(dash.stop_web)

            cfg = MagicMock()
            cfg.get.side_effect = lambda key, default=None: default
            browser = OSBrowserManager(config=cfg, dashboard=dash)
            browser.quiz_hwnd = 12345
            browser.focus_quiz = MagicMock(return_value=False)
            browser.get_quiz_content_rect = MagicMock(return_value=(0, 0, 1400, 900))
            browser.get_chrome_loading_strip_rect = MagicMock(return_value=(0, 0, 100, 50))
            browser.ocr = MagicMock()
            browser.ocr.recognize_image = AsyncMock(return_value=[])

            frame_a = Image.new("RGB", (1400, 900), (210, 40, 40))
            frame_b = Image.new("RGB", (1400, 900), (30, 80, 220))
            black_frame = Image.new("RGB", (1400, 900), (0, 0, 0))
            frame_c = Image.new("RGB", (1400, 900), (40, 200, 70))

            with patch("web.bridge.SCREENSHOTS_DIR", tmp_shots), \
                 patch("src_os.os_browser.SCREENSHOTS_DIR", tmp_shots):
                # 1. Verify HTML uses double-buffered Image preload + retry reset on error + seq key
                with urllib.request.urlopen(f"{url}/", timeout=5) as resp:
                    html = resp.read().decode("utf-8")
                    self.assertIn("loadingShotKey", html)
                    self.assertIn("new Image()", html)
                    self.assertIn("pollBusy", html)

                # 2. capture_and_ocr(label=None) must stream live frame without writing PNG spam
                with patch("src_os.os_browser.capture_region", side_effect=[frame_a, frame_b]):
                    asyncio.run(browser.capture_and_ocr(label=None))
                    asyncio.run(browser.capture_and_ocr(label=None))

                self.assertEqual(
                    len(list(tmp_shots.glob("*.png"))), 1,
                    "label=None captures must stream in-memory instead of spamming disk PNGs"
                )

                # Black frames should not overwrite valid live frame
                browser._push_live_frame(black_frame, label="blank", force=True)

                with urllib.request.urlopen(f"{url}/api/state", timeout=5) as resp:
                    state = json.loads(resp.read().decode("utf-8"))
                    shot_meta = state["latest_screenshot"]
                    self.assertIsNotNone(shot_meta)
                    self.assertEqual(shot_meta["seq"], 2)
                    self.assertNotIn("OS_LOGIN_CHECK", shot_meta["name"])

                with urllib.request.urlopen(f"{url}/api/latest-screenshot", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get("Content-Type"), "image/jpeg")
                    cc = (resp.headers.get("Cache-Control") or "").lower()
                    self.assertIn("no-store", cc)
                    self.assertIn("no-cache", cc)
                    self.assertEqual((resp.headers.get("Pragma") or "").lower(), "no-cache")
                    served = Image.open(io.BytesIO(resp.read()))
                    self.assertLessEqual(served.width, 1280)
                    r, g, b = served.getpixel((served.width // 2, served.height // 2))
                    self.assertGreater(b, r, f"Expected frame_b (blue) to overwrite frame_a (red), got {(r, g, b)}")

                # 3. wait_for_page_load poll captures must advance live view after throttle interval
                time.sleep(0.85)
                strip_idle = Image.new("RGB", (100, 50), (240, 240, 240))
                cap_count = {"n": 0}

                def _wait_cap(_rect):
                    idx = cap_count["n"]
                    cap_count["n"] += 1
                    if idx % 2 == 0:
                        return strip_idle
                    return frame_b if idx == 1 else frame_c

                with patch("src_os.os_browser.capture_region", side_effect=_wait_cap):
                    ok = asyncio.run(browser.wait_for_page_load(
                        timeout=3.0, min_wait=0.02, poll_interval=0.02, label="topic"
                    ))
                    self.assertTrue(ok)

                with urllib.request.urlopen(f"{url}/api/state", timeout=5) as resp:
                    state2 = json.loads(resp.read().decode("utf-8"))
                    self.assertGreaterEqual(state2["latest_screenshot"]["seq"], 3)

    def test_web_dashboard_pause_button_and_automation_pause_resume(self):
        from src_os.os_browser import OSBrowserManager
        from src_os.web_dashboard import WebMirrorDashboard

        dash = WebMirrorDashboard(port=0, enable_terminal=False)
        dash.set_status("SOLVING", "▶")
        url = dash.start_web()
        self.addCleanup(dash.stop_web)

        with urllib.request.urlopen(f"{url}/", timeout=5) as resp:
            html = resp.read().decode("utf-8")
            self.assertIn('id="btnPause"', html)
            self.assertIn("togglePause(", html)

        # Remote proxied POST /api/pause without token must be rejected (403)
        req_unauth = urllib.request.Request(
            f"{url}/api/pause",
            data=json.dumps({"paused": True}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Forwarded-For": "1.2.3.4"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req_unauth, timeout=5)
        self.assertEqual(ctx.exception.code, 403)

        # Authorized POST /api/pause pauses dashboard & saves previous status
        req_pause = urllib.request.Request(
            f"{url}/api/pause",
            data=json.dumps({"paused": True}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Forwarded-For": "1.2.3.4",
                "X-Dash-Token": dash._access_token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req_pause, timeout=5) as resp:
            res_p = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res_p["paused"])
            self.assertEqual(res_p["status"], "PAUSED")

        # While paused, OSBrowserManager.capture_and_ocr must wait without touching Chrome focus/screen
        cfg = MagicMock()
        cfg.get.side_effect = lambda key, default=None: default
        browser = OSBrowserManager(config=cfg, dashboard=dash)
        browser.focus_quiz = MagicMock(return_value=False)
        browser.get_quiz_content_rect = MagicMock(return_value=(0, 0, 800, 600))
        browser.ocr = MagicMock()
        browser.ocr.recognize_image = AsyncMock(return_value=[])
        frame = Image.new("RGB", (800, 600), (220, 220, 220))

        events = []

        def _cap(_rect):
            events.append("captured")
            return frame

        async def _run_paused_capture():
            task = asyncio.create_task(browser.capture_and_ocr(label=None))
            await asyncio.sleep(0.35)
            # Still paused -> must not have focused or captured Chrome yet
            self.assertFalse(task.done())
            self.assertEqual(events, [])
            browser.focus_quiz.assert_not_called()

            # Resume via HTTP POST /api/pause {"paused": false}
            def _post_resume():
                req_res = urllib.request.Request(
                    f"{url}/api/pause",
                    data=json.dumps({"paused": False}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_res, timeout=5) as r:
                    return json.loads(r.read().decode("utf-8"))

            res_u = await asyncio.to_thread(_post_resume)
            self.assertFalse(res_u["paused"])
            self.assertEqual(res_u["status"], "SOLVING")

            await asyncio.wait_for(task, timeout=3.0)
            self.assertEqual(events, ["captured"])

        with patch("src_os.os_browser.capture_region", side_effect=_cap):
            asyncio.run(_run_paused_capture())

    def test_capture_region_and_browser_recover_from_win32_screen_grab_failed(self):
        from src_os import os_vision
        from src_os.os_browser import OSBrowserManager

        # 1. capture_region must retry transient OSError("screen grab failed") AND support full-screen crop fallback
        full_img = Image.new("RGB", (1920, 1080), (50, 140, 220))
        transient_calls = {"n": 0}

        def fake_grab_transient(bbox=None):
            transient_calls["n"] += 1
            if transient_calls["n"] <= 2 and bbox is not None:
                raise OSError("screen grab failed")
            return full_img

        with patch.object(os_vision.ImageGrab, "grab", side_effect=fake_grab_transient), \
             patch("time.sleep"):
            crop = os_vision.capture_region((10, 20, 810, 620))
            self.assertEqual(crop.size, (800, 600))

        # 2. capture_and_ocr must wait/recover across multi-second OSError bursts
        mgr = OSBrowserManager(config=MagicMock())
        mgr.quiz_hwnd = 999
        mgr.config.get.side_effect = lambda k, d=None: True if k == "night.enabled" else d
        mgr.focus_quiz = MagicMock(return_value=False)
        mgr.get_quiz_content_rect = MagicMock(return_value=(0, 80, 1280, 720))
        mgr.get_chrome_loading_strip_rect = MagicMock(return_value=(0, 0, 100, 50))
        mgr.ocr = MagicMock()
        mgr.ocr.recognize_image = AsyncMock(return_value=[])

        ok_vp = Image.new("RGB", (1280, 640), (240, 240, 240))
        seq = [OSError("screen grab failed"), OSError("screen grab failed"), OSError("screen grab failed"), ok_vp]

        def _cap_seq(_rect):
            val = seq.pop(0) if len(seq) > 1 else seq[0]
            if isinstance(val, BaseException):
                raise val
            return val

        with patch("src_os.os_browser.capture_region", side_effect=_cap_seq), \
             patch("src_os.os_browser.asyncio.sleep", AsyncMock()):
            img, _, _ = asyncio.run(mgr.capture_and_ocr())
            self.assertEqual(img.size, (1280, 640))
            self.assertGreaterEqual(mgr.focus_quiz.call_count, 3)

        # 3. wait_for_page_load must survive transient OSError during polling without crashing
        strip_idle = Image.new("RGB", (100, 50), (240, 240, 240))
        wait_seq = [
            strip_idle, ok_vp,
            OSError("screen grab failed"),
            strip_idle, ok_vp,
            strip_idle, ok_vp,
            strip_idle, ok_vp,
        ]

        def _wait_seq(_rect):
            val = wait_seq.pop(0) if len(wait_seq) > 1 else wait_seq[0]
            if isinstance(val, BaseException):
                raise val
            return val

        with patch("src_os.os_browser.capture_region", side_effect=_wait_seq), \
             patch("src_os.os_browser.asyncio.sleep", AsyncMock()):
            settled = asyncio.run(mgr.wait_for_page_load(timeout=3.0, min_wait=0.01, poll_interval=0.01))
            self.assertTrue(settled)

    def test_undone_mode_discovers_courses_modules_and_solves_one_by_one(self):
        import sys as _sys
        import tempfile
        import run_os
        from src_os.os_moodle import OSMoodleController
        from src_os.os_orchestrator import OSOrchestrator
        from src_os.os_vision import OcrLine

        # 1. CLI --undone without --code parses cleanly with zero interactive prompts & topics/quizzes only
        with patch.object(_sys, "argv", ["run_os.py", "--undone"]), \
             patch("run_os.Prompt.ask", side_effect=AssertionError("Must not prompt!")), \
             patch("run_os.Confirm.ask", side_effect=AssertionError("Must not confirm!")):
            args = run_os.parse_args()
            self.assertTrue(args.undone)
            inp = run_os.get_interactive_inputs(args)
            self.assertTrue(inp["undone_mode"])
            self.assertTrue(inp["night_mode"])
            self.assertEqual(inp["courses"], [])
            self.assertEqual(inp["course_modules"], {})
            self.assertFalse(inp["include_assessment"])
            self.assertFalse(inp["include_feedback"])

        # 2. discover_undone_courses skips 100% Completed cards and keeps incomplete courses in order
        moodle = OSMoodleController.__new__(OSMoodleController)
        moodle.config = MagicMock()
        moodle.config.get.side_effect = lambda k, d=None: d
        moodle.dashboard = None
        moodle.dashboard_url = "https://amigo.amityonline.com/my/courses.php"
        moodle.browser = MagicMock()
        moodle.browser.navigate_quiz = AsyncMock()
        moodle.browser.scroll_to_top = AsyncMock()
        moodle.browser.scroll_down = AsyncMock()
        moodle.browser.wait_for_page_load = AsyncMock(return_value=True)
        moodle.recover_if_session_locked = AsyncMock(return_value=False)
        moodle.ensure_quiz_logged_in = AsyncMock(return_value=True)
        moodle._wait_for_course_overview_ready = AsyncMock()

        img = Image.new("RGB", (1920, 932), (245, 247, 250))
        bbox = (0, 0, 1920, 932)
        my_courses_lines = [
            OcrLine("My courses", 308, 91, 106, 18),
            OcrLine("Sort by course name v", 318, 233, 156, 14),
            OcrLine("Software Engineering (CSE433)-", 320, 502, 230, 16),
            OcrLine("100% Course Completed", 320, 613, 161, 14),
            OcrLine("View Course", 480, 660, 74, 9),
            OcrLine("Java OOP (CSIT120)-Semester", 658, 502, 246, 18),
            OcrLine("55% Course Completed", 658, 613, 161, 14),
            OcrLine("View Course", 835, 660, 74, 9),
            OcrLine("Network Basics (CSIT127)-", 989, 500, 206, 15),
            OcrLine("0% Course Completed", 989, 613, 150, 14),
            OcrLine("View Course", 1165, 660, 74, 9),
            OcrLine("Important Links", 100, 880, 120, 16),
        ]
        moodle.browser.capture_and_ocr = AsyncMock(return_value=(img, bbox, my_courses_lines))

        undone_courses = asyncio.run(moodle.discover_undone_courses())
        self.assertEqual(undone_courses, ["CSIT120", "CSIT127"])

        # 3. scan_course_overview_progress(None) auto-discovers all module cards & skips Not available/100%
        overview_lines = [
            OcrLine("Course Menu", 24, 127, 100, 14),
            OcrLine("Course", 400, 445, 60, 14),
            OcrLine("#Module 1 : Java Basics", 360, 520, 220, 20),
            OcrLine("100%", 360, 590, 45, 14),
            OcrLine("#Module 2 : Collections", 700, 520, 220, 20),
            OcrLine("45%", 700, 590, 45, 14),
            OcrLine("#Module 3 : Streams", 1040, 520, 200, 20),
            OcrLine("Let's Start", 1040, 590, 80, 14),
            OcrLine("#Module 4 : Threads", 360, 760, 200, 20),
            OcrLine("Not available", 360, 810, 100, 14),
            OcrLine("Not visible unless: #Module 5 is complete", 700, 810, 260, 14),
            OcrLine("Important Links", 100, 900, 120, 16),
        ]
        moodle._return_to_course_overview = AsyncMock(return_value=True)
        moodle.browser.capture_and_ocr = AsyncMock(return_value=(img, bbox, overview_lines))
        pct_map = asyncio.run(moodle.scan_course_overview_progress(None))
        self.assertEqual(pct_map.get(1), 100)
        self.assertEqual(pct_map.get(2), 45)
        self.assertEqual(pct_map.get(3), 0)
        self.assertIsNone(pct_map.get(4))
        self.assertNotIn(5, pct_map)

        # 4. OSOrchestrator.run_undone scans only undone modules, excludes Done/Feedback/Assessment, and sets item_batch_size=1
        with tempfile.TemporaryDirectory() as tmpdir:
            orch = OSOrchestrator.__new__(OSOrchestrator)
            orch._running = True
            orch._start_time = 0.0
            orch._accumulated_content = ""
            orch._topics_scraped = 0
            orch._total_quizzes = 0
            orch._total_content = 0
            orch._total_questions = 0
            orch.config = MagicMock()
            orch.config.get.side_effect = lambda k, d=None: {
                "night.enabled": True,
                "night.verify_passes": 1,
                "night.verify_cooldown": 0.0,
                "night.final_pass_cooldown": 0.0,
            }.get(k, d)
            orch.dashboard = MagicMock()
            orch.dashboard.quizzes_passed = 0
            orch.dashboard.quizzes_failed = 0
            orch.dashboard.error_count = 0
            orch.dashboard.update = AsyncMock()
            orch.dashboard.wait_if_paused = lambda: None
            orch.gemini = MagicMock()
            orch.browser = MagicMock()
            orch.browser.close = AsyncMock()
            orch.memory = MagicMock()
            orch.memory.quiz_results = {}
            orch.memory.get_stats.return_value = {}

            site_maps = {
                "module_2": {
                    "items": [
                        {"item_type": "topic", "quiz_number": "2.1.1", "text": "2.1.1 Done", "is_completed": True},
                        {"item_type": "topic", "quiz_number": "2.1.2", "text": "2.1.2 Left", "is_completed": False},
                        {"item_type": "quiz", "quiz_number": "2.1.2", "text": "Quiz 2.1.2", "is_completed": False},
                        {"item_type": "assessment", "quiz_number": "2.4", "text": "Mod 2 Test", "is_completed": False},
                        {"item_type": "feedback", "quiz_number": None, "text": "Feedback", "is_completed": False},
                    ]
                },
                "module_3": {
                    "items": [
                        {"item_type": "quiz", "quiz_number": "3.1", "text": "Quiz 3.1", "is_completed": False},
                    ]
                },
            }
            orch.memory.get_site_map.side_effect = lambda k: site_maps.get(k)

            orch.moodle = MagicMock()
            orch.moodle.discover_undone_courses = AsyncMock(return_value=["CSIT120"])
            orch.moodle.scan_course_overview_progress = AsyncMock(return_value={1: 100, 2: 45, 3: 0, 4: None})
            orch.moodle.explore_modules = AsyncMock()
            orch._launch_and_ready_browsers = AsyncMock(return_value=True)
            orch._activate_course = AsyncMock(return_value=True)
            orch._finish_summary = MagicMock()

            run_calls = []

            async def fake_run_queue(queue, mod_num, handle_assessments_inline=False, item_batch_size=5):
                run_calls.append((mod_num, item_batch_size, [(it["item_type"], it["quiz_number"]) for it in queue]))
                # Mark undone items complete so verify sweep sees 0 remaining
                for it in site_maps[f"module_{mod_num}"]["items"]:
                    if it["item_type"] in ("topic", "quiz"):
                        it["is_completed"] = True

            orch._run_queue = AsyncMock(side_effect=fake_run_queue)
            with patch("src_os.os_orchestrator.LOGS_DIR", Path(tmpdir)):
                asyncio.run(orch.run_undone(night_mode=True))

            self.assertEqual(len(run_calls), 2)
            self.assertEqual(run_calls[0], (2, 1, [("topic", "2.1.2"), ("quiz", "2.1.2")]))
            self.assertEqual(run_calls[1], (3, 1, [("quiz", "3.1")]))


class TestV3MergedFixes(unittest.TestCase):
    def test_v3_merged_fixes_config_settings_watchdog_memory_and_dom_guards(self):
        import tempfile
        import threading
        from run_os import apply_night_config_overrides
        from src.memory_manager import MemoryManager
        from src.orchestrator import Orchestrator
        from src.quiz_scraper import QuizScraper
        from src.utils import Config, QuizOption, is_in_range, parse_quiz_number

        # O-01: night overrides write cleanly onto Config._settings
        cfg = Config()
        apply_night_config_overrides(cfg)
        self.assertTrue(cfg.get("night.enabled"))
        self.assertIs(cfg.get("captcha.sound_alert"), False)
        self.assertGreaterEqual(cfg.get("gemini.max_wait_seconds"), 120)
        self.assertGreaterEqual(cfg.get("quiz.max_reattempts"), 4)

        # L-01: strict quiz number parsing & tuple-padded range checks
        self.assertIsNone(parse_quiz_number("Quiz 1.1.B"))
        self.assertIsNone(parse_quiz_number("Section 1.1.1.2"))
        self.assertEqual(parse_quiz_number("Assessment 2.1.3"), "2.1.3")
        self.assertTrue(is_in_range("1.1.4", "1.1", "1.1"))
        self.assertFalse(is_in_range("1.2.1", "1.1", "1.1"))

        # L-21: atomic _save_json writes final file with no leftover .tmp
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            mem = MemoryManager.__new__(MemoryManager)
            mem._files = {"site_map": tmp_path / "site_map.json"}
            mem._save_json("site_map", {"k": "v"})
            self.assertTrue((tmp_path / "site_map.json").exists())
            self.assertFalse((tmp_path / "site_map.json.tmp").exists())
            self.assertEqual(
                json.loads((tmp_path / "site_map.json").read_text(encoding="utf-8")),
                {"k": "v"},
            )

        # O-08: WinOcrWorker._read_line_with_timeout kills hung PowerShell worker
        worker = WinOcrWorker()
        release = threading.Event()
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdout.readline = lambda: (release.wait(2.0), "")[1]
        worker._proc = fake_proc
        try:
            with self.assertRaises(TimeoutError):
                worker._read_line_with_timeout(timeout=0.05)
            self.assertTrue(fake_proc.kill.called or worker._proc is None)
        finally:
            release.set()
            worker._proc = None

        # O-03: wait_if_captcha respects should_stop immediately without OCR capture
        ctrl = OSMoodleController.__new__(OSMoodleController)
        ctrl.config = cfg
        ctrl.browser = MagicMock()
        ctrl.browser.capture_and_ocr = AsyncMock()
        ctrl.dashboard = None
        res = asyncio.run(ctrl.wait_if_captcha(should_stop=lambda: True))
        self.assertFalse(res)
        self.assertEqual(ctrl.browser.capture_and_ocr.await_count, 0)

        ctrl.browser.get_quiz_content_rect = MagicMock()
        with patch.object(cfg, "get", return_value=False):
            res_login = asyncio.run(ctrl._wait_for_login_captcha_and_submit(should_stop=lambda: True))
        self.assertFalse(res_login)
        self.assertEqual(ctrl.browser.get_quiz_content_rect.call_count, 0)

        # L-03 & L-04: out-of-bounds container refuses guess; Strategy 0 uses _input_element
        scraper = QuizScraper(cfg)
        page = MagicMock()
        page.query_selector_all = AsyncMock(return_value=[AsyncMock()])
        page.evaluate = AsyncMock()
        self.assertIsNone(asyncio.run(scraper._get_question_container(page, 2)))

        inp = AsyncMock()
        inp.is_checked = AsyncMock(return_value=True)
        opt = QuizOption(index=0, letter="A", text="Yes", element=MagicMock())
        opt._input_element = inp
        self.assertTrue(asyncio.run(scraper.select_option(page, opt, question_number=1)))
        self.assertEqual(page.evaluate.await_count, 1)
        self.assertEqual(inp.is_checked.await_count, 1)

        # L-06: _solve_all_pages returns False when no questions are scraped
        orch = Orchestrator.__new__(Orchestrator)
        orch._running = True
        orch.config = cfg
        orch.dashboard = MagicMock()
        orch.activity = MagicMock()
        orch.browser = MagicMock()
        orch.captcha = MagicMock()
        orch.captcha.wait_if_paused = AsyncMock()
        orch.captcha.check_for_captcha = AsyncMock(return_value=False)
        orch._ensure_quiz_logged_in = AsyncMock()
        orch.submitter = MagicMock()
        orch.scraper = MagicMock()
        orch.scraper.scrape_all_questions = AsyncMock(return_value=[])
        orch.scraper.has_next_page = AsyncMock(return_value=False)
        orch.scraper.click_next_page = AsyncMock(return_value=False)
        empty_page = MagicMock()
        empty_page.screenshot = AsyncMock()
        empty_page.wait_for_timeout = AsyncMock()
        orch.browser.get_quiz_page = AsyncMock(return_value=empty_page)
        self.assertFalse(asyncio.run(orch._solve_all_pages(empty_page)))

        # O-07: _safe_client_rect raises RuntimeError on invalid window rectangle (never returns 1280x720)
        from src_os.os_browser import OSBrowserManager
        obm = OSBrowserManager.__new__(OSBrowserManager)
        obm.quiz_hwnd = 999
        with patch("src_os.os_browser.user32.IsIconic", return_value=0), \
             patch("src_os.os_browser.focus_and_maximize"), \
             patch("src_os.os_browser.get_client_screen_rect", return_value=(-32000, -32000, -31000, -31000)), \
             patch("src_os.os_browser.time.sleep"):
            with self.assertRaises(RuntimeError):
                obm._safe_client_rect()

        # O-10: _load_credentials logs invalid YAML instead of swallowing silently
        with tempfile.TemporaryDirectory() as tmpcred:
            cred_root = Path(tmpcred)
            (cred_root / "config").mkdir(parents=True, exist_ok=True)
            (cred_root / "config" / "credentials.yaml").write_text(": bad: [yaml", encoding="utf-8")
            with patch("src_os.os_moodle.PERSISTENT_DIR", cred_root), \
                 self.assertLogs("quiz_solver", level="ERROR") as log_cm:
                loaded = OSMoodleController._load_credentials()
            self.assertEqual(loaded, {})
            self.assertTrue(any("credentials" in line.lower() for line in log_cm.output))

        # N-04: unreadable grade counts as FAILED after retry (never PASSED)
        orch_n04 = OSOrchestrator.__new__(OSOrchestrator)
        orch_n04._running = True
        orch_n04.dashboard = MagicMock()
        orch_n04.memory = MagicMock()
        orch_n04.moodle = MagicMock()
        orch_n04.moodle.extract_grade = AsyncMock(return_value={"grade_percentage": None, "marks": None})
        with patch("src_os.os_orchestrator.asyncio.sleep", AsyncMock()):
            ok_grade = asyncio.run(
                orch_n04._finalize_quiz_grade({"quiz_number": "1.1"}, 1, "1.1", 50.0, 1, [], [], [])
            )
        self.assertFalse(ok_grade)
        self.assertEqual(orch_n04.moodle.extract_grade.await_count, 2)
        orch_n04.dashboard.quiz_completed.assert_called_once_with(passed=False)

        # N-05 & N-07: OSQuizSolver stop check cancels wait_if_captcha and _finish_quiz_pages_loop
        m_n05 = MagicMock()
        m_n05.wait_if_captcha = AsyncMock(side_effect=lambda should_stop=None: should_stop())
        qs_n05 = OSQuizSolver(cfg, MagicMock(), m_n05, MagicMock(), MagicMock(), stop_check=lambda: True)
        res_loop, _ = asyncio.run(qs_n05._finish_quiz_pages_loop("1.1", set(), [], True, True, False, ""))
        self.assertFalse(res_loop)

        # N-06: read_and_complete_topic returns marked_done=False when Mark as done wasn't found
        m_n06 = OSMoodleController.__new__(OSMoodleController)
        m_n06.browser = MagicMock()
        m_n06.browser.scroll_to_top = AsyncMock()
        m_n06.browser.capture_and_ocr = AsyncMock(
            return_value=(MagicMock(), (0, 0, 1000, 800), [OcrLine("Important Links", 10, 400, 120, 20)])
        )
        m_n06.content_cleaner = MagicMock()
        m_n06.content_cleaner._clean_text.return_value = "short"
        _, done_flag = asyncio.run(m_n06.read_and_complete_topic("1.1.1", "Intro", 1))
        self.assertFalse(done_flag)

        # N-09: OS _prompt_user_selection filters assessments when include_assessments=False in non-interactive runs
        orch_n04.dashboard.non_interactive = True
        sel_items = [
            {"item_type": "topic", "quiz_number": "1.1.1", "text": "T1"},
            {"item_type": "assessment", "quiz_number": "1.2", "text": "Assess"},
        ]
        chosen_no_assess = orch_n04._prompt_user_selection(1, sel_items, include_assessments=False)
        self.assertEqual([i["item_type"] for i in chosen_no_assess], ["topic"])

    def test_o05_o06_browser_path_search_actionable_error_and_safe_defaults(self):
        from src.utils import Config
        from src_os.os_browser import find_system_browser_exe

        # O-05: shutil.which fallback finds browser on PATH when standard dirs lack it
        with patch("src_os.os_browser.os.path.exists", side_effect=lambda p: str(p) == "/custom/bin/chromium"), \
             patch("src_os.os_browser.shutil.which", side_effect=lambda name: "/custom/bin/chromium" if name == "chromium" else None), \
             patch.dict("os.environ", {"QUIZ_BROWSER_PATH": ""}, clear=False):
            found = find_system_browser_exe(Config())
        self.assertEqual(found, "/custom/bin/chromium")

        # O-05: Missing executable error mentions both config key and env var
        with patch("src_os.os_browser.os.path.exists", return_value=False), \
             patch("src_os.os_browser.shutil.which", return_value=None), \
             patch.dict("os.environ", {"QUIZ_BROWSER_PATH": ""}, clear=False):
            with self.assertRaises(FileNotFoundError) as ctx:
                find_system_browser_exe(Config())
        self.assertIn("browser.executable_path", str(ctx.exception))
        self.assertIn("QUIZ_BROWSER_PATH", str(ctx.exception))

        # O-06 / N-07 / O-08: Default config & OCR worker timeouts match safe baseline (30s / 60s, 10s floor)
        cfg = Config()
        self.assertGreaterEqual(float(cfg.get("os.chrome_window_wait_seconds", 0)), 30.0)
        self.assertGreaterEqual(float(cfg.get("os.ocr_read_timeout_seconds", 0)), 60.0)
        self.assertEqual(WinOcrWorker()._read_timeout, 60.0)
        self.assertEqual(WinOcrWorker(read_timeout=1.0)._read_timeout, 10.0)

        # O-10: Missing credentials.yaml logs actionable warning before returning {}
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch("src_os.os_moodle.PERSISTENT_DIR", Path(tmpdir)), \
             self.assertLogs("quiz_solver", level="WARNING") as cm:
            creds = OSMoodleController._load_credentials()
        self.assertEqual(creds, {})
        self.assertTrue(any("credentials.example.yaml" in line for line in cm.output))


if __name__ == "__main__":
    unittest.main(verbosity=2)
