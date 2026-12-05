"""
run_os.py — OS-Level Local Entry Point (Zero-DOM Quiz Automation)

Runs the Moodle quiz browser in unmodified vanilla Chrome via OS screenshots,
Windows OCR, and Win32 SendInput while keeping Playwright only for Gemini.
Keeps old run.py and src/* DOM files intact as references.
"""

import argparse
import asyncio
from pathlib import Path
import re
import sys
from typing import Dict, List, Optional, Tuple, Union

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich import box

sys.path.insert(0, str(Path(__file__).parent.resolve()))

from src.dashboard import Dashboard
from src.utils import Config, PROFILES_DIR, setup_logger
from src_os.os_orchestrator import OSOrchestrator
from src_os.web_dashboard import WebMirrorDashboard

console = Console()


def _parse_int_list(raw: str) -> List[int]:
    return [int(m.strip()) for m in re.split(r"[,\s]+", raw.strip()) if m.strip().isdigit()]


def parse_course_specs(
    code_raw: Optional[Union[str, List[str]]],
    modules_raw: Optional[str] = None,
) -> Tuple[List[str], Dict[str, List[int]]]:
    """
    Parse uniform or per-subject course & module specifications.

    Supported formats:
      - --code CSIT120,CSIT127 --modules 2,3,4,5
      - --code CSIT120:2,3 CSIT127:3,4,5
      - --code "CSIT120:2,3;CSIT127:3,4,5"
      - --code CSIT120,CSIT127 --modules "2,3;3,4,5"
    """
    joined = (
        " ".join(str(x) for x in code_raw if x).strip()
        if isinstance(code_raw, (list, tuple))
        else str(code_raw or "").strip()
    )
    if not joined:
        return [], {}

    # Normalize spaces around ',' and ':' so inputs like "CSIT120, CSIT127" or "CSIT120 : 2, 3" split cleanly
    normalized = re.sub(r"\s*,\s*", ",", re.sub(r"\s*:\s*", ":", joined))
    # Split on ';', whitespace, or commas immediately before a course code letter (keeps ':2,3' intact)
    tokens = [t.strip(",; ") for t in re.split(r"[;\s]+|,(?=[A-Za-z])", normalized) if t.strip(",; ")]
    courses: List[str] = []
    explicit_map: Dict[str, List[int]] = {}
    for tok in tokens:
        if ":" in tok:
            code_part, mod_part = tok.split(":", 1)
            code = code_part.strip().upper()
            mods = _parse_int_list(mod_part)
            if code:
                courses.append(code)
                if mods:
                    explicit_map[code] = mods
        else:
            code = tok.strip().upper()
            if code:
                courses.append(code)

    mod_groups: List[List[int]] = []
    default_mods: List[int] = []
    if modules_raw and modules_raw.strip():
        if ";" in modules_raw:
            mod_groups = [_parse_int_list(g) for g in modules_raw.split(";")]
        else:
            default_mods = _parse_int_list(modules_raw)

    course_modules: Dict[str, List[int]] = {}
    for idx, code in enumerate(courses):
        if code in explicit_map:
            course_modules[code] = explicit_map[code]
        elif mod_groups and idx < len(mod_groups) and mod_groups[idx]:
            course_modules[code] = mod_groups[idx]
        elif default_mods:
            course_modules[code] = list(default_mods)

    return courses, course_modules


