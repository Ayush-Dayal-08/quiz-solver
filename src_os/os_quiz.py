"""
OS-level MCQ Quiz, Assessment, and Feedback solver.

Reads visible question blocks via Windows OCR, sends clean viewport screenshots
to Gemini Vision (handling both single-choice radio buttons and multi-option
checkboxes), and clicks answers purely with Win32 SendInput mouse events.
"""

import asyncio
from dataclasses import dataclass, field
import logging
import random
import re
from typing import Dict, List, Optional, Set, Tuple
from PIL import Image

from src.memory_manager import MemoryManager
from src.utils import Config, call_with_optional_kwargs
from src_os.gemini_vision import GeminiVisionHelper, parse_vision_answers
from src_os.os_browser import OSBrowserManager
from src_os.os_input import click_at, question_jitter_delay
from src_os.os_moodle import OSMoodleController
from src_os.os_vision import (
    OcrLine,
    filter_lines,
    find_any_text,
    find_blue_button,
    find_text,
    normalize_ocr_qnum,
)

logger = logging.getLogger("quiz_solver")


@dataclass
class VisibleQuestion:
    """Represents a visually detected Moodle question block on screen."""
    q_num: int
    y_top: int
    y_bottom: int
    already_saved: bool
    question_text: str
    option_lines: List[OcrLine]
    widget_points: Dict[int, Tuple[int, int]] = field(default_factory=dict)


def _is_widget_selected(
    image: Image.Image, offset_x: int, offset_y: int, wx: int, wy: int
) -> bool:
    """Detect whether a radio circle or checkbox center is visibly marked/filled."""
    rgb = image.convert("RGB")
    cx, cy = wx - offset_x, wy - offset_y
    if not (0 <= cx < rgb.width and 0 <= cy < rgb.height):
        return False
    px = rgb.load()
    filled = 0
    for y in range(max(0, cy - 4), min(rgb.height, cy + 5)):
        for x in range(max(0, cx - 4), min(rgb.width, cx + 5)):
            r, g, b = px[x, y]
            # Selected Moodle radios have a dark core; checked boxes show blue fill + check
            if max(r, g, b) < 180 or (b - r) > 40:
                filled += 1
    return filled >= 10


def _detect_option_widgets(
    image: Image.Image,
    offset_x: int,
    offset_y: int,
    x_min: int,
    x_max: int,
    y_min: int,
    y_max: int,
) -> List[Tuple[int, int]]:
    """
    Locate vertical centers of Moodle radio/checkbox controls inside the left gutter
    of a question block. Rejects wide horizontal underlines ('___________').
    """
    rgb = image.convert("RGB")
    x_lo = max(0, x_min - offset_x)
    x_hi = min(rgb.width, x_max - offset_x)
    y_lo = max(0, y_min - offset_y)
    y_hi = min(rgb.height, y_max - offset_y)
    if x_hi <= x_lo or y_hi <= y_lo:
        return []

    px = rgb.load()
    strip_h = y_hi - y_lo
    border_threshold = max(35, int(strip_h * 0.65))
    valid_xs = [
        x for x in range(x_lo, x_hi)
        if sum(1 for y in range(y_lo, y_hi) if min(px[x, y]) < 185) < border_threshold
    ]
    if not valid_xs:
        return []

    row_spans: List[Tuple[int, int, int]] = []
    for y in range(y_lo, y_hi):
        dark_xs = [x for x in valid_xs if min(px[x, y]) < 185]
        if len(dark_xs) >= 3:
            # Leftmost compact widget group (separate from nearby 'a.'/'b.' glyphs ~10px right)
            base_x = dark_xs[0]
            comp = [x for x in dark_xs if x - base_x <= 24]
            if len(comp) >= 3:
                row_spans.append((y, comp[0], comp[-1]))

    clusters: List[List[Tuple[int, int, int]]] = []
    for item in row_spans:
        if not clusters or item[0] - clusters[-1][-1][0] > 3:
            clusters.append([item])
        else:
            clusters[-1].append(item)

    widgets: List[Tuple[int, int]] = []
    for cl in clusters:
        y0, y1 = cl[0][0], cl[-1][0]
        h = y1 - y0 + 1
        x0 = min(r[1] for r in cl)
        x1 = max(r[2] for r in cl)
        w = x1 - x0 + 1
        # Radio circles & checkboxes are ~12-24px tall (up to 36px tall / 34px wide when Chrome blue focus ring shows)
        if 11 <= h <= 36 and 8 <= w <= 34:
            cy = offset_y + (y0 + y1) // 2
            cx = offset_x + (x0 + x1) // 2
            if not widgets or (cy - widgets[-1][1]) >= 22:
                widgets.append((cx, cy))
    return widgets


