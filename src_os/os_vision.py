"""
OS-level screen capture, persistent Windows built-in OCR (Windows.Media.Ocr),
and visual/pixel helpers for locating text, primary buttons, and completion badges.
"""

import asyncio
import base64
from collections import deque
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import queue
import re
import subprocess
import tempfile
import threading
import time
from typing import List, Optional, Sequence, Tuple

from PIL import Image, ImageChops, ImageGrab
from rapidfuzz import fuzz

from src.utils import SCREENSHOTS_DIR
from src_os.os_input import enable_dpi_awareness

logger = logging.getLogger("quiz_solver")

_PS_OCR_SCRIPT = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime] | Out-Null

$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Wait-WinRt($task, $type) {
    $netTask = $asTask.MakeGenericMethod($type).Invoke($null, @($task))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('en-US'))
}
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::Out.WriteLine("READY")
[Console]::Out.Flush()

while ($true) {
    $path = [Console]::In.ReadLine()
    if ($null -eq $path -or $path -eq "__EXIT__") { break }
    $path = $path.Trim()
    if (-not $path) { continue }
    try {
        $file = Wait-WinRt ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
        $stream = Wait-WinRt ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Wait-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Wait-WinRt ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Wait-WinRt ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $lines = @()
        foreach ($line in $res.Lines) {
            $minX = 999999; $minY = 999999; $maxX = 0; $maxY = 0
            $words = @()
            foreach ($w in $line.Words) {
                $r = $w.BoundingRect
                if ($r.X -lt $minX) { $minX = $r.X }
                if ($r.Y -lt $minY) { $minY = $r.Y }
                if (($r.X + $r.Width) -gt $maxX) { $maxX = $r.X + $r.Width }
                if (($r.Y + $r.Height) -gt $maxY) { $maxY = $r.Y + $r.Height }
                $words += @{ t = $w.Text; x = [int]$r.X; y = [int]$r.Y; w = [int]$r.Width; h = [int]$r.Height }
            }
            $lines += @{ text = $line.Text; x = [int]$minX; y = [int]$minY; w = [int]($maxX - $minX); h = [int]($maxY - $minY); words = $words }
        }
        $json = @{ ok = $true; lines = $lines } | ConvertTo-Json -Depth 4 -Compress
        [Console]::Out.WriteLine($json)
    } catch {
        $err = @{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
        [Console]::Out.WriteLine($err)
    } finally {
        if ($bitmap) { $bitmap.Dispose(); $bitmap = $null }
        if ($stream) { $stream.Dispose(); $stream = $null }
    }
    [Console]::Out.Flush()
}
"""


@dataclass
class OcrLine:
    """Single OCR line with screen-space bounding box and optional word boxes."""
    text: str
    x: int
    y: int
    w: int
    h: int
    words: Optional[List[dict]] = None

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    def word_center(self, needle: str) -> Tuple[int, int]:
        """Return center (x, y) of matching word inside line, or line center."""
        low = needle.lower()
        for w in self.words or ():
            if low in w["t"].lower():
                return w["x"] + w["w"] // 2, w["y"] + w["h"] // 2
        return self.cx, self.cy


class WinOcrWorker:
    """Persistent PowerShell WinRT OCR worker for low-latency screen text coordinates."""

    def __init__(self, read_timeout: float = 60.0):
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._tmp_img = SCREENSHOTS_DIR / "_os_ocr_tmp.png"
        self._read_timeout = max(10.0, float(read_timeout or 60.0))

    def _ensure_started(self):
        if self._proc is not None and self._proc.poll() is None:
            return
        encoded = base64.b64encode(_PS_OCR_SCRIPT.encode("utf-16-le")).decode("ascii")
        self._proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        ready = self._read_line_with_timeout(timeout=self._read_timeout).strip()
        if ready != "READY":
            self.close()
            raise RuntimeError(f"WinRT OCR worker failed to start: {ready}")

    def _read_line_with_timeout(self, timeout: Optional[float] = None) -> str:
        """Read one stdout line from persistent PowerShell OCR worker with hang watchdog."""
        if self._proc is None or self._proc.stdout is None:
            raise RuntimeError("WinRT OCR worker is not running")
        wait_sec = self._read_timeout if timeout is None else float(timeout)
        out_q: queue.Queue = queue.Queue(maxsize=1)
        proc = self._proc

        def _reader():
            try:
                out_q.put(proc.stdout.readline())
            except Exception as exc:
                out_q.put(exc)

        threading.Thread(target=_reader, daemon=True).start()
        try:
            item = out_q.get(timeout=max(0.05, wait_sec))
        except queue.Empty:
            try:
                proc.kill()
            except Exception:
                pass
            if self._proc is proc:
                self._proc = None
            raise TimeoutError(f"Windows OCR worker did not respond within {wait_sec:.0f}s")
        if isinstance(item, BaseException):
            raise item
        return item

    def recognize_path_sync(
        self, image_path: Path, offset_x: int = 0, offset_y: int = 0
    ) -> List[OcrLine]:
        """Run OCR synchronously on an image file and offset coords to screen space."""
        resolved = str(Path(image_path).resolve())
        with self._lock:
            last_err: Optional[Exception] = None
            raw = ""
            for attempt in range(2):
                try:
                    self._ensure_started()
                    self._proc.stdin.write(resolved + "\n")
                    self._proc.stdin.flush()
                    raw = self._read_line_with_timeout(timeout=self._read_timeout).strip()
                    if raw:
                        last_err = None
                        break
                except (TimeoutError, OSError, BrokenPipeError) as exc:
                    last_err = exc
                self.close()
                self._proc = None
            if last_err is not None:
                raise last_err
            if not raw:
                raise RuntimeError("WinRT OCR worker returned empty response")

        data = json.loads(raw)
        if not data.get("ok"):
            raise RuntimeError(f"WinRT OCR error: {data.get('error')}")

        return [
            OcrLine(
                text=item["text"],
                x=int(item["x"]) + offset_x,
                y=int(item["y"]) + offset_y,
                w=int(item["w"]),
                h=int(item["h"]),
                words=[
                    {
                        "t": w["t"],
                        "x": int(w["x"]) + offset_x,
                        "y": int(w["y"]) + offset_y,
                        "w": int(w["w"]),
                        "h": int(w["h"]),
                    }
                    for w in item.get("words", [])
                ],
            )
            for item in data.get("lines", [])
        ]

    def recognize_image_sync(
        self, image: Image.Image, offset_x: int = 0, offset_y: int = 0
    ) -> List[OcrLine]:
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix="_os_ocr_", suffix=".png", dir=SCREENSHOTS_DIR)
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            image.save(tmp_path, format="PNG")
            return self.recognize_path_sync(tmp_path, offset_x=offset_x, offset_y=offset_y)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    async def recognize_image(
        self, image: Image.Image, offset_x: int = 0, offset_y: int = 0
    ) -> List[OcrLine]:
        return await asyncio.to_thread(
            self.recognize_image_sync, image, offset_x, offset_y
        )

    async def recognize_path(
        self, image_path: Path, offset_x: int = 0, offset_y: int = 0
    ) -> List[OcrLine]:
        return await asyncio.to_thread(
            self.recognize_path_sync, image_path, offset_x, offset_y
        )

    def close(self):
        if self._proc:
            if self._proc.poll() is None:
                try:
                    self._proc.stdin.write("__EXIT__\n")
                    self._proc.stdin.flush()
                    self._proc.wait(timeout=2)
                except Exception:
                    self._proc.kill()
            for stream in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
                if stream:
                    try:
                        stream.close()
                    except Exception:
                        pass
            self._proc = None


def capture_region(bbox: Optional[Tuple[int, int, int, int]] = None) -> Image.Image:
    """Capture full screen or (left, top, right, bottom) bounding box safely."""
    enable_dpi_awareness()
    if bbox is not None:
        l, t, r, b = bbox
        # Windows uses (-32000, -32000) for minimized/iconic windows; fall back to full screen instead of crashing.
        if l < -10000 or t < -10000:
            bbox = None
        elif r <= l or b <= t:
            bbox = (l, t, max(l + 1, r), max(t + 1, b))

    last_err: Optional[Exception] = None
    for attempt in range(4):
        try:
            return ImageGrab.grab(bbox=bbox)
        except OSError as err:
            last_err = err
            if bbox is not None:
                try:
                    full = ImageGrab.grab(bbox=None)
                    l, t, r, b = bbox
                    cl = max(0, min(full.width - 1, int(l)))
                    ct = max(0, min(full.height - 1, int(t)))
                    cr = max(cl + 1, min(full.width, int(r)))
                    cb = max(ct + 1, min(full.height, int(b)))
                    return full.crop((cl, ct, cr, cb))
                except OSError as full_err:
                    last_err = full_err
            if attempt < 3:
                time.sleep(0.15 * (attempt + 1))
    raise last_err if last_err is not None else OSError("screen grab failed")


def filter_lines(
    lines: Sequence[OcrLine],
    y_range: Optional[Tuple[int, int]] = None,
    x_range: Optional[Tuple[int, int]] = None,
) -> List[OcrLine]:
    """Filter OCR lines whose centers lie within optional coordinate bounds."""
    out = []
    for ln in lines:
        if y_range and not (y_range[0] <= ln.cy <= y_range[1]):
            continue
        if x_range and not (x_range[0] <= ln.cx <= x_range[1]):
            continue
        out.append(ln)
    return out


def find_text(
    lines: Sequence[OcrLine],
    query: str,
    min_score: int = 80,
    y_range: Optional[Tuple[int, int]] = None,
    x_range: Optional[Tuple[int, int]] = None,
    prefer_last: bool = False,
) -> Optional[OcrLine]:
    """Find best matching OCR line for query inside optional screen bounds."""
    q_norm = " ".join(query.lower().split())
    if not q_norm:
        return None

    # Require exact match for any explicit numbers in query so "Module 2" never matches "Module 1"
    required_nums = re.findall(r"\d+(?:\.\d+)*", q_norm)

    candidates = filter_lines(lines, y_range=y_range, x_range=x_range)
    if prefer_last:
        candidates = list(reversed(candidates))

    best_line = None
    best_score = -1.0

    for ln in candidates:
        t_raw = ln.text.strip()
        t_norm = " ".join(normalize_ocr_dotted_numbers(t_raw).lower().split())
        if not t_norm:
            continue
        if required_nums:
            if not all(re.search(rf"(?<!\d){re.escape(num)}(?!\d)", t_norm) for num in required_nums):
                continue
        if q_norm == t_norm:
            return ln
        if q_norm in t_norm:
            score = 98.0 - min(8.0, abs(len(t_norm) - len(q_norm)) * 0.15)
        elif len(t_norm) >= max(4, int(len(q_norm) * 0.65)) and t_norm in q_norm:
            score = 92.0 * (len(t_norm) / len(q_norm))
        elif len(t_norm) >= max(3, int(len(q_norm) * 0.7)):
            score = max(
                fuzz.ratio(q_norm, t_norm),
                fuzz.partial_ratio(q_norm, t_norm) * 0.92,
            )
        else:
            score = fuzz.ratio(q_norm, t_norm)

        if score >= min_score and score > best_score:
            best_score = score
            best_line = ln

    return best_line


def find_any_text(
    lines: Sequence[OcrLine],
    queries: Sequence[str],
    min_score: int = 80,
    y_range: Optional[Tuple[int, int]] = None,
    x_range: Optional[Tuple[int, int]] = None,
    prefer_last: bool = False,
) -> Optional[Tuple[str, OcrLine]]:
    """Return (matched_query, OcrLine) for first prioritized query match."""
    for q in queries:
        hit = find_text(
            lines, q, min_score=min_score, y_range=y_range, x_range=x_range, prefer_last=prefer_last
        )
        if hit:
            return q, hit
    return None


def find_blue_button(
    image: Image.Image,
    offset_x: int,
    offset_y: int,
    lines: Sequence[OcrLine],
    label_hints: Sequence[str],
    y_range: Optional[Tuple[int, int]] = None,
    x_range: Optional[Tuple[int, int]] = None,
) -> Optional[Tuple[int, int]]:
    """
    Locate a Moodle primary blue button center (x, y) in screen coordinates.
    Combines OCR hint matching with blue-button pixel check so partially occluded
    labels (like 'Finis.' on 'Finish attempt ...') still click cleanly.
    """
    hit = find_any_text(lines, label_hints, min_score=74, y_range=y_range, x_range=x_range)
    if hit:
        _, ln = hit
        return ln.cx, ln.cy

    # Fallback: scan image rows on a coarse grid for blue CTA buttons near hint words
    rgb = image.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    y_lo = max(0, (y_range[0] - offset_y) if y_range else 0)
    y_hi = min(h, (y_range[1] - offset_y) if y_range else h)
    x_lo = max(0, (x_range[0] - offset_x) if x_range else 0)
    x_hi = min(w, (x_range[1] - offset_x) if x_range else w)

    best_cluster = None
    for y in range(y_lo, y_hi, 8):
        run_start = None
        for x in range(x_lo, x_hi, 6):
            r, g, b = px[x, y]
            is_blue = b > 170 and r < 70 and g < 145 and (b - r) > 100
            if is_blue and run_start is None:
                run_start = x
            elif not is_blue and run_start is not None:
                run_w = x - run_start
                if run_w >= 65:
                    cx = offset_x + run_start + run_w // 2
                    cy = offset_y + y
                    # Check if any hint prefix overlaps near this blue bar
                    near_lines = filter_lines(
                        lines,
                        y_range=(cy - 28, cy + 28),
                        x_range=(offset_x + run_start - 30, offset_x + x + 30),
                    )
                    joined = " ".join(l.text.lower() for l in near_lines)
                    if any(hint.lower()[:4] in joined for hint in label_hints):
                        return cx, cy
                    if x_range is not None and best_cluster is None:
                        best_cluster = (cx, cy)
                run_start = None
        if run_start is not None:
            run_w = x_hi - run_start
            if run_w >= 65 and x_range is not None and best_cluster is None:
                best_cluster = (offset_x + run_start + run_w // 2, offset_y + y)
    return best_cluster


def has_green_done_badge(
    image: Image.Image,
    offset_x: int,
    offset_y: int,
    region_screen_bbox: Tuple[int, int, int, int],
    lines: Sequence[OcrLine],
) -> bool:
    """Detect a green Done/Completed badge inside a screen bounding box."""
    x1, y1, x2, y2 = region_screen_bbox
    if find_any_text(lines, ["To do", "Todo"], min_score=85, y_range=(y1, y2), x_range=(x1, x2)):
        return False
    if find_any_text(lines, ["Done", "Completed"], min_score=85, y_range=(y1, y2), x_range=(x1, x2)):
        return True

    rgb = image.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    ix1 = max(0, x1 - offset_x)
    iy1 = max(0, y1 - offset_y)
    ix2 = min(w, x2 - offset_x)
    iy2 = min(h, y2 - offset_y)
    green_hits = 0
    for y in range(iy1, iy2, 4):
        for x in range(ix1, ix2, 4):
            r, g, b = px[x, y]
            if g > 125 and (g - r) > 28 and (g - b) > 22:
                green_hits += 1
                if green_hits >= 8:
                    return True
    return False


def normalize_ocr_qnum(token: str) -> Optional[int]:
    """Normalize common OCR digit confusions like 'Question I' -> 1."""
    cleaned = token.strip().replace("I", "1").replace("l", "1").replace("|", "1").replace("O", "0")
    m = re.search(r"\d+", cleaned)
    return int(m.group(0)) if m else None


def normalize_ocr_dotted_numbers(text: str) -> str:
    """Normalize OCR dotted numbers like 'I.I.I Introduction' -> '1.1.1 Introduction'."""
    def _repl(match: re.Match) -> str:
        return match.group(0).replace("I", "1").replace("l", "1").replace("|", "1")

    return re.sub(r"\b[0-9Il|]+(?:\.[0-9Il|]+){1,2}\b", _repl, text)


def changed_pixel_count(
    img_a: Image.Image,
    img_b: Image.Image,
    pixel_threshold: int = 18,
) -> int:
    """Count pixels differing above threshold between two equally sized images."""
    if img_a.size != img_b.size:
        return img_a.width * img_a.height
    diff = ImageChops.difference(img_a.convert("RGB"), img_b.convert("RGB")).convert("L")
    mask = diff.point(lambda p: 255 if p > pixel_threshold else 0)
    return mask.histogram()[255]


def images_differ(
    img_a: Image.Image,
    img_b: Image.Image,
    pixel_threshold: int = 18,
    min_changed_pixels: int = 8,
) -> bool:
    """
    Compare two small screenshots (e.g. Chrome tab spinner + Stop/Reload icon)
    to detect animation between frames.
    """
    return changed_pixel_count(img_a, img_b, pixel_threshold=pixel_threshold) >= min_changed_pixels


def inspect_viewport_activity(
    img_a: Image.Image,
    img_b: Image.Image,
    pixel_threshold: int = 18,
) -> Tuple[str, Optional[Tuple[int, int, int, int]], int]:
    """
    Classify change between two viewport screenshots and return
    (activity_kind, bbox_in_image_or_None, changed_pixel_count).
      - 'spinner'    : compact rotating loading circle (excludes blinking 2px text carets)
      - 'transition' : larger layout/card render update (>120px)
      - 'idle'       : no meaningful animation
    """
    if img_a.size != img_b.size:
        return "transition", None, img_a.width * img_a.height

    w, h = img_a.size
    if w > 300 and h > 220:
        ox, oy = 20, 55
        crop_box = (ox, oy, w - 70, h - 55)
        ca = img_a.crop(crop_box).convert("RGB")
        cb = img_b.crop(crop_box).convert("RGB")
    else:
        ox, oy = 0, 0
        ca = img_a.convert("RGB")
        cb = img_b.convert("RGB")

    cw, ch = ca.size
    mask = (
        ImageChops.difference(ca, cb)
        .convert("L")
        .point(lambda p: 255 if p > pixel_threshold else 0)
    )
    if mask.getbbox() is None:
        return "idle", None, 0

    tile = 16
    gw = max(1, (cw + tile - 1) // tile)
    gh = max(1, (ch + tile - 1) // tile)
    grid_img = mask.resize((gw, gh), Image.Resampling.BOX)
    gpx = grid_img.load()

    visited = set()
    transition_info: Optional[Tuple[Tuple[int, int, int, int], int]] = None

    for gy in range(gh):
        for gx in range(gw):
            if gpx[gx, gy] == 0 or (gx, gy) in visited:
                continue
            q = deque([(gx, gy)])
            visited.add((gx, gy))
            min_gx = max_gx = gx
            min_gy = max_gy = gy
            while q:
                cx, cy = q.popleft()
                min_gx = min(min_gx, cx)
                max_gx = max(max_gx, cx)
                min_gy = min(min_gy, cy)
                max_gy = max(max_gy, cy)
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        nx, ny = cx + dx, cy + dy
                        if 0 <= nx < gw and 0 <= ny < gh and (nx, ny) not in visited and gpx[nx, ny] > 0:
                            visited.add((nx, ny))
                            q.append((nx, ny))

            px1 = max(0, min_gx * tile - 2)
            py1 = max(0, min_gy * tile - 2)
            px2 = min(cw, (max_gx + 1) * tile + 2)
            py2 = min(ch, (max_gy + 1) * tile + 2)
            submask = mask.crop((px1, py1, px2, py2))
            sb = submask.getbbox()
            if not sb:
                continue
            bw = sb[2] - sb[0]
            bh = sb[3] - sb[1]
            changed = submask.histogram()[255]

            # Ignore blinking 1-5px text carets
            if bw <= 5 or changed < 20:
                continue
            abs_box = (ox + px1 + sb[0], oy + py1 + sb[1], bw, bh)
            ratio = bw / max(1, bh)
            if 8 <= bw <= 120 and 8 <= bh <= 120 and 0.45 <= ratio <= 2.2:
                return "spinner", abs_box, changed
            if changed >= 150 and transition_info is None:
                transition_info = (abs_box, changed)

    if transition_info is not None:
        return "transition", transition_info[0], transition_info[1]
    return "idle", None, 0


def classify_viewport_activity(
    img_a: Image.Image,
    img_b: Image.Image,
    pixel_threshold: int = 18,
) -> str:
    """Classify change between two viewport screenshots ('spinner', 'transition', or 'idle')."""
    kind, _, _ = inspect_viewport_activity(img_a, img_b, pixel_threshold=pixel_threshold)
    return kind


def detect_captcha_lines(lines: Sequence[OcrLine]) -> Optional[str]:
    """Return matched CAPTCHA/bot-check indicator string if present on screen."""
    indicators = [
        "verify you are human",
        "checking your browser",
        "i'm not a robot",
        "i am not a robot",
        "recaptcha",
        "hcaptcha",
        "cloudflare",
        "security check",
    ]
    joined = " ".join(ln.text.lower() for ln in lines)
    for ind in indicators:
        if ind in joined:
            return ind
    return None


def detect_session_lock_error(lines: Sequence[OcrLine]) -> bool:
    """Detect Moodle PHP session lock error screen requiring browser session reset."""
    joined = " ".join(ln.text.lower() for ln in lines)
    return (
        "unable to obtain lock for session" in joined
        or ("session_ug" in joined and "within 2 mins" in joined)
        or ("restart your browser session" in joined and "lock" in joined)
    )


def detect_page_load_error(
    lines: Sequence[OcrLine],
    image: Optional[Image.Image] = None,
    allow_blank: bool = False,
) -> Optional[str]:
    """
    Detect Chrome network failures, HTTP 5xx/404 gateway errors, Moodle PHP errors,
    or completely blank/unrendered viewports. When allow_blank=True, blank screens
    return None so callers can keep waiting for slow content instead of closing early.
    """
    joined = " ".join(ln.text.lower() for ln in lines)
    error_cues = [
        "this site can't be reached",
        "site can't be reached",
        "can't reach this page",
        "this page isn't working",
        "took too long to respond",
        "err_timed_out",
        "err_connection",
        "err_name_not_resolved",
        "err_internet_disconnected",
        "no internet",
        "aw, snap",
        "http error",
        "502 bad gateway",
        "503 service",
        "504 gateway",
        "404 not found",
        "coding error detected",
        "error reading from database",
        "invalid course module id",
        "service unavailable",
    ]
    for cue in error_cues:
        if cue in joined:
            return cue

    if allow_blank:
        return None

    non_empty = [ln for ln in lines if len(ln.text.strip()) >= 3]
    if len(non_empty) <= 2 and image is not None:
        rgb = image.convert("RGB")
        extrema = rgb.getextrema()
        max_span = max(hi - lo for lo, hi in extrema) if extrema else 0
        # Nearly uniform blank/white/gray viewport with <= 2 tiny strings
        if len(non_empty) == 0 or max_span < 120:
            return "blank page"
    return None