def parse_args():
    parser = argparse.ArgumentParser(description="Quiz Solver — OS-Level Mode")
    parser.add_argument(
        "--code",
        nargs="+",
        help="Course spec(s), e.g. CSIT120,CSIT127 or per-subject CSIT120:2,3 CSIT127:3,4,5",
    )
    parser.add_argument(
        "--modules",
        type=str,
        help="Module numbers: uniform '2,3,4,5' or per-course semicolon list '2,3;3,4,5'",
    )
    parser.add_argument("--mode", type=int, choices=[1, 2], help="1=Sequential, 2=Selective")
    parser.add_argument(
        "--no-assessment",
        action="store_true",
        help="Skip module assessments without prompting",
    )
    parser.add_argument(
        "--no-feedback",
        action="store_true",
        help="Skip module feedback forms (run topics and quizzes only)",
    )
    parser.add_argument(
        "--night",
        action="store_true",
        help="Night mode: quiet unattended run with longer waits, multi-pass catch-up, final retry of dead/locked items, and morning report",
    )
    parser.add_argument(
        "--undone",
        action="store_true",
        help="Undone catch-up mode: scan incomplete courses & modules and complete all remaining topics and quizzes 1-by-1",
    )
    parser.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompts")
    parser.add_argument("--web-port", type=int, default=8765, help="Localhost web Command Center port")
    parser.add_argument("--no-web", action="store_true", help="Disable localhost web dashboard")
    parser.add_argument("--no-tunnel", action="store_true", help="Disable Cloudflare temporary public link & Telegram ping")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument("--no-dashboard", action="store_true", help="Disable Rich dashboard")
    return parser.parse_args()


def get_interactive_inputs(args) -> dict:
    Dashboard.print_banner()
    gemini_profile = PROFILES_DIR / "gemini-profile"
    if not (gemini_profile.exists() and any(gemini_profile.iterdir())):
        console.print(
            "[yellow]Note: Gemini session profile not found yet; "
            "first run may ask you to log into Gemini.[/]\n"
        )

    console.print(
        Panel(
            "  [bold bright_cyan]1[/]  [bright_white]Sequential Mode[/] "
            "(Topic → Quiz → ... → Assessment → Feedback)\n"
            "  [bold bright_cyan]2[/]  [bright_white]Selective Mode[/]  "
            "(Explore module → choose items)",
            title="[bold bright_white]⚡ OS-Level Mode (Zero DOM on Quiz Site)[/]",
            box=box.HEAVY,
            border_style="bright_cyan",
        )
    )

    undone_mode = bool(getattr(args, "undone", False))
    night_mode = bool(getattr(args, "night", False) or undone_mode)
    mode = args.mode or (
        1
        if night_mode
        else int(Prompt.ask("[bold cyan]Mode[/] [dim](1 or 2)[/]", choices=["1", "2"], default="1"))
    )
    code_input = args.code if undone_mode else (
        args.code or Prompt.ask(
            "[bold cyan]Enter course code(s)[/] [dim](e.g. CSIT120:2,3 CSIT127:3,4,5)[/]",
            default="",
        )
    )
    courses, course_modules = parse_course_specs(code_input, args.modules)
    if not courses and not undone_mode:
        console.print("[red]Course code is required.[/]")
        sys.exit(1)

    if courses and not undone_mode and any(c not in course_modules or not course_modules[c] for c in courses):
        modules_raw = args.modules or Prompt.ask("[bold cyan]Module number(s)[/]", default="1")
        courses, course_modules = parse_course_specs(code_input, modules_raw)

    flat_modules = []
    for c in courses:
        for m in course_modules.get(c, []):
            if m not in flat_modules:
                flat_modules.append(m)
    if courses and not undone_mode and not flat_modules:
        flat_modules = [1]
        for c in courses:
            course_modules.setdefault(c, [1])

    include_assessment = False
    if mode == 1 and not night_mode and not undone_mode:
        if getattr(args, "no_assessment", False):
            include_assessment = False
        else:
            include_assessment = True if args.yes else Confirm.ask(
                "[bold cyan]Include assessment?[/] [dim](asks confirmation at runtime)[/]",
                default=True,
            )
    include_feedback = (not night_mode) and (not undone_mode) and (not getattr(args, "no_feedback", False))

    if not args.yes and not night_mode and not Confirm.ask(
        "[bold]Launch OS-Level Solver? (Keep Quiz Chrome visible)[/]", default=True
    ):
        sys.exit(0)

    return {
        "mode": mode,
        "course_code": courses[0] if courses else "ALL",
        "courses": courses,
        "modules": flat_modules,
        "course_modules": course_modules,
        "include_assessment": include_assessment,
        "include_feedback": include_feedback,
        "night_mode": night_mode,
        "undone_mode": undone_mode,
        "debug": args.debug,
        "no_dashboard": args.no_dashboard,
        "web_port": getattr(args, "web_port", 8765),
        "no_web": getattr(args, "no_web", False),
        "no_tunnel": getattr(args, "no_tunnel", False),
    }


