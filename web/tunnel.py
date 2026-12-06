"""Cloudflare Quick Tunnel and Telegram startup notification helpers."""

import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Dict, Optional, Tuple
import urllib.request
import yaml

from src.utils import MEMORY_DIR, PERSISTENT_DIR, harden_secret_file

logger = logging.getLogger("quiz_solver")

CLOUDFLARE_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.I)
NAMED_TUNNEL_READY_RE = re.compile(r"(registered tunnel connection|connection registered)", re.I)


def _find_cloudflared_exe() -> Optional[str]:
    """Locate cloudflared executable on PATH or standard Windows install paths."""
    hit = shutil.which("cloudflared")
    if hit:
        return hit
    candidates = [
        r"C:\Program Files (x86)\cloudflared\cloudflared.exe",
        r"C:\Program Files\cloudflared\cloudflared.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links\cloudflared.exe"),
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return path
    return None


def _telegram_chat_cache_path() -> Path:
    return MEMORY_DIR / "telegram_chat_id.txt"


def _load_telegram_config() -> Tuple[str, Optional[str]]:
    """Read Telegram bot token and optional chat_id from env or config/credentials.yaml."""
    token = os.environ.get("QUIZ_TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("QUIZ_TELEGRAM_CHAT_ID", "").strip() or None
    cred_path = PERSISTENT_DIR / "config" / "credentials.yaml"
    if cred_path.is_file():
        try:
            harden_secret_file(cred_path)
            with open(cred_path, "r", encoding="utf-8") as f:
                tg = (yaml.safe_load(f) or {}).get("telegram") or {}
            token = token or str(tg.get("bot_token") or "").strip()
            chat_id = chat_id or (str(tg.get("chat_id")).strip() if tg.get("chat_id") is not None else None)
        except Exception as e:
            logger.debug(f"Could not read telegram credentials: {e}")
    return token, chat_id


def _load_tunnel_config() -> Tuple[str, str, str, int]:
    """Read permanent Cloudflare tunnel settings from env or config/credentials.yaml."""
    cf_token = os.environ.get("QUIZ_CLOUDFLARE_TUNNEL_TOKEN", "").strip()
    public_url = os.environ.get("QUIZ_CLOUDFLARE_PUBLIC_URL", "").strip()
    access_token = os.environ.get("QUIZ_DASHBOARD_TOKEN", "").strip()
    target_port = 8765
    cred_path = PERSISTENT_DIR / "config" / "credentials.yaml"
    if cred_path.is_file():
        try:
            harden_secret_file(cred_path)
            with open(cred_path, "r", encoding="utf-8") as f:
                tun = (yaml.safe_load(f) or {}).get("tunnel") or {}
            cf_token = cf_token or str(tun.get("cloudflare_token") or "").strip()
            public_url = public_url or str(tun.get("public_url") or "").strip()
            access_token = access_token or str(tun.get("access_token") or tun.get("token") or "").strip()
            if tun.get("target_port") is not None:
                target_port = int(tun.get("target_port"))
        except Exception as e:
            logger.debug(f"Could not read tunnel config: {e}")
    if public_url and not public_url.startswith(("http://", "https://")):
        public_url = f"https://{public_url}"
    return cf_token, public_url.rstrip("/"), access_token, target_port


def get_configured_access_token() -> Optional[str]:
    """Return a persistent configured dashboard access token when set."""
    _, _, access_token, _ = _load_tunnel_config()
    return access_token or None


def _discover_telegram_chat_id(bot_token: str) -> Optional[str]:
    """Return cached Telegram chat_id or resolve the latest chat_id from getUpdates."""
    cache_path = _telegram_chat_cache_path()
    try:
        if cache_path.is_file():
            cached = cache_path.read_text(encoding="utf-8").strip()
            if cached:
                return cached
    except Exception:
        pass

    url = f"https://api.telegram.org/bot{bot_token}/getUpdates?timeout=1"
    try:
        with urllib.request.urlopen(url, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if not data.get("ok"):
            return None
        fallback_id: Optional[str] = None
        for upd in reversed(data.get("result") or []):
            msg = (
                upd.get("message")
                or upd.get("edited_message")
                or upd.get("my_chat_member")
                or (upd.get("callback_query") or {}).get("message")
                or {}
            )
            chat = msg.get("chat") or {}
            cid = chat.get("id")
            if cid is None:
                continue
            if chat.get("type") == "private":
                fallback_id = str(cid)
                break
            if fallback_id is None:
                fallback_id = str(cid)
        if fallback_id:
            try:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(fallback_id, encoding="utf-8")
            except Exception:
                pass
        return fallback_id
    except Exception as e:
        logger.debug(f"Telegram getUpdates failed: {e}")
        return None


def _send_telegram_message(bot_token: str, chat_id: str, text: str) -> bool:
    """Send a Telegram text message via Bot API using stdlib urllib."""
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": str(chat_id),
            "text": text,
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return bool(body.get("ok"))
    except Exception as e:
        logger.debug(f"Telegram sendMessage failed: {e}")
        return False


def _start_cloudflared_and_wait(
    cmd: list,
    ready_re: re.Pattern,
    timeout: float,
    env: Optional[dict] = None,
) -> Tuple[Optional[subprocess.Popen], Optional[threading.Thread], Optional[str]]:
    """Launch cloudflared and wait until stdout matches ready_re."""
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as e:
        logger.warning(f"Could not launch cloudflared tunnel: {e}")
        return None, None, None

    matched_url: Dict[str, Optional[str]] = {"hit": None}
    found_ev = threading.Event()

    def _drain_reader():
        stream = proc.stdout
        if stream is None:
            found_ev.set()
            return
        try:
            for raw_line in iter(stream.readline, ""):
                if not matched_url["hit"]:
                    m = ready_re.search(raw_line)
                    if m:
                        matched_url["hit"] = m.group(0).rstrip("/")
                        found_ev.set()
        except Exception:
            pass
        finally:
            found_ev.set()

    reader_thread = threading.Thread(target=_drain_reader, daemon=True)
    reader_thread.start()
    found_ev.wait(timeout=timeout)
    return proc, reader_thread, matched_url["hit"]


def launch_quick_tunnel(
    web_port: int, access_token: str, timeout: float = 20.0
) -> Tuple[Optional[subprocess.Popen], Optional[threading.Thread], Optional[str]]:
    """Launch configured permanent Cloudflare Named Tunnel (matching port) or temporary Quick Tunnel."""
    exe = _find_cloudflared_exe()
    if not exe:
        logger.warning("cloudflared.exe not found — skipping Cloudflare remote link")
        return None, None, None

    cf_token, public_url, _, target_port = _load_tunnel_config()
    if cf_token and public_url:
        if int(web_port) == int(target_port):
            env = os.environ.copy()
            env["TUNNEL_TOKEN"] = cf_token
            proc, reader_thread, hit = _start_cloudflared_and_wait(
                [exe, "tunnel", "--no-autoupdate", "run"],
                NAMED_TUNNEL_READY_RE,
                timeout=timeout,
                env=env,
            )
            if proc is not None and hit:
                return proc, reader_thread, f"{public_url}/?token={access_token}"
            logger.warning("Permanent Cloudflare tunnel did not register in time — falling back to Quick Tunnel")
            terminate_tunnel(proc)
        else:
            logger.info(
                f"Permanent Cloudflare tunnel targets port {target_port} while dashboard bound port {web_port} — using temporary Quick Tunnel"
            )

    proc, reader_thread, base = _start_cloudflared_and_wait(
        [exe, "tunnel", "--url", f"http://127.0.0.1:{web_port}", "--no-autoupdate"],
        CLOUDFLARE_URL_RE,
        timeout=timeout,
    )
    if not base:
        logger.warning("Cloudflare quick tunnel did not emit URL before timeout")
        terminate_tunnel(proc)
        return None, None, None

    return proc, reader_thread, f"{base}/?token={access_token}"


def terminate_tunnel(proc: Optional[subprocess.Popen]) -> None:
    """Terminate a running cloudflared subprocess safely."""
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.5)
            except Exception:
                proc.kill()
    except Exception:
        pass


def send_telegram_start_alert(
    text: str,
    stop_event: threading.Event,
    on_success=None,
    on_missing_chat=None,
) -> Tuple[bool, Optional[threading.Thread]]:
    """Send Telegram start notification or spawn a background watcher until /start arrives."""
    bot_token, cfg_chat_id = _load_telegram_config()
    if not bot_token:
        return False, None

    chat_id = cfg_chat_id or _discover_telegram_chat_id(bot_token)
    if chat_id:
        ok = _send_telegram_message(bot_token, chat_id, text)
        if ok and on_success:
            on_success("📱 Telegram notification sent with remote dashboard link")
        elif not ok:
            logger.warning("Telegram sendMessage failed — check bot/network connection")
        return ok, None

    if on_missing_chat:
        on_missing_chat(
            "Telegram chat_id not found yet — send /start to your Telegram bot to receive the link automatically"
        )

    watcher_stop = threading.Event()
    if stop_event is not None and stop_event.is_set():
        return False, None

    def _watch_for_start():
        deadline = time.monotonic() + 900.0
        wait_ev = stop_event if stop_event is not None else watcher_stop
        while not watcher_stop.is_set() and not wait_ev.is_set() and time.monotonic() < deadline:
            if wait_ev.wait(5.0) or watcher_stop.is_set():
                return
            cid = _discover_telegram_chat_id(bot_token)
            if cid:
                if _send_telegram_message(bot_token, cid, text) and on_success:
                    on_success("📱 Telegram linked & remote dashboard link sent!")
                return

    watch_thread = threading.Thread(target=_watch_for_start, daemon=True)
    watch_thread.start()
    return False, watch_thread
