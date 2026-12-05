"""
═══════════════════════════════════════════════════════════════
  setup.py — First-Time Login Wizard
  Opens two browser windows for the user to manually log in:
    1. Quiz platform account (Account A)
    2. Gemini account (Account B)
  Sessions are saved to persistent profile directories.
═══════════════════════════════════════════════════════════════
"""

import asyncio
import sys
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich import box

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.resolve()))

from src.utils import Config, PROFILES_DIR
from src.browser_manager import BrowserManager

console = Console()


async def run_setup():
    """Interactive setup wizard for first-time login."""

    console.print()
    console.print(Panel(
        "[bold bright_cyan]🔐 Quiz Solver — Account Setup[/]\n\n"
        "This wizard will help you log into both accounts.\n"
        "Sessions are saved locally and reused automatically.\n"
        "You only need to run this [bold]once[/].",
        box=box.DOUBLE_EDGE,
        border_style="bright_cyan",
    ))
    console.print()

    config = Config()

    # ─── Step 1: Quiz Account Login ─────────────────────────
    console.print("[bold yellow]━━━ Step 1/2: Quiz Platform Login ━━━[/]")
    console.print()
    console.print(
        "A browser window will open. Please [bold]log into your QUIZ account[/].\n"
        "Once you're logged in and can see the course page, come back here."
    )
    console.print()

    quiz_url = console.input("[bold cyan]Enter your Moodle course URL: [/]").strip()
    if not quiz_url:
        quiz_url = "https://lms.example.com"
        console.print(f"[dim]Using placeholder URL: {quiz_url}[/]")

    from playwright.async_api import async_playwright
    playwright = await async_playwright().start()

    quiz_profile = str(PROFILES_DIR / "quiz-profile")
    console.print(f"[dim]Profile directory: {quiz_profile}[/]")

    quiz_context = await playwright.chromium.launch_persistent_context(
        user_data_dir=quiz_profile,
        headless=False,
        viewport={"width": 1366, "height": 768},
        args=[
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
        ],
        ignore_default_args=["--enable-automation"],
    )

    # Anti-detection
    await quiz_context.add_init_script("""
        Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    """)

    quiz_page = quiz_context.pages[0] if quiz_context.pages else await quiz_context.new_page()
    await quiz_page.goto(quiz_url, wait_until="domcontentloaded", timeout=30000)

    console.print()
    console.print("[bold green]✓ Browser opened![/] Log into your quiz account now.")
    console.print("[dim]The browser will stay open until you press Enter here.[/]")
    console.print()
    input("Press [Enter] when you're logged in and ready... ")

    await quiz_context.close()
    console.print("[bold green]✓ Quiz account session saved![/]")
    console.print()

    # ─── Step 2: Gemini Account Login ────────────────────────
    console.print("[bold yellow]━━━ Step 2/2: Gemini Account Login ━━━[/]")
    console.print()
    console.print(
        "A second browser window will open.\n"
        "Please [bold]log into your GEMINI account[/] (Google account for Gemini).\n"
        "Once you can see the Gemini chat interface, come back here."
    )
    console.print()

    gemini_url = config.get("gemini.url", "https://gemini.google.com/app")
    gemini_profile = str(PROFILES_DIR / "gemini-profile")
    console.print(f"[dim]Profile directory: {gemini_profile}[/]")

    gemini_context = await playwright.chromium.launch_persistent_context(
        user_data_dir=gemini_profile,
        headless=False,
        viewport={"width": 1366, "height": 768},
        args=[
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
        ],
        ignore_default_args=["--enable-automation"],
    )

    await gemini_context.add_init_script("""
        Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    """)

    gemini_page = (
        gemini_context.pages[0] if gemini_context.pages
        else await gemini_context.new_page()
    )
    await gemini_page.goto(gemini_url, wait_until="domcontentloaded", timeout=30000)

    console.print()
    console.print("[bold green]✓ Browser opened![/] Log into your Gemini account now.")
    console.print("[dim]The browser will stay open until you press Enter here.[/]")
    console.print()
    input("Press [Enter] when you're logged in and ready... ")

    await gemini_context.close()
    await playwright.stop()

    console.print("[bold green]✓ Gemini account session saved![/]")
    console.print()

    # ─── Done ───────────────────────────────────────────────
    console.print(Panel(
        "[bold bright_green]✅ Setup Complete![/]\n\n"
        "Both account sessions are saved. You can now run the solver:\n\n"
        "  [bold cyan]python run.py[/]\n\n"
        "You won't need to log in again unless your sessions expire.",
        box=box.DOUBLE_EDGE,
        border_style="bright_green",
    ))


def main():
    try:
        asyncio.run(run_setup())
    except KeyboardInterrupt:
        console.print("\n[yellow]Setup cancelled.[/]")
    except Exception as e:
        console.print(f"\n[red]Setup error: {e}[/]")
        raise


if __name__ == "__main__":
    main()
