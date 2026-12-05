"""
═══════════════════════════════════════════════════════════════
  run.py — Main Entry Point (v2 — Two-Mode System)
  Interactive startup script that:
    1. Displays the banner
    2. Asks user to pick Mode 1 (Sequential) or Mode 2 (Selective)
    3. Collects course code + module number
    4. Launches the orchestrator in the chosen mode
═══════════════════════════════════════════════════════════════
"""

import asyncio
import sys
import argparse
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt, IntPrompt, Confirm
from rich.table import Table
from rich import box

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.resolve()))

from src.utils import Config, PROFILES_DIR, setup_logger
from src.browser_manager import BrowserManager
from src.memory_manager import MemoryManager
from src.dashboard import Dashboard
from src.orchestrator import Orchestrator

console = Console()


def parse_args():
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description="Moodle Quiz Solver — Two-Mode System")
    parser.add_argument("--code", type=str, help="Course code (e.g., CSIT120)")
    parser.add_argument("--modules", type=str, help="Module numbers (comma-separated, e.g., '1,2,3')")
    parser.add_argument("--mode", type=int, choices=[1, 2], help="Mode: 1=Sequential, 2=Selective")
    parser.add_argument("--headless", action="store_true", help="Run in headless mode")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument("--no-dashboard", action="store_true", help="Disable the live dashboard")
    return parser.parse_args()


def check_profiles_exist() -> tuple:
    """Check if login profile directories have session data."""
    quiz_profile = PROFILES_DIR / "quiz-profile"
    gemini_profile = PROFILES_DIR / "gemini-profile"

    quiz_ready = quiz_profile.exists() and any(quiz_profile.iterdir())
    gemini_ready = gemini_profile.exists() and any(gemini_profile.iterdir())

    return quiz_ready, gemini_ready