def extract_visible_questions(
    lines: List[OcrLine],
    bbox: Tuple[int, int, int, int],
    image: Optional[Image.Image] = None,
) -> List[VisibleQuestion]:
    """
    Group OCR lines into visible Moodle question blocks (Question 1, Question 2...).
    Combines WinOcr lines with visual radio/checkbox detection so dropped prefixes
    ('a.') or blank underlines ('____') never cause a question to be skipped.
    """
    left, top, right, bottom = bbox
    width = right - left

    # Determine horizontal boundaries excluding Quiz navigation drawer and footer
    quiz_nav = find_text(lines, "Quiz navigation", min_score=82, x_range=(left + int(width * 0.55), right))
    content_right = (quiz_nav.x - 16) if quiz_nav else (right - 25)

    footer = find_any_text(
        lines,
        ["Finish attempt", "Next page", "Previous Activity", "Important Links", "Jump to activity"],
        min_score=78,
        y_range=(top + 180, bottom),
        x_range=(left, content_right),
    )
    content_bottom = (footer[1].y - 12) if footer else (bottom - 20)

    # Find "Question N" headers in left info column (wider 48% guard for 1280-1440px screens)
    q_headers: List[Tuple[int, OcrLine]] = []
    for ln in filter_lines(lines, y_range=(top + 70, content_bottom), x_range=(left, left + int(width * 0.48))):
        m = re.match(r"^[QqOo]uestion\s+([0-9Il|]+)\b", ln.text.strip())
        if m:
            q_num = normalize_ocr_qnum(m.group(1))
            if q_num is not None:
                q_headers.append((q_num, ln))

    q_headers.sort(key=lambda pair: pair[1].cy)
    if not q_headers:
        return []

    questions: List[VisibleQuestion] = []
    for idx, (q_num, hdr) in enumerate(q_headers):
        y_top = hdr.y - 12
        y_bottom = (q_headers[idx + 1][1].y - 12) if idx + 1 < len(q_headers) else content_bottom
        if y_bottom <= y_top + 40:
            continue

        # Left status box ("Not yet answered" vs "Answer saved")
        info_lines = filter_lines(
            lines, y_range=(y_top, y_bottom), x_range=(left, hdr.right + 75)
        )
        info_text = " ".join(l.text.lower() for l in info_lines)
        already_saved = ("answer saved" in info_text) and ("not yet" not in info_text)

        # Main question + option text lines
        main_x_min = hdr.right + 40
        main_lines = filter_lines(
            lines, y_range=(y_top, y_bottom), x_range=(main_x_min, content_right)
        )
        clean_main = [
            l for l in main_lines
            if not any(
                skip in l.text.lower()
                for skip in ("finish attempt", "next page", "previous page", "flag question")
            )
            and not re.fullmatch(r"finis\.{0,3}", l.text.lower().strip())
            and not re.fullmatch(r"[Oo0@©●•]", l.text.strip())
        ]
        clean_main.sort(key=lambda l: l.y)

        widgets: List[Tuple[int, int]] = []
        if image is not None:
            raw_widgets = _detect_option_widgets(
                image,
                left,
                top,
                main_x_min,
                min(content_right, hdr.right + 125),
                y_top + 10,
                y_bottom,
            )
            # Exclude dark glyphs inside non-option text lines (e.g., "If" in "If you buy thin clients,")
            widgets = [
                (wx, wy)
                for (wx, wy) in raw_widgets
                if not any(
                    (ln.x - 4) <= wx <= (ln.right + 4)
                    and abs(ln.cy - wy) <= 10
                    and len(ln.text.strip()) >= 5
                    and not re.match(
                        r"^(?:[^A-Za-z0-9]{1,3}\s+|[Oo0@©●•QQ]\s+)?[a-eA-E][.\)]\s*",
                        ln.text.strip(),
                    )
                    for ln in clean_main
                )
            ]
            # Keep widgets aligned vertically along the dominant radio/checkbox column
            col_x = widgets[0][0] if widgets else 0
            if len(widgets) >= 3:
                col_x = max(
                    widgets,
                    key=lambda cand: sum(1 for ox, _ in widgets if abs(ox - cand[0]) <= 7),
                )[0]
                aligned = [w for w in widgets if abs(w[0] - col_x) <= 7]
                if len(aligned) >= 2:
                    widgets = aligned

        widget_points: Dict[int, Tuple[int, int]] = {}
        if len(widgets) >= 2:
            first_opt_y = widgets[0][1] - 16
            opt_pool = [l for l in clean_main if l.cy >= first_opt_y]
            used_ids: Set[int] = set()
            opt_lines: List[OcrLine] = []
            for w_idx, (wx, wy) in enumerate(widgets):
                matches = [
                    l for l in opt_pool
                    if id(l) not in used_ids and abs(l.cy - wy) <= 16
                ]
                if matches:
                    matches.sort(key=lambda l: abs(l.cy - wy))
                    opt_ln = matches[0]
                    used_ids.add(id(opt_ln))
                else:
                    # Synthetic placeholder when OCR drops the entire line (e.g. short 'a. PVC')
                    letter = chr(ord("a") + w_idx)
                    opt_ln = OcrLine(
                        text=f"{letter}.",
                        x=wx - 8,
                        y=wy - 8,
                        w=36,
                        h=16,
                    )
                opt_lines.append(opt_ln)
                widget_points[id(opt_ln)] = (wx, wy)

            # Retain real OCR option lines even if their focused/styled widget wasn't clustered
            opt_prefix_re = re.compile(
                r"^(?:[^A-Za-z0-9]{1,3}\s+|[Oo0@©●•QQ]\s+)?[a-eA-E][.\)]\s+\S"
            )
            extra_start_y = max(y_top + 25, first_opt_y - 40)
            for ln in clean_main:
                if (
                    id(ln) not in used_ids
                    and ln.cy >= extra_start_y
                    and opt_prefix_re.match(ln.text.strip())
                    and all(abs(ln.cy - ex.cy) > 14 for ex in opt_lines)
                ):
                    used_ids.add(id(ln))
                    opt_lines.append(ln)
                    widget_points[id(ln)] = (col_x or (ln.x - 14), ln.cy)

            opt_lines.sort(key=lambda l: l.cy)
            top_opt_y = min(opt_lines[0].y - 8, first_opt_y)
            stem_lines = [l for l in clean_main if l.cy < top_opt_y and id(l) not in used_ids]
            q_text = " ".join(l.text.strip() for l in stem_lines)
        else:
            if len(clean_main) < 3:
                continue
            q_text, opt_lines = _split_question_and_options(clean_main)

        if len(opt_lines) < 2:
            continue

        questions.append(
            VisibleQuestion(
                q_num=q_num,
                y_top=y_top,
                y_bottom=y_bottom,
                already_saved=already_saved,
                question_text=q_text,
                option_lines=opt_lines,
                widget_points=widget_points,
            )
        )

    return questions


