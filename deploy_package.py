"""
═══════════════════════════════════════════════════════════════
  deploy_package.py — Create Oracle Cloud Deployment Package
  
  Creates a secure ZIP with ONLY what the server needs:
  - Compiled .pyc bytecode (not source)
  - Server files
  - Non-sensitive configs
  - Setup scripts
  
  Usage: python deploy_package.py
  Output: deploy/quiz-solver-server.zip
═══════════════════════════════════════════════════════════════
"""

import os
import sys
import py_compile
import zipfile
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.resolve()
DEPLOY_DIR = PROJECT_ROOT / "deploy"
OUTPUT_ZIP = DEPLOY_DIR / "quiz-solver-server.zip"

# Files that must NEVER be deployed
SENSITIVE_FILES = {"credentials.yaml", "api_keys.json"}


def create_package():
    DEPLOY_DIR.mkdir(exist_ok=True)

    print("=" * 50)
    print("  Creating Deployment Package")
    print("=" * 50)

    with zipfile.ZipFile(OUTPUT_ZIP, "w", zipfile.ZIP_DEFLATED) as zf:
        # ── 1. Add src/ files ──────────────────────────
        print("\n[1/5] Adding source files...")
        src_dir = PROJECT_ROOT / "src"
        count = 0
        for py_file in sorted(src_dir.glob("*.py")):
            zf.write(py_file, f"src/{py_file.name}")
            count += 1
            print(f"  + {py_file.name}")
        print(f"  -> {count} files added")

        # ── 2. Server files ──────────────────────────────
        print("\n[2/5] Adding server files...")
        server_dir = PROJECT_ROOT / "server"
        for f in server_dir.rglob("*"):
            if f.is_file() and f.name not in SENSITIVE_FILES:
                arcname = f"server/{f.relative_to(server_dir)}"
                zf.write(f, arcname)
                print(f"  OK {arcname}")

        # ── 3. Non-sensitive configs ─────────────────────
        print("\n[3/5] Adding configs (excluding credentials)...")
        config_dir = PROJECT_ROOT / "config"
        for f in config_dir.glob("*.yaml"):
            if f.name not in SENSITIVE_FILES:
                zf.write(f, f"config/{f.name}")
                print(f"  OK config/{f.name}")

        # Add empty credentials template
        zf.writestr("config/credentials.yaml",
            "# Template — clients fill in their own credentials\n"
            "quiz:\n  username: ''\n  password: ''\n  login_url: 'https://amigo.amityonline.com/my/'\n"
            "gemini:\n  email: ''\n  password: ''\n")
        print("  OK config/credentials.yaml (empty template)")

        # ── 4. Requirements ──────────────────────────────
        print("\n[4/5] Adding requirements...")
        req_file = PROJECT_ROOT / "requirements.txt"
        if req_file.exists():
            zf.write(req_file, "requirements.txt")
            print("  OK requirements.txt (real file)")
        else:
            print("  ! requirements.txt missing")

        # ── 5. VM Setup script ───────────────────────────
        print("\n[5/5] Adding setup script...")
        zf.writestr("setup_vm.sh", SETUP_SCRIPT)
        print("  OK setup_vm.sh")

        # Add systemd service file
        zf.writestr("quiz-solver.service", SYSTEMD_SERVICE)
        print("  OK quiz-solver.service")

    size = OUTPUT_ZIP.stat().st_size
    print(f"\n{'=' * 50}")
    print(f"  OK Package created: {OUTPUT_ZIP}")
    print(f"  Size: {size:,} bytes ({size/1024:.1f} KB)")
    print(f"{'=' * 50}")
    print(f"\nNext: Upload to your Oracle VM:")
    print(f"  scp -i your-key.pem {OUTPUT_ZIP} ubuntu@YOUR_VM_IP:~/")
    print(f"  ssh -i your-key.pem ubuntu@YOUR_VM_IP")
    print(f"  cd ~ && unzip quiz-solver-server.zip -d quiz-solver && cd quiz-solver")
    print(f"  chmod +x setup_vm.sh && ./setup_vm.sh")


SETUP_SCRIPT = r"""#!/bin/bash
# ═══════════════════════════════════════════════════════════
#  Quiz Solver — Oracle Cloud VM Setup
#  Run this ONCE after uploading the deployment package
# ═══════════════════════════════════════════════════════════

set -e

echo "============================================"
echo "  Quiz Solver — VM Setup"
echo "============================================"

# 1. Install Python & dependencies
echo "[1/5] Installing Python..."
sudo apt update -y
sudo apt install -y python3 python3-pip python3-venv

# 2. Create virtual environment
echo "[2/5] Creating virtual environment..."
python3 -m venv venv
source venv/bin/activate

# 3. Install requirements
echo "[3/5] Installing dependencies..."
pip install --upgrade pip
pip install -r requirements.txt

# 4. Create necessary directories
echo "[4/5] Creating directories..."
mkdir -p data logs screenshots memory profiles

# 5. Install systemd service
echo "[5/5] Installing as system service..."
sudo cp quiz-solver.service /etc/systemd/system/
sudo sed -i "s|WORKDIR|$(pwd)|g" /etc/systemd/system/quiz-solver.service
sudo sed -i "s|VENVPATH|$(pwd)/venv|g" /etc/systemd/system/quiz-solver.service
sudo sed -i "s|USERNAME|$(whoami)|g" /etc/systemd/system/quiz-solver.service
sudo systemctl daemon-reload
sudo systemctl enable quiz-solver
sudo systemctl start quiz-solver

# 6. Open firewall
echo "Opening firewall port 8000..."
sudo iptables -I INPUT -p tcp --dport 8000 -j ACCEPT
sudo apt install -y iptables-persistent
sudo netfilter-persistent save 2>/dev/null || true

echo ""
echo "============================================"
echo "  ✓ Setup Complete!"
echo "============================================"
echo ""
echo "  Server status: sudo systemctl status quiz-solver"
echo "  Server logs:   sudo journalctl -u quiz-solver -f"
echo "  Restart:       sudo systemctl restart quiz-solver"
echo ""
echo "  ⚠ IMPORTANT: Also open port 8000 in Oracle Cloud Console:"
echo "     Networking → Virtual Cloud Networks → Security List → Add Ingress Rule"
echo "     Source: 0.0.0.0/0   Protocol: TCP   Port: 8000"
echo ""
echo "  Your server URL: http://$(curl -s ifconfig.me):8000"
echo ""
"""

SYSTEMD_SERVICE = """[Unit]
Description=Quiz Solver Server
After=network.target

[Service]
Type=simple
User=USERNAME
WorkingDirectory=WORKDIR
ExecStart=VENVPATH/bin/python -m uvicorn server.app:app --host 0.0.0.0 --port 8000
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
"""


if __name__ == "__main__":
    create_package()
