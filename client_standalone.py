"""
═══════════════════════════════════════════════════════════════
  Quiz Solver — Standalone Client (.exe)
  
  Compiled with Nuitka for code protection.
  Connects to the official server, authenticates, and runs tasks.
  
  Usage:
    quiz-solver.exe --key qsk_abc123...
═══════════════════════════════════════════════════════════════
"""

import os
import sys
import json
import hmac
import hashlib
import asyncio
import zipfile
import logging
import argparse
import platform
import subprocess
import shutil
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin

# ─── Configuration ──────────────────────────────────────────
# Server URL — change this before building .exe
# When you get a domain, update this and rebuild
SERVER_URL = "http://152.67.160.207:8000"
SERVER_ID = "quiz-solver-official-v1"  # Must match server
CLIENT_VERSION = "1.0.0"  # Bump this on each new .exe release

# Add project root to path
PROJECT_ROOT = Path(__file__).parent.resolve()
if getattr(sys, 'frozen', False):
    # Running as compiled .exe (Nuitka)
    PROJECT_ROOT = Path(sys.argv[0]).parent.resolve()
sys.path.insert(0, str(PROJECT_ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("client")


def parse_args():
    parser = argparse.ArgumentParser(description="Quiz Solver")
    parser.add_argument("--key", type=str, required=True,
                        help="Your API key")
    parser.add_argument("--headless", action="store_true",
                        help="Run browsers in headless mode")
    return parser.parse_args()


# ─── Playwright Browser Setup ──────────────────────────────

async def ensure_browser_installed():
    """
    Check if Playwright Chromium is installed.
    If not, download it with a professional progress display.
    """
    # Check if chromium is already available
    try:
        from playwright._impl._driver import compute_driver_executable
        driver = compute_driver_executable()
        result = subprocess.run(
            [str(driver), "install", "--dry-run", "chromium"],
            capture_output=True, text=True, timeout=10
        )
        # If dry-run shows nothing to install, we're good
        if result.returncode == 0 and "chromium" not in result.stdout.lower():
            return True
    except Exception:
        pass
    
    # Check common Playwright browser paths
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    ms_pw_path = Path(local_app_data) / "ms-playwright" if local_app_data else None
    
    if ms_pw_path and ms_pw_path.exists():
        chromium_dirs = list(ms_pw_path.glob("chromium-*"))
        if chromium_dirs:
            logger.info("✓ Browser already installed")
            return True
    
    # Need to install
    print()
    print("═" * 60)
    print("  First-Time Setup — Installing Browser")
    print("═" * 60)
    print()
    print("  Downloading Chromium browser (~150 MB)...")
    print("  This only happens once on first run.")
    print()
    
    try:
        # Run playwright install chromium
        process = subprocess.Popen(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        
        for line in process.stdout:
            line = line.strip()
            if line:
                # Show download progress
                if "%" in line or "downloading" in line.lower() or "MiB" in line:
                    print(f"  {line}")
                elif "installing" in line.lower() or "extracting" in line.lower():
                    print(f"  {line}")
        
        process.wait()
        
        if process.returncode == 0:
            print()
            print("  ✓ Browser installed successfully!")
            print()
            return True
        else:
            print()
            print("  ✗ Browser installation failed!")
            print("  Please run: python -m playwright install chromium")
            print()
            return False
            
    except Exception as e:
        logger.error(f"Browser installation failed: {e}")
        print()
        print("  ✗ Could not install browser automatically.")
        print("  Please run: python -m playwright install chromium")
        print()
        return False


# ─── Credentials ───────────────────────────────────────────

async def ensure_credentials_configured():
    """
    Check if credentials.yaml has actual credentials filled in.
    If empty/template, prompt the user to enter them.
    Credentials are saved LOCALLY only — never sent to server.
    """
    import yaml

    cred_path = PROJECT_ROOT / "config" / "credentials.yaml"
    cred_path.parent.mkdir(parents=True, exist_ok=True)

    creds = {}
    if cred_path.exists():
        try:
            with open(cred_path, "r", encoding="utf-8") as f:
                creds = yaml.safe_load(f) or {}
        except Exception:
            creds = {}

    quiz_creds = creds.get("quiz", {})
    has_quiz = bool(quiz_creds.get("username") and quiz_creds.get("password"))

    if has_quiz:
        logger.info("✓ Credentials found (local)")
        return

    logger.info("")
    logger.info("=" * 50)
    logger.info("  First-time setup — Enter your credentials")
    logger.info("  (stored LOCALLY only, never sent to server)")
    logger.info("=" * 50)
    logger.info("")

    quiz_user = input("  Moodle/AMIGO username: ").strip()
    quiz_pass = input("  Moodle/AMIGO password: ").strip()
    gemini_email = input("  Gemini email (or press Enter to skip): ").strip()
    gemini_pass = ""
    if gemini_email:
        gemini_pass = input("  Gemini password: ").strip()

    login_url = quiz_creds.get("login_url", "https://amigo.amityonline.com/my/")

    creds = {
        "quiz": {
            "username": quiz_user,
            "password": quiz_pass,
            "login_url": login_url,
        },
        "gemini": {
            "email": gemini_email,
            "password": gemini_pass,
        },
    }

    with open(cred_path, "w", encoding="utf-8") as f:
        f.write("# Credentials — YOUR account (stays on YOUR PC only)\n")
        f.write("# This file is NEVER sent to the server!\n\n")
        yaml.dump(creds, f, default_flow_style=False)

    logger.info("")
    logger.info("✓ Credentials saved to config/credentials.yaml")
    logger.info("  (You can edit this file later to change them)")
    logger.info("")


# ─── Security ──────────────────────────────────────────────

def compute_challenge_response(challenge: str, session_secret: str) -> str:
    """Compute HMAC response to server's challenge."""
    return hmac.new(
        session_secret.encode(),
        challenge.encode(),
        hashlib.sha256
    ).hexdigest()


# ─── Main ──────────────────────────────────────────────────

async def main():
    args = parse_args()
    server_url = SERVER_URL
    api_key = args.key

    print()
    print("═" * 60)
    print(f"  Quiz Solver  v{CLIENT_VERSION}")
    print(f"  Server: {server_url}")
    print("═" * 60)
    print()

    # ── Step 0a: Version check ────────────────────────────
    try:
        import urllib.request
        req = urllib.request.Request(
            f"{server_url}/api/version?client_version={CLIENT_VERSION}",
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            ver_info = json.loads(resp.read())
            status = ver_info.get("status", "")

            if status == "update_required":
                print()
                print("!" * 60)
                print("  ⚠ UPDATE REQUIRED")
                print(f"  {ver_info.get('message', '')}")
                if ver_info.get("download_url"):
                    print(f"  Download: {ver_info['download_url']}")
                print("!" * 60)
                print()
                logger.error("Your version is too old. Please update.")
                input("Press Enter to exit...")
                return

            elif status == "update_available":
                print(f"  ℹ {ver_info.get('message', 'Update available')}")
                print()
    except Exception:
        pass  # Version check is optional — don't block on failure

    # ── Step 0b: Ensure browser is installed ──────────────
    browser_ok = await ensure_browser_installed()
    if not browser_ok:
        logger.error("Cannot proceed without a browser. Exiting.")
        return

    # ── Step 1: Authenticate ─────────────────────────────
    logger.info("Authenticating with server...")
    
    session_token = None
    session_secret = None

    try:
        import httpx
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(f"{server_url}/api/auth", json={
                "api_key": api_key,
                "hostname": platform.node(),
            })
            if resp.status_code == 403:
                logger.error(f"✗ {resp.json()['detail']}")
                return
            resp.raise_for_status()
            result = resp.json()
            logger.info(f"✓ {result['message']}")
            session_token = result.get("session_token")
    except Exception as e:
        logger.error(f"✗ Cannot reach server: {e}")
        return

    # Derive session secret (same as server does)
    # We don't transmit this — both sides derive it independently
    # NOTE: This uses a simplified derivation for the standalone client
    
    # ── Step 2: Check credentials ────────────────────────
    await ensure_credentials_configured()

    # ── Step 3: Connect WebSocket ────────────────────────
    ws_url = server_url.replace("http://", "ws://").replace("https://", "wss://")
    ws_params = f"api_key={api_key}"
    if session_token:
        ws_params += f"&session_token={session_token}"
    ws_url = f"{ws_url}/ws?{ws_params}"

    logger.info("Connecting WebSocket...")

    try:
        import websockets
    except ImportError:
        logger.error("✗ 'websockets' package not installed")
        return

    try:
        async with websockets.connect(ws_url) as ws:
            logger.info("✓ Connected — waiting for tasks...")

            from src.ws_reporter import WSReporter

            # Track challenge for heartbeat
            pending_challenge = None

            # Start heartbeat
            heartbeat_task = asyncio.create_task(
                heartbeat_loop(ws, lambda: pending_challenge, session_secret or "")
            )

            try:
                while True:
                    raw = await ws.recv()
                    msg = json.loads(raw)
                    msg_type = msg.get("type", "")
                    msg_data = msg.get("data", {})

                    if msg_type == "heartbeat_ack":
                        # Server may include a challenge
                        challenge = msg_data.get("challenge") if isinstance(msg_data, dict) else None
                        if challenge:
                            pending_challenge = challenge
                        continue

                    elif msg_type == "command":
                        action = msg_data.get("action", "")

                        if action == "new_task":
                            task = msg_data.get("task", {})
                            logger.info(f"Received task: {task.get('course_code')} modules={task.get('modules')}")
                            reporter = WSReporter(ws, task["id"])
                            await run_task(task, reporter, args.headless)

                        elif action == "no_task":
                            pass

                        elif action == "cancel":
                            logger.info("Task cancelled by server")

                        elif action == "disconnect":
                            logger.warning("Server requested disconnect")
                            break

                    elif msg_type == "assessment_response":
                        pass

            except websockets.ConnectionClosed:
                logger.warning("Server connection closed")
            finally:
                heartbeat_task.cancel()

    except Exception as e:
        logger.error(f"✗ Connection failed: {e}")

    # ── Cleanup ──────────────────────────────────────────
    logger.info("Disconnecting from server...")
    try:
        import urllib.request
        req = urllib.request.Request(
            f"{server_url}/api/disconnect",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=5)
    except Exception:
        pass

    logger.info("Client stopped.")


async def heartbeat_loop(ws, get_challenge, session_secret: str):
    """Send heartbeat every 30 seconds with challenge-response."""
    try:
        while True:
            heartbeat_msg = {"type": "heartbeat"}
            
            # Include challenge response if we have a pending challenge
            challenge = get_challenge()
            if challenge and session_secret:
                response = compute_challenge_response(challenge, session_secret)
                heartbeat_msg["challenge_response"] = response
            
            await ws.send(json.dumps(heartbeat_msg))
            await asyncio.sleep(30)
    except asyncio.CancelledError:
        pass
    except Exception:
        pass


async def run_task(task: dict, reporter, headless: bool = False):
    """Execute a task locally."""
    from src.utils import Config
    from src.browser_manager import BrowserManager
    from src.memory_manager import MemoryManager
    from src.orchestrator import Orchestrator

    course_code = task["course_code"]
    modules = task["modules"]
    mode = task.get("mode", 1)
    include_assessment = task.get("include_assessment", False)

    await reporter.send_log(f"Starting task: {course_code} modules={modules} mode={mode}")
    await reporter.send_status(status="running", progress_text="Initializing...")

    try:
        config = Config()
        browser = BrowserManager(config)
        memory = MemoryManager()

        orchestrator = Orchestrator(config, browser, memory, reporter)
        orchestrator._ws_reporter = reporter
        orchestrator._include_assessment = include_assessment

        if mode == 1:
            await reporter.send_log("Running in Sequential mode")
            await orchestrator.run_sequential(course_code, modules)
        else:
            await reporter.send_log("Running in Selective mode")
            await orchestrator.run_selective(course_code, modules)

        await reporter.task_complete("completed")
        await reporter.send_log("Task completed successfully")

    except Exception as e:
        logger.error(f"Task failed: {e}")
        await reporter.send_log(f"Task FAILED: {str(e)}")
        await reporter.task_complete("failed")


if __name__ == "__main__":
    asyncio.run(main())