def _split_question_and_options(main_lines: List[OcrLine]) -> Tuple[str, List[OcrLine]]:
    """
    Separate the question prompt lines from option rows below it (OCR-only fallback).
    Supports cases where leading 'a.'/'b.' prefixes were dropped by WinOcr.
    """
    prefixed_idx = None
    for i, ln in enumerate(main_lines):
        if i >= 1 and re.match(r"^(?:[Oo]\s+)?[a-zA-Z][.\)]\s+\S", ln.text.strip()):
            prefixed_idx = i
            break

    if prefixed_idx is not None:
        # Walk backwards over regularly-spaced unprefixed options above prefixed_idx
        start_idx = prefixed_idx
        while start_idx >= 2:
            cur = main_lines[start_idx]
            prev = main_lines[start_idx - 1]
            dy = cur.y - prev.y
            if 22 <= dy <= 48 and (abs(prev.x - cur.x) <= 60):
                start_idx -= 1
            else:
                break
        q_text = " ".join(l.text.strip() for l in main_lines[:start_idx])
        return q_text, main_lines[start_idx:]

    q_x = main_lines[0].x
    split_idx = 1
    for i in range(1, len(main_lines)):
        if main_lines[i].x - q_x >= 25:
            split_idx = i
            break
    q_text = " ".join(l.text.strip() for l in main_lines[:split_idx])
    return q_text, main_lines[split_idx:]


def match_option_in_block(
    block: VisibleQuestion, answer_spec: Dict[str, str]
) -> Optional[OcrLine]:
    """Match a single Gemini answer spec ({letter, text}) inside one question's Y-band."""
    target_text = (answer_spec.get("text") or "").strip()
    target_letter = (answer_spec.get("letter") or "").strip().upper()

    if target_text:
        hit = find_text(block.option_lines, target_text, min_score=72)
        if hit:
            return hit

    # Avoid blind letter fallback when long target_text disagrees with every real OCR option (mismatched tab)
    has_all_real_ocr = all(len(ln.text.strip()) >= 5 for ln in block.option_lines)
    if (
        len(target_text) >= 8
        and has_all_real_ocr
        and find_text(block.option_lines, target_text, min_score=45) is None
    ):
        return None

    if target_letter:
        prefix_re = re.compile(
            rf"^(?:[^A-Za-z0-9]{{1,3}}\s+|[Oo0@©●•QQ]\s+)?{re.escape(target_letter)}[.\)]\s*",
            re.IGNORECASE,
        )
        for ln in block.option_lines:
            if prefix_re.match(ln.text.strip()):
                return ln
        idx = ord(target_letter) - ord("A")
        if 0 <= idx < len(block.option_lines):
            return block.option_lines[idx]

    return None


