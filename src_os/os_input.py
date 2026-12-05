"""
OS-level Windows input, DPI awareness, display keep-awake, and window control.

Uses Python stdlib ctypes + Win32 SendInput so clicks, scrolling, and typing
look like real hardware events (isTrusted === true) with zero browser hooks.
"""

import asyncio
import ctypes
from ctypes import wintypes
import logging
import random
import time
from typing import Optional, Tuple

logger = logging.getLogger("quiz_solver")

# Win32 constants
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

SW_MAXIMIZE = 3
SW_RESTORE = 9

VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_ESCAPE = 0x1B
VK_HOME = 0x24
VK_LEFT = 0x25
VK_DOWN = 0x28

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


def enable_dpi_awareness():
    """Match Win32 coordinates 1:1 with ImageGrab physical screen pixels."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def keep_screen_awake(enable: bool = True):
    """Prevent Windows display sleep/lock while running unattended on desktop."""
    flags = ES_CONTINUOUS | (ES_DISPLAY_REQUIRED | ES_SYSTEM_REQUIRED if enable else 0)
    try:
        kernel32.SetThreadExecutionState(flags)
    except Exception as e:
        logger.debug(f"SetThreadExecutionState failed: {e}")


def _to_virtual_abs(x: int, y: int) -> Tuple[int, int]:
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = max(1, user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = max(1, user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    nx = int(((x - vx) * 65535) / max(1, vw - 1))
    ny = int(((y - vy) * 65535) / max(1, vh - 1))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def _send_mouse(flags: int, dx: int = 0, dy: int = 0, mouse_data: int = 0):
    inp = INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(
            mi=MOUSEINPUT(
                dx=dx,
                dy=dy,
                mouseData=wintypes.DWORD(mouse_data & 0xFFFFFFFF),
                dwFlags=flags,
                time=0,
                dwExtraInfo=0,
            )
        ),
    )
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _send_key_vk(vk: int, up: bool = False):
    flags = KEYEVENTF_KEYUP if up else 0
    inp = INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(
            ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
        ),
    )
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _send_unicode_char(ch: str):
    code = ord(ch)
    for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
        inp = INPUT(
            type=INPUT_KEYBOARD,
            union=_INPUT_UNION(
                ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=flags, time=0, dwExtraInfo=0)
            ),
        )
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def get_cursor_pos() -> Tuple[int, int]:
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def move_mouse_human(target_x: int, target_y: int, duration: Optional[float] = None):
    """Move mouse along a smooth cubic Bezier curve with micro-jitter."""
    enable_dpi_awareness()
    sx, sy = get_cursor_pos()
    dist = ((target_x - sx) ** 2 + (target_y - sy) ** 2) ** 0.5
    if dist < 2:
        ax, ay = _to_virtual_abs(target_x, target_y)
        _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay)
        return

    if duration is None:
        duration = min(0.55, max(0.14, dist / random.uniform(1400, 2200)))

    steps = max(10, int(duration * 60))
    spread = min(120, max(15, dist * 0.22))
    c1x = sx + (target_x - sx) * random.uniform(0.2, 0.4) + random.uniform(-spread, spread)
    c1y = sy + (target_y - sy) * random.uniform(0.2, 0.4) + random.uniform(-spread, spread)
    c2x = sx + (target_x - sx) * random.uniform(0.6, 0.8) + random.uniform(-spread, spread)
    c2y = sy + (target_y - sy) * random.uniform(0.6, 0.8) + random.uniform(-spread, spread)

    for i in range(1, steps + 1):
        t = i / steps
        # Ease-in-out progress
        u = t * t * (3 - 2 * t)
        inv = 1 - u
        px = (inv**3) * sx + 3 * (inv**2) * u * c1x + 3 * inv * (u**2) * c2x + (u**3) * target_x
        py = (inv**3) * sy + 3 * (inv**2) * u * c1y + 3 * inv * (u**2) * c2y + (u**3) * target_y
        if i < steps:
            px += random.uniform(-1.0, 1.0)
            py += random.uniform(-1.0, 1.0)
        ax, ay = _to_virtual_abs(int(round(px)), int(round(py)))
        _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay)
        time.sleep(duration / steps)


def click_at(x: int, y: int, jitter_px: int = 2):
    """Move cursor smoothly to (x, y) and click via SendInput."""
    tx = x + random.randint(-jitter_px, jitter_px)
    ty = y + random.randint(-jitter_px, jitter_px)
    move_mouse_human(tx, ty)
    time.sleep(random.uniform(0.05, 0.14))
    _send_mouse(MOUSEEVENTF_LEFTDOWN)
    time.sleep(random.uniform(0.04, 0.09))
    _send_mouse(MOUSEEVENTF_LEFTUP)


def ctrl_click_at(x: int, y: int, jitter_px: int = 2):
    """Hold Ctrl and click (x, y) via SendInput to open link in a new Chrome tab."""
    _send_key_vk(VK_CONTROL, up=False)
    time.sleep(0.05)
    try:
        click_at(x, y, jitter_px=jitter_px)
        time.sleep(0.05)
    finally:
        _send_key_vk(VK_CONTROL, up=True)


def drag_human(x1: int, y1: int, x2: int, y2: int):
    """Drag cleanly from (x1, y1) to (x2, y2)."""
    move_mouse_human(x1, y1)
    time.sleep(random.uniform(0.08, 0.15))
    _send_mouse(MOUSEEVENTF_LEFTDOWN)
    time.sleep(random.uniform(0.08, 0.14))
    move_mouse_human(x2, y2, duration=random.uniform(0.35, 0.6))
    time.sleep(random.uniform(0.06, 0.12))
    _send_mouse(MOUSEEVENTF_LEFTUP)


def scroll_human(notches: int, x: Optional[int] = None, y: Optional[int] = None):
    """Scroll mouse wheel smoothly (negative = down, positive = up)."""
    if x is not None and y is not None:
        move_mouse_human(x, y)
        time.sleep(0.05)

    direction = 1 if notches > 0 else -1
    for _ in range(abs(notches)):
        delta = direction * random.randint(105, 130)
        _send_mouse(MOUSEEVENTF_WHEEL, mouse_data=delta)
        time.sleep(random.uniform(0.04, 0.09))


def press_key(vk: int):
    """Press and release a single virtual key."""
    _send_key_vk(vk, up=False)
    time.sleep(random.uniform(0.03, 0.07))
    _send_key_vk(vk, up=True)


def hotkey(*vks: int):
    """Press key chord (e.g. hotkey(VK_CONTROL, ord('L')))."""
    for vk in vks:
        _send_key_vk(vk, up=False)
        time.sleep(0.025)
    for vk in reversed(vks):
        _send_key_vk(vk, up=True)
        time.sleep(0.025)


def type_human(text: str):
    """Type Unicode text via SendInput with realistic keystroke jitter."""
    for ch in text:
        if ch == "\n":
            press_key(VK_RETURN)
        else:
            _send_unicode_char(ch)
        time.sleep(random.uniform(0.028, 0.085))


async def question_jitter_delay(min_s: float = 2.0, max_s: float = 5.0):
    """Pause 2-5s between question interactions to avoid instant bot timings."""
    await asyncio.sleep(random.uniform(min_s, max_s))


# ─── Window Helpers ─────────────────────────────────────────

def find_windows_by_pid_set(pids: set) -> list:
    """Return list of visible top-level HWNDs owned by any PID in pids."""
    hwnds = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids:
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                hwnds.append(hwnd)
        return True

    user32.EnumWindows(EnumWindowsProc(callback), 0)
    return hwnds


def get_window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def get_client_screen_rect(hwnd: int) -> Tuple[int, int, int, int]:
    """Return (left, top, right, bottom) of window's client area in screen pixels."""
    enable_dpi_awareness()
    rect = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    tl = wintypes.POINT(rect.left, rect.top)
    br = wintypes.POINT(rect.right, rect.bottom)
    user32.ClientToScreen(hwnd, ctypes.byref(tl))
    user32.ClientToScreen(hwnd, ctypes.byref(br))
    return tl.x, tl.y, br.x, br.y


