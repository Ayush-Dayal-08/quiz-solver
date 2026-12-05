# Quiz Solver v3

Automated Moodle / AMIGO quiz & topic solver with a unified localhost Web Command Center (`127.0.0.1:8765`), dual automation engines (**DOM Playwright** and **Windows OS Vision**), and opt-in token-locked Cloudflare Quick Tunnel + Telegram alerts.

## Features

- **Unified Web Command Center (`dashboard.py`)**: Real-time WebSocket telemetry, Pause/Resume, Stop, Live Viewport preview, Run History, Performance/ETA SVG chart, and Settings editor (`config/settings.yaml`).
- **DOM Engine (`src/`)**: Cross-platform Playwright solver supporting Sequential (`mode=1`) and Selective (`mode=2`) workflows.
- **OS Vision Engine (`src_os/`, Windows-only)**: Drives an unmodified Chrome window using WinRT OCR + Win32 `SendInput`, supporting Sequential (`mode=1`), Selective (`mode=2`), Night verification sweeps (`--night`), and Undone Catch-Up (`--undone`, `mode=3`).
- **Opt-In Remote Access (`web/tunnel.py`)**: Binds strictly to `127.0.0.1` by default. Remote Cloudflare Quick Tunnel + Telegram startup notifications are disabled unless explicitly enabled via `--tunnel`, `QUIZ_ENABLE_TUNNEL=1`, or the dashboard **Tunnel** button (guarded by per-session `?token=` authentication).

## Setup & Installation

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
source .venv/bin/activate

pip install -r requirements.txt
python -m playwright install chromium
```

Copy the credentials template if using auto-login or opt-in Telegram alerts:

```bash
copy config\credentials.example.yaml config\credentials.yaml
```

For your first interactive browser login (recommended before unattended runs):

```bash
python setup_login.py
```

## Usage

### Web Command Center (Recommended)

```bash
python dashboard.py
```

Open `http://127.0.0.1:8765`. Use **Settings** in the UI to configure delays, pass thresholds, browser path, `quiz.dashboard_url`, and OS timeouts.

- To auto-start an opt-in remote tunnel on launch: set `QUIZ_ENABLE_TUNNEL=1` before running `python dashboard.py`, or toggle **Tunnel** in the dashboard header at runtime.

### CLI Entry Points

- **OS-Level Solver (Windows only)**:
  - Sequential / interactive: `python run_os.py`
  - Unattended night mode: `python run_os.py --code CSIT120:2,3 --night`
  - Solve all remaining incomplete items across courses: `python run_os.py --undone`
  - Enable opt-in remote Cloudflare + Telegram link: add `--tunnel`
- **DOM Solver CLI (Cross-platform)**:
  - `python run.py`

## Verification & Tests

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

Cross-platform unit, bridge, and API tests run on any OS. Windows OS-vision tests (`tests/test_os_solver.py`) skip automatically on non-Windows platforms or when optional reference screenshots are not present under `screenshots/`.

## Security & Privacy Notes

- `config/credentials.yaml`, `memory/`, `screenshots/`, `logs/`, `data/`, and `profiles/` are excluded via `.gitignore` and must never be committed.
- Never bind the server to `0.0.0.0` or commit credentials or student data.