class OSQuizSolver:
    """Visual OS-level solver for Moodle MCQ quizzes, assessments, and feedback."""

    def __init__(
        self,
        config: Config,
        browser: OSBrowserManager,
        moodle: OSMoodleController,
        gemini: GeminiVisionHelper,
        memory: MemoryManager,
        dashboard=None,
        stop_check=None,
    ):
        self.config = config
        self.browser = browser
        self.moodle = moodle
        self.gemini = gemini
        self.memory = memory
        self.dashboard = dashboard
        self._stop_check = stop_check or (lambda: False)
        self.last_selections: List[dict] = []

    async def scrape_and_query_tab(
        self,
        quiz_num: str,
        allow_cache: bool = True,
        cross_verify: bool = False,
        screenshot_only_prompt_prefix: str = "",
    ) -> dict:
        """Stage 3 helper: capture first screen of current quiz tab and query Gemini without clicking."""
        await self.moodle.wait_if_captcha(should_stop=self._stop_check)
        await self.browser.scroll_to_top()
        await self._close_quiz_drawer_if_overlapping()

        img, bbox, lines = await self.browser.capture_and_ocr(
            label=f"os_quiz_{quiz_num}_p1_s0"
        )
        sig = "|".join(l.text for l in lines[:10])
        blocks = extract_visible_questions(lines, bbox, image=img)
        if not blocks:
            if await self.moodle.is_summary_page():
                await self.moodle.click_return_to_attempt()
            elif find_any_text(
                lines,
                ["Attempt quiz", "Continue your attempt", "Re-attempt", "Finish review"],
                min_score=82,
            ):
                await self.moodle.click_attempt_quiz(wait_for_load=True)
            img, bbox, lines = await self.browser.capture_and_ocr(
                label=f"os_quiz_{quiz_num}_p1_s0"
            )
            sig = "|".join(l.text for l in lines[:10])
            blocks = extract_visible_questions(lines, bbox, image=img)
        pending = [b for b in blocks if not b.already_saved]

        specs_by_q: Dict[int, List[dict]] = {}
        from_cache_qs: Set[int] = set()
        from_fallback_qs: Set[int] = set()
        if pending:
            img_path = self.browser.save_image(img, f"vision_q_{quiz_num}_p1_s0")
            specs_by_q, from_cache_qs, from_fallback_qs = await self._resolve_answers_for_pending(
                pending,
                img_path,
                allow_cache=allow_cache,
                cross_verify=cross_verify,
                prompt_prefix=screenshot_only_prompt_prefix,
            )

        return {
            "pending": pending,
            "specs_by_q": specs_by_q,
            "from_cache_qs": from_cache_qs,
            "from_fallback_qs": from_fallback_qs,
            "at_bottom": self._at_quiz_page_bottom(lines, bbox),
            "sig": sig,
        }

    async def mark_tab_and_finish(
        self,
        quiz_num: str,
        scraped: Optional[dict],
        allow_cache: bool = True,
        cross_verify: bool = False,
        screenshot_only_prompt_prefix: str = "",
    ) -> Tuple[bool, List[str]]:
        """Stage 4 helper: mark Stage 3 Gemini answers, verify SS, finish remaining pages & Finish attempt."""
        self.last_selections = []
        answered_nums: Set[int] = set()
        asked_texts: List[str] = []
        all_ok = True
        need_initial_scan = True
        last_page_sig = ""

        if scraped is not None:
            pending = scraped.get("pending") or []
            if pending:
                solved_here = await self._apply_answers_and_verify(
                    pending,
                    scraped.get("specs_by_q") or {},
                    scraped.get("from_cache_qs") or set(),
                    scraped.get("from_fallback_qs") or set(),
                    allow_cache=allow_cache,
                )
                answered_nums.update(solved_here)
                asked_texts.extend(b.question_text for b in pending if b.question_text)
            if scraped.get("at_bottom"):
                need_initial_scan = False
            else:
                last_page_sig = scraped.get("sig", "")
                await self.browser.scroll_down(notches=5)

        return await self._finish_quiz_pages_loop(
            quiz_num=quiz_num,
            answered_nums=answered_nums,
            asked_texts=asked_texts,
            all_ok=all_ok,
            allow_cache=allow_cache,
            cross_verify=cross_verify,
            prompt_prefix=screenshot_only_prompt_prefix,
            scan_current_page=need_initial_scan,
            initial_sig=last_page_sig,
            start_scroll_step=(1 if scraped is not None and not scraped.get("at_bottom") else 0),
        )

    async def solve_quiz_pages(
        self,
        quiz_num: str,
        allow_cache: bool = True,
        cross_verify: bool = False,
        screenshot_only_prompt_prefix: str = "",
    ) -> Tuple[bool, List[str]]:
        """
        Scroll and solve all pages of a Moodle quiz/assessment using screenshots + Gemini Vision
        + Win32 OS mouse clicks. Handles single-choice and multi-option MCQs.
        """
        self.last_selections = []
        await self.moodle.wait_if_captcha(should_stop=self._stop_check)
        await self.browser.scroll_to_top()
        await self._close_quiz_drawer_if_overlapping()
        return await self._finish_quiz_pages_loop(
            quiz_num=quiz_num,
            answered_nums=set(),
            asked_texts=[],
            all_ok=True,
            allow_cache=allow_cache,
            cross_verify=cross_verify,
            prompt_prefix=screenshot_only_prompt_prefix,
            scan_current_page=True,
            initial_sig="",
            start_scroll_step=0,
        )

    async def _finish_quiz_pages_loop(
        self,
        quiz_num: str,
        answered_nums: Set[int],
        asked_texts: List[str],
        all_ok: bool,
        allow_cache: bool,
        cross_verify: bool,
        prompt_prefix: str,
        scan_current_page: bool = True,
        initial_sig: str = "",
        start_scroll_step: int = 0,
    ) -> Tuple[bool, List[str]]:
        """Shared scroll / Next page / Finish attempt loop for single-tab & multi-tab solvers."""
        page_idx = 1
        first_page_ready = True

        while True:
            if self._stop_check():
                return False, asked_texts
            if not first_page_ready:
                await self.moodle.wait_if_captcha(should_stop=self._stop_check)
                await self.browser.scroll_to_top()
                await self._close_quiz_drawer_if_overlapping()
                scan_current_page = True
                initial_sig = ""
                start_scroll_step = 0
            first_page_ready = False

            if scan_current_page:
                last_page_sig = initial_sig
                for scroll_step in range(start_scroll_step, 12):
                    if self._stop_check():
                        return False, asked_texts
                    img, bbox, lines = await self.browser.capture_and_ocr(
                        label=f"os_quiz_{quiz_num}_p{page_idx}_s{scroll_step}"
                    )
                    sig = "|".join(l.text for l in lines[:10])
                    if sig == last_page_sig and scroll_step > 0:
                        break
                    last_page_sig = sig

                    blocks = extract_visible_questions(lines, bbox, image=img)
                    pending = [
                        b for b in blocks
                        if not b.already_saved and b.q_num not in answered_nums
                    ]

                    if pending:
                        img_path = self.browser.save_image(
                            img, f"vision_q_{quiz_num}_p{page_idx}_s{scroll_step}"
                        )
                        solved_here = await self._solve_visible_batch(
                            pending,
                            img_path,
                            allow_cache=allow_cache,
                            cross_verify=cross_verify,
                            prompt_prefix=prompt_prefix,
                        )
                        answered_nums.update(solved_here)
                        asked_texts.extend(b.question_text for b in pending if b.question_text)

                    if self._at_quiz_page_bottom(lines, bbox):
                        break
                    await self.browser.scroll_down(notches=5)

            if await self._click_next_page():
                page_idx += 1
                await self.browser.wait_for_page_load(min_wait=1.0)
                continue

            if not await self._click_finish_attempt():
                logger.error(f"Could not find 'Finish attempt' on quiz {quiz_num}")
                all_ok = False
            break

        return all_ok, asked_texts

    async def _resolve_answers_for_pending(
        self,
        pending: List[VisibleQuestion],
        img_path: str,
        allow_cache: bool,
        cross_verify: bool,
        prompt_prefix: str,
    ) -> Tuple[Dict[int, List[dict]], Set[int], Set[int]]:
        """Resolve cached and Gemini Vision/OCR answers without performing clicks yet."""
        specs_by_q: Dict[int, List[dict]] = {}
        from_cache_qs: Set[int] = set()
        from_fallback_qs: Set[int] = set()
        to_ask: List[VisibleQuestion] = []

        if allow_cache and not cross_verify:
            if hasattr(self.memory, "answer_cache") and isinstance(self.memory.answer_cache, dict):
                bad_keys = [
                    k for k, v in self.memory.answer_cache.items()
                    if len(((v or {}).get("question") or "").strip()) < 8
                ]
                for bk in bad_keys:
                    del self.memory.answer_cache[bk]
            for b in pending:
                has_valid_stem = len((b.question_text or "").strip()) >= 8
                cached = (
                    call_with_optional_kwargs(
                        self.memory.get_cached_answer,
                        b.question_text,
                        options=b.option_lines,
                    )
                    if has_valid_stem
                    else None
                )
                if cached:
                    specs_by_q[b.q_num] = [{
                        "letter": cached.get("answer_letter", ""),
                        "text": cached.get("answer_text", ""),
                    }]
                    from_cache_qs.add(b.q_num)
                else:
                    to_ask.append(b)
        else:
            to_ask = list(pending)

        if not to_ask:
            return specs_by_q, from_cache_qs, from_fallback_qs

        q_list_str = ", ".join(f"Q{b.q_num}" for b in to_ask)
        prompt = self._build_vision_prompt(q_list_str, prompt_prefix)

        gemini_page = await self.browser.get_gemini_page()
        ai_reply = await self.gemini.ask_with_screenshot(gemini_page, img_path, prompt)
        if ai_reply:
            logger.info(f"Gemini reply ({q_list_str}): {ai_reply.strip()[:220]}")
            if self.dashboard and hasattr(self.dashboard, "set_gemini_reply"):
                self.dashboard.set_gemini_reply(ai_reply)

        if cross_verify and ai_reply:
            ai_reply = await self._cross_verify_vision(
                gemini_page, img_path, q_list_str, ai_reply
            )

        parsed = parse_vision_answers(ai_reply, [b.q_num for b in to_ask])
        missing = [b for b in to_ask if not parsed.get(b.q_num)]
        if missing and not cross_verify:
            miss_str = ", ".join(f"Q{m.q_num}" for m in missing)
            if ai_reply and not GeminiVisionHelper._is_gemini_error_text(ai_reply):
                retry_prompt = (
                    f"You skipped {miss_str}. Look carefully at the attached quiz screenshot and "
                    f"answer {miss_str} ONLY in this exact format (no explanation):\n"
                    + "\n".join(f"Q{m.q_num}: B | exact option text copied from screenshot" for m in missing[:3])
                )
                extra_reply = await self.gemini.ask_with_screenshot(gemini_page, img_path, retry_prompt)
                if extra_reply:
                    logger.info(f"Gemini follow-up ({miss_str}): {extra_reply.strip()[:220]}")
                    parsed.update(parse_vision_answers(extra_reply, [m.q_num for m in missing]))
                    missing = [b for b in to_ask if not parsed.get(b.q_num)]

        if missing and hasattr(self.gemini, "ask_question_with_prompt"):
            text_reply = await self._ask_ocr_text_fallback(gemini_page, missing, prompt_prefix)
            if text_reply:
                parsed.update(parse_vision_answers(text_reply, [m.q_num for m in missing]))

        for b in to_ask:
            specs = parsed.get(b.q_num, [])
            if not specs:
                logger.warning(f"Q{b.q_num}: No answer parsed — leaving unanswered (skipping blind Option A)")
                continue
            specs_by_q[b.q_num] = specs

        return specs_by_q, from_cache_qs, from_fallback_qs

    async def _apply_answers_and_verify(
        self,
        pending: List[VisibleQuestion],
        specs_by_q: Dict[int, List[dict]],
        from_cache_qs: Set[int],
        from_fallback_qs: Set[int],
        allow_cache: bool,
    ) -> Set[int]:
        """Stage 4 core: click resolved options with +40px shift refresh & run post-mark SS verification."""
        solved: Set[int] = set()
        clicked_prior = False
        intended_by_q: Dict[int, List[dict]] = {}

        if self.browser.focus_quiz():
            await asyncio.sleep(0.3)

        for b in pending:
            specs = specs_by_q.get(b.q_num, [])
            if not specs:
                continue
            if clicked_prior:
                b = await self._refresh_question_block(b)

            is_cache = b.q_num in from_cache_qs
            from_fallback = b.q_num in from_fallback_qs
            if self.dashboard:
                self.dashboard.set_question(b.question_text, b.q_num, max(b.q_num, len(pending)))

            clicked_ys: List[int] = []
            for spec in specs:
                opt_line = match_option_in_block(b, spec)
                if not opt_line:
                    continue
                if any(abs(opt_line.cy - prev_y) < 12 for prev_y in clicked_ys):
                    continue
                await question_jitter_delay(2.0, 5.0)
                await self._click_option_line(opt_line, block=b)
                clicked_ys.append(opt_line.cy)

            if clicked_ys:
                clicked_prior = True
                solved.add(b.q_num)
                intended_by_q[b.q_num] = list(specs)
                ans_summary = " || ".join(
                    f"{s.get('letter', '')}: {s.get('text', '')}".strip(": ")
                    for s in specs
                )
                self.last_selections.append({
                    "q_num": b.q_num,
                    "question": b.question_text[:160],
                    "selected": ans_summary,
                })
                if self.dashboard:
                    conf = 1.0 if is_cache else (0.25 if from_fallback else 0.90)
                    label = f"{ans_summary} (cache)" if is_cache else ans_summary
                    self.dashboard.set_answer(label, conf)
                    self.dashboard.question_answered()
                if (
                    allow_cache
                    and not is_cache
                    and not from_fallback
                    and len(specs) == 1
                    and len((b.question_text or "").strip()) >= 8
                ):
                    call_with_optional_kwargs(
                        self.memory.cache_answer,
                        b.question_text,
                        specs[0].get("letter", ""),
                        specs[0].get("text", ""),
                        0.90,
                        options=b.option_lines,
                    )
            else:
                logger.warning(f"Q{b.q_num}: Could not match option on screen")

        if intended_by_q:
            await self._verify_and_repair_marked_answers(
                intended_by_q, list(intended_by_q.keys())
            )

        return solved

    async def _solve_visible_batch(
        self,
        pending: List[VisibleQuestion],
        img_path: str,
        allow_cache: bool,
        cross_verify: bool,
        prompt_prefix: str,
    ) -> Set[int]:
        """Solve visible unanswered questions using cache + Gemini Vision + post-mark verification."""
        specs_by_q, from_cache_qs, from_fallback_qs = await self._resolve_answers_for_pending(
            pending,
            img_path,
            allow_cache=allow_cache,
            cross_verify=cross_verify,
            prompt_prefix=prompt_prefix,
        )
        return await self._apply_answers_and_verify(
            pending,
            specs_by_q,
            from_cache_qs,
            from_fallback_qs,
            allow_cache=allow_cache,
        )

    async def _ask_ocr_text_fallback(
        self, gemini_page, questions: List[VisibleQuestion], prompt_prefix: str = ""
    ) -> str:
        """Query Gemini using crisp extracted OCR stems & options when screenshot vision fails."""
        try:
            if hasattr(self.gemini, "start_new_chat") and not getattr(self.gemini, "_context_uploaded", False):
                await self.gemini.start_new_chat(gemini_page)
            parts = []
            if prompt_prefix and "Use the reference study file" not in prompt_prefix:
                parts.append(prompt_prefix.strip())
            parts.append("Answer EVERY multiple-choice question below accurately:")
            for q in questions:
                opts_txt = "\n".join(
                    f"  {chr(ord('a') + i)}. {ol.text.strip()}"
                    for i, ol in enumerate(q.option_lines)
                )
                parts.append(f"Q{q.q_num}: {q.question_text}\n{opts_txt}")
            parts.append(
                "Reply ONLY in this exact format (no explanation):\n"
                + "\n".join(f"Q{q.q_num}: B | exact option text" for q in questions[:4])
            )
            reply = await self.gemini.ask_question_with_prompt(gemini_page, "\n\n".join(parts))
            if reply and not GeminiVisionHelper._is_gemini_error_text(reply):
                logger.info(f"✓ OCR-text fallback reply: {reply.strip()[:220]}")
                return reply
        except Exception as e:
            logger.debug(f"OCR text fallback failed: {e}")
        return ""

    async def _verify_and_repair_marked_answers(
        self,
        intended_specs: Dict[int, List[dict]],
        expected_qnums: List[int],
        max_verify_passes: int = 2,
    ) -> Set[int]:
        """
        Take a post-mark screenshot and visually check radio/checkbox inner dots against
        Gemini's parsed option(s); re-click any unmarked or slipped option immediately.
        """
        verified: Set[int] = set()
        if not intended_specs:
            return verified

        for _ in range(max_verify_passes):
            await asyncio.sleep(0.3)
            vimg, vbbox, vlines = await self.browser.capture_and_ocr(label="os_verify_marks")
            vblocks = extract_visible_questions(vlines, vbbox, image=vimg)
            by_q = {vb.q_num: vb for vb in vblocks}

            repaired_any = False
            for q_num in expected_qnums:
                if repaired_any:
                    # Re-capture after prior repair click because "Clear my choice" shifts lower blocks +40px
                    await asyncio.sleep(0.2)
                    vimg, vbbox, vlines = await self.browser.capture_and_ocr()
                    vblocks = extract_visible_questions(vlines, vbbox, image=vimg)
                    by_q = {vb.q_num: vb for vb in vblocks}

                specs = intended_specs.get(q_num, [])
                vb = by_q.get(q_num)
                if not vb or not vb.widget_points or not specs:
                    verified.add(q_num)
                    continue

                expected_lines: List[OcrLine] = []
                for sp in specs:
                    hit = match_option_in_block(vb, sp)
                    if hit and all(id(hit) != id(prev) for prev in expected_lines):
                        expected_lines.append(hit)
                if not expected_lines:
                    verified.add(q_num)
                    continue

                expected_ids = {id(ln) for ln in expected_lines}
                selected_ids = {
                    id(ln)
                    for ln in vb.option_lines
                    if id(ln) in vb.widget_points
                    and _is_widget_selected(vimg, vbbox[0], vbbox[1], *vb.widget_points[id(ln)])
                }
                if selected_ids == expected_ids:
                    verified.add(q_num)
                    logger.info(f"✓ Post-mark SS verified Q{q_num}")
                    continue

                logger.warning(
                    f"⚠ Post-mark SS mismatch Q{q_num} (expected={len(expected_ids)}, actual={len(selected_ids)}) — re-marking"
                )
                if self.browser.focus_quiz():
                    await asyncio.sleep(0.2)

                to_toggle: List[OcrLine] = []
                if len(expected_ids) == 1:
                    to_toggle = [ln for ln in expected_lines if id(ln) not in selected_ids]
                else:
                    # Multi-select checkboxes: click missing targets and uncheck wrong boxes
                    for ln in vb.option_lines:
                        lid = id(ln)
                        if (lid in expected_ids and lid not in selected_ids) or (
                            lid in selected_ids and lid not in expected_ids
                        ):
                            to_toggle.append(ln)

                for t_ln in to_toggle:
                    await self._click_option_line(t_ln, block=vb)
                    repaired_any = True

            if not repaired_any:
                break

        return verified

    async def _refresh_question_block(self, block: VisibleQuestion) -> VisibleQuestion:
        """Re-capture viewport OCR to pick up dynamic layout shifts (e.g. 'Clear my choice')."""
        try:
            await asyncio.sleep(0.25)
            fimg, fbbox, flines = await self.browser.capture_and_ocr()
            for fb in extract_visible_questions(flines, fbbox, image=fimg):
                if fb.q_num == block.q_num:
                    return fb
        except Exception as e:
            logger.debug(f"Could not refresh Q{block.q_num} coordinates: {e}")
        return block

    @staticmethod
    def _build_vision_prompt(q_list_str: str, prefix: str = "") -> str:
        header = f"{prefix.strip()}\n\n" if prefix else ""
        q_tokens = [tok.strip() for tok in q_list_str.split(",") if tok.strip()]
        fmt_lines = []
        for idx, tok in enumerate(q_tokens[:4]):
            if idx == 0:
                fmt_lines.append(f"{tok}: B | exact option text copied from screenshot")
            else:
                fmt_lines.append(
                    f"{tok}: A, C | first exact option text || second exact option text"
                )
        if not fmt_lines:
            fmt_lines.append("Q1: B | exact option text copied from screenshot")
        examples = "\n".join(fmt_lines)
        return (
            f"{header}"
            f"Look carefully at the attached quiz screenshot and answer EVERY question listed here: {q_list_str}.\n"
            "Instructions:\n"
            "1. Read each listed question completely (including fill-in-the-blank underscores '____') and all its choices (a, b, c, d).\n"
            "2. Check the uploaded reference study material first; if the question is not explicitly stated there, answer accurately from subject knowledge.\n"
            "3. Inspect the option icons: circular radio buttons require 1 choice; square checkboxes may require MORE than 1 correct choice.\n"
            f"4. Write ONE line for EACH question in {q_list_str}, copying the option letter(s) and exact option text verbatim from the image.\n"
            "Reply ONLY with the formatted answer lines (no explanation, no markdown bullets):\n"
            f"{examples}"
        )

    async def _cross_verify_vision(
        self, gemini_page, img_path: str, q_list_str: str, initial_reply: str
    ) -> str:
        """Open a fresh Gemini chat to double-check assessment answers."""
        try:
            await self.gemini.start_new_chat(gemini_page)
            verify_prompt = (
                f"Double-check these assessment question(s) ({q_list_str}) carefully from the screenshot.\n"
                "Reply ONLY in this exact format, one line per question:\n"
                "Q1: B | exact option text\n"
                "Q2: A, C | first option text || second option text"
            )
            second_reply = await self.gemini.ask_with_screenshot(
                gemini_page, img_path, verify_prompt
            )
            if second_reply:
                return second_reply
        except Exception as e:
            logger.debug(f"Vision cross-verification failed: {e}")
        return initial_reply

    async def _click_option_line(self, opt_line: OcrLine, block: Optional[VisibleQuestion] = None):
        """Click the exact radio/checkbox pixel center when available, else label text center."""
        if block and id(opt_line) in block.widget_points:
            cx, cy = block.widget_points[id(opt_line)]
            await asyncio.to_thread(click_at, cx, cy)
        elif re.match(r"^[Oo]\s+[a-zA-Z][.\)]", opt_line.text.strip()):
            await asyncio.to_thread(click_at, opt_line.x + 12, opt_line.cy)
        else:
            await asyncio.to_thread(click_at, opt_line.cx, opt_line.cy)
        await asyncio.sleep(0.25)

    async def _close_quiz_drawer_if_overlapping(self):
        """Close the right-side 'Quiz navigation' drawer if an OCR close icon is present."""
        _, bbox, lines = await self.browser.capture_and_ocr()
        nav = find_text(lines, "Quiz navigation", min_score=84, x_range=(bbox[0] + 600, bbox[2]))
        if not nav:
            return
        for ln in filter_lines(lines, y_range=(bbox[1] + 55, nav.y), x_range=(bbox[2] - 90, bbox[2])):
            if ln.text.strip() in {"×", "✕", "X", "x"}:
                await asyncio.to_thread(click_at, ln.cx, ln.cy)
                await asyncio.sleep(0.4)
                return

    @staticmethod
    def _at_quiz_page_bottom(lines: List[OcrLine], bbox: Tuple[int, int, int, int]) -> bool:
        return bool(
            find_any_text(
                lines,
                ["Next page", "Finish attempt", "Previous Activity", "Important Links"],
                min_score=78,
                y_range=(bbox[1] + 180, bbox[3]),
            )
        )

    async def _click_next_page(self) -> bool:
        img, bbox, lines = await self.browser.capture_and_ocr()
        hit = find_text(lines, "Next page", min_score=82, y_range=(bbox[1] + 150, bbox[3]))
        if hit:
            await asyncio.to_thread(click_at, hit.cx, hit.cy)
            return True
        return False

    async def _click_finish_attempt(self) -> bool:
        for _ in range(6):
            img, bbox, lines = await self.browser.capture_and_ocr()
            hit = find_text(lines, "Finish attempt", min_score=76, prefer_last=True)
            if hit:
                await asyncio.to_thread(click_at, hit.cx, hit.cy)
                await self.browser.wait_for_page_load(min_wait=1.0)
                return True
            btn_xy = find_blue_button(
                img, bbox[0], bbox[1], lines, ["Finish attempt", "Finis"], y_range=(bbox[1] + 200, bbox[3])
            )
            if btn_xy:
                await asyncio.to_thread(click_at, btn_xy[0], btn_xy[1])
                await self.browser.wait_for_page_load(min_wait=1.0)
                return True
            await self.browser.scroll_down(notches=5)
        return False

    # ─── Feedback Form (OS-Level) ───────────────────────────

    async def complete_feedback_form(self) -> bool:
        """Complete an ungraded Moodle feedback form visually using OS clicks."""
        _, bbox, lines = await self.browser.capture_and_ocr()
        if find_text(lines, "Done: Submit feedback", min_score=84):
            return True

        ans_btn = find_any_text(lines, ["Answer the questions", "Answer questions"], min_score=80)
        if not ans_btn:
            return False

        await asyncio.to_thread(click_at, ans_btn[1].cx, ans_btn[1].cy)
        await self.browser.wait_for_page_load(min_wait=1.0)

        await self.browser.scroll_to_top()
        for _ in range(6):
            img, bbox, lines = await self.browser.capture_and_ocr()
            # Click one radio option near upper/positive end per visible question row
            for ln in filter_lines(lines, y_range=(bbox[1] + 120, bbox[3] - 60)):
                if re.match(r"^[O0]\s*\b", ln.text.strip()) or re.search(
                    r"\b(agree|good|excellent|strongly|yes)\b", ln.text.lower()
                ):
                    if random.random() < 0.7:
                        await asyncio.to_thread(click_at, ln.x + 12, ln.cy)
                        await asyncio.sleep(0.2)

            sub = find_any_text(lines, ["Submit your answers", "Submit"], min_score=82)
            if sub:
                await asyncio.to_thread(click_at, sub[1].cx, sub[1].cy)
                await self.browser.wait_for_page_load(min_wait=1.0)
                _, _, c_lines = await self.browser.capture_and_ocr()
                cont = find_text(c_lines, "Continue", min_score=84)
                if cont:
                    await asyncio.to_thread(click_at, cont.cx, cont.cy)
                    await self.browser.wait_for_page_load(min_wait=0.8)
                return True

            await self.browser.scroll_down(notches=5)

        return False