def apply_night_config_overrides(config: Config):
    """Apply quiet overnight timeouts & retry defaults in memory without altering settings.yaml."""
    data = getattr(config, "data", None)
    if not isinstance(data, dict):
        return
    night = data.setdefault("night", {})
    night["enabled"] = True
    night.setdefault("verify_passes", 3)
    night.setdefault("verify_cooldown", 15.0)
    night.setdefault("final_pass_cooldown", 25.0)
    data.setdefault("captcha", {})["sound_alert"] = False
    gem = data.setdefault("gemini", {})
    gem["max_wait_seconds"] = max(120, int(gem.get("max_wait_seconds", 45) or 45))
    qz = data.setdefault("quiz", {})
    qz["max_reattempts"] = max(4, int(qz.get("max_reattempts", 3) or 3))


async def main_async(inputs: dict):
    setup_logger("quiz_solver", level="DEBUG" if inputs["debug"] else "INFO")
    config = Config()
    if inputs.get("night_mode"):
        apply_night_config_overrides(config)
    dashboard = WebMirrorDashboard(
        max_log_lines=config.get("dashboard.max_log_lines", 15),
        port=inputs.get("web_port", 8765),
        enable_terminal=not inputs["no_dashboard"],
    )
    if not inputs.get("no_web", False):
        web_url = dashboard.start_web()
        console.print(f"[bold bright_green]🌐 Web Command Center:[/] [link={web_url}]{web_url}[/link]")
        if not inputs.get("no_tunnel", False):
            tunnel_url = await asyncio.to_thread(dashboard.start_tunnel)
            if tunnel_url:
                console.print(f"[bold bright_cyan]🌍 Remote Web Access (Cloudflare):[/] [link={tunnel_url}]{tunnel_url}[/link]")
                courses_list = inputs.get("courses") or ([inputs["course_code"]] if not inputs.get("undone_mode") else ["ALL UNDONE COURSES"])
                mode_label = (
                    "Undone 1-by-1"
                    if inputs.get("undone_mode")
                    else ("Night (Mode 1)" if inputs.get("night_mode") else f"Mode {inputs['mode']}")
                )
                await asyncio.to_thread(
                    dashboard.notify_telegram_start,
                    tunnel_url,
                    courses_list,
                    mode_label,
                )
            else:
                console.print("[yellow]⚠ Cloudflare temporary link unavailable — using localhost dashboard only.[/]")

    orch = OSOrchestrator(config, dashboard)
    await dashboard.start()
    try:
        courses = inputs.get("courses") or [inputs["course_code"]]
        target_mods = inputs.get("course_modules") or inputs["modules"]
        if inputs.get("undone_mode"):
            await orch.run_undone(
                inputs.get("courses") or None,
                inputs.get("course_modules") or None,
                night_mode=bool(inputs.get("night_mode", True)),
            )
        elif inputs["mode"] == 1:
            await orch.run_sequential(
                courses,
                target_mods,
                inputs["include_assessment"],
                include_feedback=inputs.get("include_feedback", True),
                night_mode=bool(inputs.get("night_mode", False)),
            )
        else:
            await orch.run_selective(courses, target_mods)
    except KeyboardInterrupt:
        orch.stop()
    finally:
        await dashboard.stop()
        dashboard.stop_web()


def main():
    args = parse_args()
    inputs = get_interactive_inputs(args)
    try:
        asyncio.run(main_async(inputs))
    except KeyboardInterrupt:
        console.print("\n[yellow]Goodbye![/]")


if __name__ == "__main__":
    main()