def focus_and_maximize(hwnd: int):
    """Bring Chrome window to foreground and maximize it cleanly."""
    try:
        if user32.IsIconic(hwnd):
            if hasattr(user32, "ShowWindowAsync"):
                user32.ShowWindowAsync(hwnd, SW_RESTORE)
            else:
                user32.ShowWindow(hwnd, SW_RESTORE)
            for _ in range(10):
                if not user32.IsIconic(hwnd):
                    break
                time.sleep(0.05)
        if not (hasattr(user32, "IsZoomed") and user32.IsZoomed(hwnd)):
            user32.ShowWindow(hwnd, SW_MAXIMIZE)
        # Attach foreground & target threads + TOPMOST toggle so Windows raises HWND above cmd/Terminal
        fg = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        target_tid = user32.GetWindowThreadProcessId(hwnd, None)
        cur_tid = kernel32.GetCurrentThreadId()
        attached_fg = bool(fg_tid and fg_tid != cur_tid and user32.AttachThreadInput(cur_tid, fg_tid, True))
        attached_target = bool(
            target_tid and target_tid != cur_tid and target_tid != fg_tid
            and user32.AttachThreadInput(cur_tid, target_tid, True)
        )
        try:
            swp_flags = 0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
            user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, swp_flags)
            user32.SetWindowPos(hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, swp_flags)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            if user32.GetForegroundWindow() != hwnd and hasattr(user32, "SwitchToThisWindow"):
                user32.SwitchToThisWindow(hwnd, True)
        finally:
            if attached_target:
                user32.AttachThreadInput(cur_tid, target_tid, False)
            if attached_fg:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
    except Exception as e:
        logger.debug(f"focus_and_maximize error: {e}")


def close_window(hwnd: int):
    """Send WM_CLOSE cleanly to a browser window."""
    try:
        user32.PostMessageW(hwnd, 0x0010, 0, 0)
    except Exception:
        pass
