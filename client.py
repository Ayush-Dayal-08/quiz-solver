"""
═══════════════════════════════════════════════════════════════
  client.py — Client Worker
  
  Runs on the user's PC. Connects to the server, downloads code,
  and executes all browser automation locally.
  
  Usage:
    python client.py --server http://localhost:8000 --key qsk_abc123...
  
  The server is just a code vault + command relay.
  ALL heavy work (browser, Gemini, scraping) happens HERE.
═══════════════════════════════════════════════════════════════
"""

import os
import sys

# Force UTF-8 for console output to avoid cp1252 crashes on Windows
if sys.stdout.encoding != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except AttributeError:
        pass

import json
import asyncio
import zipfile
import logging
import argparse
import platform
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin

# Add project root to path
PROJECT_ROOT = Path(__file__).parent.resolve()
if getattr(sys, 'frozen', False):
    PERSISTENT_DIR = Path(sys.executable).parent.resolve()
else:
    PERSISTENT_DIR = PROJECT_ROOT
sys.path.insert(0, str(PROJECT_ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("client")


def parse_args():
    parser = argparse.ArgumentParser(description="Quiz Solver — Client Worker")
    parser.add_argument("--server", type=str, default="http://152.67.160.207:8000",
                        help="Server URL (default: http://152.67.160.207:8000)")
    parser.add_argument("--key", type=str, required=False, default=None,
                        help="API key for authentication")
    parser.add_argument("--no-update", action="store_true",
                        help="Skip downloading code from server (use local files)")
    parser.add_argument("--headless", action="store_true",
                        help="Run browsers in headless mode")
    args = parser.parse_args()

    # If no key provided (user double-clicked .exe), prompt interactively
    if not args.key:
        print()
        print("=" * 55)
        print("  ⚡ Quiz Solver — Client Worker")
        print("=" * 55)
        print()
        print("  Paste your API key below.")
        print("  (Copy it from your Dashboard → My Active Keys)")
        print()
        try:
            args.key = input("  API Key: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n  Cancelled.")
            input("\n  Press Enter to exit...")
            sys.exit(0)

        if not args.key:
            print("\n  ❌ No key entered.")
            input("\n  Press Enter to exit...")
            sys.exit(1)

        print()

    return args


async def ensure_credentials_configured():
    """
    Check if credentials.yaml has actual credentials filled in.
    If empty/template, prompt the user to enter them.
    Credentials are saved LOCALLY only — never sent to server.
    """
    import yaml

    cred_path = PERSISTENT_DIR / "config" / "credentials.yaml"
    cred_path.parent.mkdir(parents=True, exist_ok=True)

    # Load existing credentials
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

    # First run — prompt user to enter credentials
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
        f.write("# ⚠ This file is NEVER sent to the server!\n\n")
        yaml.dump(creds, f, default_flow_style=False)

    logger.info("")
    logger.info("✓ Credentials saved to config/credentials.yaml")
    logger.info("  (You can edit this file later to change them)")
    logger.info("")

async def main():
    args = parse_args()
    server_url = args.server.rstrip("/")
    api_key = args.key

    # ── Step 0: Check credentials ─────────────────────────
    await ensure_credentials_configured()

    logger.info("=" * 50)
    logger.info("  Quiz Solver — Client Worker")
    logger.info(f"  Server: {server_url}")
    logger.info("=" * 50)

    # ── Step 1: Authenticate ─────────────────────────────
    logger.info("Authenticating with server...")

    try:
        import httpx
    except ImportError:
        # Fallback to urllib if httpx not installed
        import urllib.request
        import urllib.error

        req = urllib.request.Request(
            f"{server_url}/api/auth",
            data=json.dumps({
                "api_key": api_key,
                "hostname": platform.node(),
            }).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                result = json.loads(resp.read())
                logger.info(f"✓ {result['message']}")
        except urllib.error.HTTPError as e:
            error_body = json.loads(e.read()) if e.readable() else {}
            logger.error(f"✗ Authentication failed: {error_body.get('detail', str(e))}")
            return
        except Exception as e:
            logger.error(f"✗ Cannot reach server: {e}")
            return

        httpx = None
    else:
        async with httpx.AsyncClient(timeout=10) as client:
            try:
                resp = await client.post(f"{server_url}/api/auth", json={
                    "api_key": api_key,
                    "hostname": platform.node(),
                })
                if resp.status_code == 403:
                    logger.error(f"✗ {resp.json()['detail']}")
                    return
                resp.raise_for_status()
                logger.info(f"✓ {resp.json()['message']}")
            except httpx.ConnectError:
                logger.error(f"✗ Cannot reach server at {server_url}")
                return
            except Exception as e:
                logger.error(f"✗ Authentication failed: {e}")
                return

    # ── Step 2: Download code (optional) ─────────────────
    is_frozen = getattr(sys, 'frozen', False)  # True when running as .exe
    if is_frozen:
        logger.info("Running as .exe — using bundled code")
    elif not args.no_update:
        logger.info("Downloading latest code from server...")
        try:
            import urllib.request
            req = urllib.request.Request(
                f"{server_url}/api/code?api_key={api_key}",
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                zip_data = resp.read()

            # Preserve local credentials before extracting
            cred_path = PERSISTENT_DIR / "config" / "credentials.yaml"
            saved_creds = None
            if cred_path.exists():
                saved_creds = cred_path.read_text(encoding="utf-8")

            # Extract to project root
            with zipfile.ZipFile(BytesIO(zip_data)) as zf:
                zf.extractall(str(PROJECT_ROOT))

            # Restore saved credentials (don't overwrite with template)
            if saved_creds:
                cred_path.write_text(saved_creds, encoding="utf-8")
                logger.info("✓ Local credentials preserved")

            logger.info(f"✓ Code updated ({len(zip_data):,} bytes)")
        except Exception as e:
            logger.warning(f"⚠ Code download failed (using local): {e}")

    # ── Step 3: Connect WebSocket ────────────────────────
    ws_url = server_url.replace("http://", "ws://").replace("https://", "wss://")
    ws_url = f"{ws_url}/ws?api_key={api_key}"

    logger.info("Connecting WebSocket...")

    try:
        import websockets
    except ImportError:
        logger.error("✗ 'websockets' package not installed. Run: pip install websockets")
        return

    try:
        async with websockets.connect(ws_url) as ws:
            logger.info("✓ WebSocket connected — waiting for tasks...")

            # Import here after code might have been updated
            from src.ws_reporter import WSReporter

            # Start heartbeat
            heartbeat_task = asyncio.create_task(heartbeat_loop(ws))

            try:
                while True:
                    raw = await ws.recv()
                    msg = json.loads(raw)
                    msg_type = msg.get("type", "")
                    msg_data = msg.get("data", {})

                    if msg_type == "heartbeat_ack":
                        continue

                    elif msg_type == "command":
                        action = msg_data.get("action", "")

                        if action == "new_task":
                            task = msg_data.get("task", {})
                            logger.info(f"📋 Received task: {task.get('course_code')} modules={task.get('modules')}")

                            # Create reporter for this task
                            reporter = WSReporter(ws, task["id"])

                            # Run the task
                            await run_task(task, reporter, args.headless)

                        elif action == "no_task":
                            logger.debug("No pending tasks")

                        elif action == "cancel":
                            logger.info("⚠ Task cancelled by server")

                    elif msg_type == "assessment_response":
                        # This is handled inside WSReporter.request_assessment_permission
                        pass

            except websockets.ConnectionClosed:
                logger.warning("Server connection closed")
            finally:
                heartbeat_task.cancel()

    except Exception as e:
        logger.error(f"✗ WebSocket connection failed: {e}")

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


async def heartbeat_loop(ws):
    """Send heartbeat every 30 seconds."""
    try:
        while True:
            await ws.send(json.dumps({"type": "heartbeat"}))
            await asyncio.sleep(30)
    except asyncio.CancelledError:
        pass
    except Exception:
        pass


async def run_task(task: dict, reporter, headless: bool = False):
    """
    Execute a task locally — ALL heavy work happens here.
    This is the bridge between server commands and local orchestrator.
    """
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

        # Pass WSReporter as the dashboard — same interface
        orchestrator = Orchestrator(config, browser, memory, reporter)

        # Inject the WebSocket reporter for assessment permission flow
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
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopped by user.")
    except Exception as e:
        print(f"\n❌ Fatal error: {e}")
        input("\nPress Enter to exit...")