def get_interactive_inputs(args) -> dict:
    """Collect configuration from user interactively."""

    Dashboard.print_banner()

    # ─── Check Login Sessions ───────────────────────────────
    quiz_ready, gemini_ready = check_profiles_exist()

    if not quiz_ready or not gemini_ready:
        console.print(Panel(
            "[bold yellow]⚠ Account sessions not found![/]\n\n"
            + ("  ❌ Quiz account — not logged in\n" if not quiz_ready else "  ✅ Quiz account — session found\n")
            + ("  ❌ Gemini account — not logged in\n" if not gemini_ready else "  ✅ Gemini account — session found\n")
            + "\nRun [bold cyan]python setup.py[/] first to log in.",
            box=box.ROUNDED,
            border_style="yellow",
        ))

        if Confirm.ask("Would you like to run setup now?", default=True):
            import subprocess
            subprocess.run([sys.executable, "setup.py"], cwd=str(Path(__file__).parent))
            quiz_ready, gemini_ready = check_profiles_exist()
            if not quiz_ready or not gemini_ready:
                console.print("[red]Setup incomplete. Exiting.[/]")
                sys.exit(1)
        else:
            console.print("[red]Cannot proceed without logged-in sessions. Exiting.[/]")
            sys.exit(1)
    else:
        console.print("[green]✅ Both account sessions found![/]")
        console.print()

    # ─── Mode Selection ─────────────────────────────────────
    console.print(Panel(
        "  [bold bright_cyan]1[/]  [bright_white]Sequential Mode[/]\n"
        "     Process entire module(s) in order:\n"
        "     Topic → Quiz → Topic → Quiz → ... → Assessment → Feedback\n"
        "     Content accumulates and is used for each quiz + assessment.\n\n"
        "  [bold bright_cyan]2[/]  [bright_white]Selective Mode[/]\n"
        "     Explore a module, then pick specific items to process.\n"
        "     Choose exactly which quizzes/topics you want to attempt.",
        title="[bold bright_white]⚡ Select Mode[/]",
        box=box.HEAVY,
        border_style="bright_cyan",
        padding=(1, 2),
    ))

    if args.mode:
        mode = args.mode
    else:
        mode_input = Prompt.ask(
            "[bold cyan]Mode[/] [dim](1 or 2)[/]",
            choices=["1", "2"],
            default="1",
        )
        mode = int(mode_input)

    console.print(f"\n  [bold bright_white]Mode {mode}:[/] "
                  f"{'Sequential' if mode == 1 else 'Selective'}\n")

    # ─── Course Code ────────────────────────────────────────
    codes_input = args.code if args.code else Prompt.ask(
        "[bold cyan]Enter course code[/] (e.g., CSIT132)",
        default=""
    )

    if not codes_input.strip():
        console.print("[red]Course code is required. Exiting.[/]")
        sys.exit(1)

    course_code = codes_input.strip().upper()

    # ─── Module Numbers ────────────────────────────────────
    if args.modules:
        module_nums = [int(m.strip()) for m in args.modules.split(",")]
    else:
        modules_input = Prompt.ask(
            "[bold cyan]Module number(s)[/] [dim](e.g. 1 or 1,2,3)[/]",
            default="1"
        )
        module_nums = [int(m.strip()) for m in modules_input.split(",")]

    # ─── Mode-specific options ──────────────────────────────
    include_assessment = False

    if mode == 1:
        include_assessment = Confirm.ask(
            "[bold cyan]Include assessment?[/] [dim](requires user permission at runtime)[/]",
            default=True,
        )

    # ─── Confirmation Panel ─────────────────────────────────
    console.print()

    modules_str = ", ".join(str(m) for m in module_nums)
    mode_label = "Sequential (topic→quiz→...→assessment→feedback)" if mode == 1 else "Selective (pick items)"

    panel_content = (
        f"  [bold bright_white]{course_code}[/]"
        f"  [dim]│[/]  "
        f"Module [bright_cyan]{modules_str}[/]"
        f"  [dim]│[/]  "
        f"Mode [bright_cyan]{mode}[/]\n\n"
        f"  Flow: [bright_cyan]{mode_label}[/]\n"
    )

    if mode == 1:
        panel_content += f"  Assessment: [bright_cyan]{'Yes (will ask permission)' if include_assessment else 'Skip'}[/]\n"

    panel_content += (
        f"\n  [dim]{'─' * 50}[/]\n"
        f"  Headless  [bright_cyan]{'Yes' if args.headless else 'No'}[/]"
        f"  [dim]│[/]  "
        f"Debug  [bright_cyan]{'Yes' if args.debug else 'No'}[/]"
    )

    console.print(Panel(
        panel_content,
        title="[bold bright_white]⚡ Launch Configuration[/]",
        subtitle="[dim]topic • quiz • assessment • feedback[/]",
        box=box.HEAVY,
        border_style="bright_cyan",
        padding=(1, 2),
    ))
    console.print()

    if not Confirm.ask("[bold]Launch?[/]", default=True):
        console.print("[yellow]Cancelled.[/]")
        sys.exit(0)

    return {
        "mode": mode,
        "course_code": course_code,
        "modules": module_nums,
        "include_assessment": include_assessment,
        "headless": args.headless,
        "debug": args.debug,
        "no_dashboard": args.no_dashboard,
    }


async def main_async(inputs: dict):
    """Main async entry point."""

    # Setup logging
    log_level = "DEBUG" if inputs["debug"] else "INFO"
    logger = setup_logger("quiz_solver", level=log_level)
    logger.info("Quiz Solver v2 starting...")

    # Load config
    config = Config()

    if inputs["headless"]:
        config._settings.setdefault("browser", {})["headless"] = True

    # Initialize components
    browser = BrowserManager(config)
    memory = MemoryManager()
    dashboard = Dashboard(
        max_log_lines=config.get("dashboard.max_log_lines", 15)
    )

    if inputs["no_dashboard"]:
        dashboard.disable()

    orchestrator = Orchestrator(config, browser, memory, dashboard)
    await dashboard.start()

    try:
        mode = inputs["mode"]

        if mode == 1:
            await orchestrator.run_sequential(
                course_code=inputs["course_code"],
                target_modules=inputs["modules"],
                include_assessment=inputs["include_assessment"],
            )
        elif mode == 2:
            await orchestrator.run_selective(
                course_code=inputs["course_code"],
                target_modules=inputs["modules"],
            )

    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted by user.[/]")
        orchestrator.stop()
    finally:
        await dashboard.stop()


def main():
    """Main entry point."""
    args = parse_args()
    inputs = get_interactive_inputs(args)

    try:
        asyncio.run(main_async(inputs))
    except KeyboardInterrupt:
        console.print("\n[yellow]Goodbye![/]")
    except Exception as e:
        console.print(f"\n[red]Fatal error: {e}[/]")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
