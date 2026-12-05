"""
═══════════════════════════════════════════════════════════════
  build_exe.py — Build Quiz Solver Standalone .exe with Nuitka
  
  Prerequisites:
    pip install nuitka
    pip install ordered-set  (Nuitka optimization)
  
  Usage:
    python build_exe.py
    
  Output:
    dist/quiz-solver.exe
═══════════════════════════════════════════════════════════════
"""

import os
import sys
import shutil
import subprocess
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.resolve()
DIST_DIR = PROJECT_ROOT / "dist"
BUILD_DIR = PROJECT_ROOT / "build_nuitka"

# Server URL to bake into the .exe
# Change this when you get a domain!
SERVER_URL = "http://152.67.160.207:8000"


def check_prerequisites():
    """Check that Nuitka and required tools are installed."""
    print("=" * 60)
    print("  Quiz Solver — .exe Build Script")
    print("=" * 60)
    print()
    
    # Check Python
    print(f"  Python: {sys.version}")
    
    # Check Nuitka
    try:
        import nuitka
        print(f"  Nuitka: {nuitka.__version__ if hasattr(nuitka, '__version__') else 'installed'}")
    except ImportError:
        print("  ✗ Nuitka not installed!")
        print("    Run: pip install nuitka ordered-set")
        return False
    
    # Check C compiler (Nuitka needs one)
    # On Windows, Nuitka can download MinGW automatically
    print("  C Compiler: Nuitka will auto-download MinGW64 if needed")
    print()
    
    return True


def update_server_url():
    """Update the SERVER_URL in client_standalone.py before building."""
    client_file = PROJECT_ROOT / "client_standalone.py"
    if not client_file.exists():
        print("  ✗ client_standalone.py not found!")
        return False
    
    content = client_file.read_text(encoding="utf-8")
    
    # Check current URL
    import re
    match = re.search(r'SERVER_URL\s*=\s*"([^"]+)"', content)
    if match:
        current_url = match.group(1)
        print(f"  Current SERVER_URL: {current_url}")
        
        if current_url != SERVER_URL:
            content = content.replace(
                f'SERVER_URL = "{current_url}"',
                f'SERVER_URL = "{SERVER_URL}"'
            )
            client_file.write_text(content, encoding="utf-8")
            print(f"  Updated to: {SERVER_URL}")
    
    return True


def build():
    """Build the .exe with Nuitka."""
    print("[1/3] Preparing build...")
    
    # Clean previous builds
    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    DIST_DIR.mkdir(parents=True)
    
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    
    # Update server URL
    if not update_server_url():
        return False
    
    print("[2/3] Compiling with Nuitka (this takes 5-15 minutes)...")
    print("       Python → C → Machine Code")
    print()
    
    # Nuitka build command
    cmd = [
        sys.executable, "-m", "nuitka",
        
        # Output mode: single .exe file
        "--standalone",
        "--onefile",
        
        # Output location
        f"--output-dir={BUILD_DIR}",
        f"--output-filename=quiz-solver.exe",
        
        # Include the src package
        "--include-package=src",
        
        # Include config files as data
        f"--include-data-files={PROJECT_ROOT / 'config' / 'settings.yaml'}=config/settings.yaml",
        f"--include-data-files={PROJECT_ROOT / 'config' / 'moodle_selectors.yaml'}=config/moodle_selectors.yaml",
        
        # Windows console (we need input for credentials)
        "--windows-console-mode=force",
        
        # Product info
        "--product-name=Quiz Solver",
        "--product-version=1.0.0",
        "--file-description=Quiz Solver Client",
        "--company-name=QuizSolver",
        
        # Optimization
        "--remove-output",
        
        # Follow imports for all packages we need
        "--follow-imports",
        
        # Exclude server-side packages we don't need in client
        "--nofollow-import-to=uvicorn",
        "--nofollow-import-to=fastapi",
        "--nofollow-import-to=starlette",
        "--nofollow-import-to=aiofiles",
        
        # Auto-download compiler if needed
        "--assume-yes-for-downloads",
        
        # The entry point
        str(PROJECT_ROOT / "client_standalone.py"),
    ]
    
    print("  Command:")
    print(f"  {' '.join(cmd[:5])} ...")
    print()
    
    # Run Nuitka
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        cwd=str(PROJECT_ROOT),
    )
    
    for line in process.stdout:
        line = line.rstrip()
        if line:
            # Show important progress lines
            if any(kw in line.lower() for kw in [
                "nuitka", "compiling", "linking", "creating",
                "error", "warning", "success", "completed",
                "module", "optimization", "generating"
            ]):
                print(f"  {line}")
    
    process.wait()
    
    if process.returncode != 0:
        print()
        print("  ✗ Build FAILED!")
        print("    Check the output above for errors.")
        return False
    
    print()
    print("[3/3] Finalizing...")
    
    # Find the built .exe
    exe_path = None
    for f in BUILD_DIR.rglob("quiz-solver.exe"):
        exe_path = f
        break
    
    if not exe_path:
        # Try alternative names
        for f in BUILD_DIR.rglob("client_standalone.exe"):
            exe_path = f
            break
    
    if not exe_path:
        for f in BUILD_DIR.rglob("*.exe"):
            exe_path = f
            break
    
    if exe_path:
        # Copy to dist/
        final_path = DIST_DIR / "quiz-solver.exe"
        shutil.copy2(exe_path, final_path)
        
        size_mb = final_path.stat().st_size / (1024 * 1024)
        
        print()
        print("=" * 60)
        print(f"  ✓ Build SUCCESS!")
        print(f"  Output: {final_path}")
        print(f"  Size:   {size_mb:.1f} MB")
        print("=" * 60)
        print()
        print("  Usage:")
        print(f"    quiz-solver.exe --key qsk_your_api_key_here")
        print()
        print("  The .exe includes:")
        print("    • All automation code (compiled, not readable)")
        print("    • Settings and selectors configs")
        print("    • Python runtime")
        print()
        print("  The .exe does NOT include:")
        print("    • Your credentials (entered on first run)")
        print("    • Server code")
        print("    • API keys")
        print()
        return True
    else:
        print("  ✗ Could not find built .exe!")
        return False


def main():
    if not check_prerequisites():
        sys.exit(1)
    
    if not build():
        sys.exit(1)


if __name__ == "__main__":
    main()
