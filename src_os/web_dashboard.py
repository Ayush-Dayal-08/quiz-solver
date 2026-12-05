"""
web_dashboard.py — Localhost Web Command Center mirroring Dashboard + detailed bot telemetry.
Uses Python stdlib ThreadingHTTPServer bound strictly to 127.0.0.1 so it never conflicts
with Playwright, asyncio, or Rich terminal updates and can be viewed from main Chrome across RDP.
"""

import asyncio
from collections import deque
from datetime import datetime
from functools import partial
import hmac
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse
import urllib.request
import yaml

from src.dashboard import Dashboard
from src.utils import LOGS_DIR, MEMORY_DIR, PERSISTENT_DIR, SCREENSHOTS_DIR

logger = logging.getLogger("quiz_solver")

_CLOUDFLARE_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.I)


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
    """Read Telegram bot token & optional chat_id from env or config/credentials.yaml."""
    token = os.environ.get("QUIZ_TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("QUIZ_TELEGRAM_CHAT_ID", "").strip() or None
    cred_path = PERSISTENT_DIR / "config" / "credentials.yaml"
    if cred_path.is_file():
        try:
            with open(cred_path, "r", encoding="utf-8") as f:
                tg = (yaml.safe_load(f) or {}).get("telegram") or {}
            token = token or str(tg.get("bot_token") or "").strip()
            chat_id = chat_id or (str(tg.get("chat_id")).strip() if tg.get("chat_id") is not None else None)
        except Exception as e:
            logger.debug(f"Could not read telegram credentials: {e}")
    return token, chat_id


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
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return bool(body.get("ok"))
    except Exception as e:
        logger.debug(f"Telegram sendMessage failed: {e}")
        return False


_HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Quiz Solver — Web Command Center</title>
<style>
  :root {
    --bg: #0b1020; --panel: #121931; --panel-alt: #182242; --border: #27345e;
    --text: #e6ecff; --muted: #92a0c8; --accent: #38bdf8; --green: #22c55e;
    --amber: #f59e0b; --red: #ef4444; --chip: #1e293b;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: var(--bg); color: var(--text);
    font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    font-size: 14px; line-height: 1.45; padding: 16px;
  }
  .topbar {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 12px; background: var(--panel); border: 1px solid var(--border);
    border-radius: 12px; padding: 14px 18px; margin-bottom: 14px;
  }
  .brand { display: flex; align-items: center; gap: 10px; font-weight: 700; font-size: 17px; }
  .pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px;
    border-radius: 999px; background: var(--chip); border: 1px solid var(--border);
    font-weight: 600; font-size: 12px; color: var(--text);
  }
  .pill.live { border-color: var(--green); color: #86efac; }
  .pill.warn { border-color: var(--amber); color: #fde68a; }
  .pill.err { border-color: var(--red); color: #fca5a5; }
  .ctrl-btn {
    cursor: pointer; display: inline-flex; align-items: center; gap: 6px;
    padding: 5px 12px; border-radius: 999px; border: 1px solid var(--amber);
    background: rgba(245, 158, 11, 0.16); color: #fde68a;
    font-weight: 700; font-size: 12px; transition: opacity .15s, background .15s, border-color .15s;
  }
  .ctrl-btn:hover { background: rgba(245, 158, 11, 0.28); }
  .ctrl-btn.paused {
    border-color: var(--green); background: rgba(34, 197, 94, 0.2); color: #86efac;
  }
  .ctrl-btn.paused:hover { background: rgba(34, 197, 94, 0.32); }
  .ctrl-btn:disabled { opacity: 0.55; cursor: wait; }
  .grid { display: grid; grid-template-columns: repeat(12, 1fr); gap: 14px; }
  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    padding: 14px 16px; display: flex; flex-direction: column; gap: 10px;
  }
  .card h2 { font-size: 13px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); }
  .span-4 { grid-column: span 4; }
  .span-5 { grid-column: span 5; }
  .span-6 { grid-column: span 6; }
  .span-7 { grid-column: span 7; }
  .span-8 { grid-column: span 8; }
  .span-12 { grid-column: span 12; }
  @media (max-width: 1050px) {
    .span-4, .span-5, .span-6, .span-7, .span-8 { grid-column: span 12; }
  }
  .stats-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(115px, 1fr)); gap: 10px; }
  .stat { background: var(--panel-alt); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; }
  .stat .lbl { font-size: 11px; color: var(--muted); text-transform: uppercase; }
  .stat .val { font-size: 20px; font-weight: 700; margin-top: 2px; }
  .kv { display: grid; grid-template-columns: 120px 1fr; gap: 6px 10px; font-size: 13px; }
  .kv .k { color: var(--muted); font-weight: 600; }
  .kv .v { color: var(--text); word-break: break-word; }
  .bar-wrap { width: 100%; height: 8px; background: #0f172a; border-radius: 999px; overflow: hidden; }
  .bar-fill { height: 100%; background: linear-gradient(90deg, var(--accent), var(--green)); width: 0%; transition: width .25s; }
  .shot-box {
    background: #070b16; border: 1px solid var(--border); border-radius: 8px;
    min-height: 220px; display: flex; align-items: center; justify-content: center; overflow: hidden;
  }
  .shot-box img { width: 100%; height: auto; display: block; max-height: 360px; object-fit: contain; }
  .scroll-list {
    max-height: 290px; overflow-y: auto; font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    font-size: 12px; background: #070b16; border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px;
  }
  .log-line { padding: 2px 0; border-bottom: 1px solid rgba(39, 52, 94, 0.3); white-space: pre-wrap; word-break: break-word; }
  .log-ok { color: #86efac; }
  .log-warn { color: #fde68a; }
  .log-err { color: #fca5a5; }
  .queue-item {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 6px 8px; border-bottom: 1px solid rgba(39, 52, 94, 0.45); font-size: 12.5px;
  }
  .queue-item.current { background: rgba(56, 189, 248, 0.14); border-left: 3px solid var(--accent); }
  .queue-item.done { color: #86efac; }
  .queue-item.failed { color: #fca5a5; }
  .badge { font-size: 11px; padding: 2px 7px; border-radius: 6px; background: var(--chip); border: 1px solid var(--border); }
  .reply-box {
    background: #070b16; border: 1px solid var(--border); border-radius: 8px;
    padding: 8px 10px; font-family: ui-monospace, Consolas, monospace; font-size: 12px;
    white-space: pre-wrap; max-height: 110px; overflow-y: auto; color: #cbd5e1;
  }
  table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid rgba(39, 52, 94, 0.45); }
  th { color: var(--muted); font-size: 11px; text-transform: uppercase; }
  .analytics-hdr { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
  .pill-btn {
    cursor: pointer; background: var(--panel-alt); color: var(--muted); border: 1px solid var(--border);
    border-radius: 999px; padding: 3px 10px; font-size: 11px; font-weight: 600;
  }
  .pill-btn.active { background: rgba(56, 189, 248, 0.18); border-color: var(--accent); color: var(--text); }
  .prog-meta { display: flex; justify-content: space-between; font-size: 12px; color: var(--muted); }
  .chart-wrap {
    background: #070b16; border: 1px solid var(--border); border-radius: 8px; padding: 8px 8px 4px;
  }
  #timeChartSvg { width: 100%; height: 205px; display: block; overflow: visible; }
  .breakdown-row {
    display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px;
    font-size: 12px; color: var(--muted); padding-top: 4px; border-top: 1px solid rgba(39, 52, 94, 0.45);
  }
  .stat.compact .val { font-size: 16px; }
</style>
</head>
<body>
  <div class="topbar">
    <div class="brand">
      <span>🎓 Quiz Solver Web Command Center</span>
      <span id="statusPill" class="pill live">⏳ INITIALIZING</span>
      <span id="captchaPill" class="pill">✅ Clear</span>
    </div>
    <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center;">
      <button id="btnPause" class="ctrl-btn" onclick="togglePause()">⏸ Pause</button>
      <span id="metaCourse" class="pill">Course: —</span>
      <span id="metaMode" class="pill">Mode: —</span>
      <span id="metaUptime" class="pill">Uptime: 00:00</span>
      <span id="metaConn" class="pill live">● Live</span>
    </div>
  </div>

  <div class="grid">
    <div class="card span-6">
      <h2>Live Execution Telemetry</h2>
      <div class="kv">
        <div class="k">Module</div><div class="v" id="valModule">—</div>
        <div class="k">Current Item</div><div class="v" id="valQuiz">—</div>
        <div class="k">Queue Progress</div><div class="v" id="valQuizProg">0/0</div>
        <div class="k">Question</div><div class="v" id="valQuestion">—</div>
        <div class="k">Answer</div><div class="v" id="valAnswer">—</div>
        <div class="k">Confidence</div><div class="v" id="valConf">0%</div>
        <div class="k">Context Loaded</div><div class="v" id="valContext">0 chars</div>
      </div>
      <div class="bar-wrap"><div id="progBar" class="bar-fill"></div></div>
      <div class="stats-row">
        <div class="stat"><div class="lbl">Passed</div><div class="val" id="stPassed">0</div></div>
        <div class="stat"><div class="lbl">Failed</div><div class="val" id="stFailed">0</div></div>
        <div class="stat"><div class="lbl">Questions</div><div class="val" id="stQuestions">0</div></div>
        <div class="stat"><div class="lbl">Cached DB</div><div class="val" id="stCached">0</div></div>
        <div class="stat"><div class="lbl">Errors</div><div class="val" id="stErrors">0</div></div>
      </div>
      <h2>Latest Gemini Vision Reply</h2>
      <div id="geminiReply" class="reply-box">Waiting for Gemini Vision query...</div>
    </div>

    <div class="card span-6">
      <h2>Live Quiz Chrome View <span id="shotName" class="badge">none</span></h2>
      <div class="shot-box">
        <img id="shotImg" alt="No screenshot yet" style="display:none;" />
        <span id="shotEmpty" style="color:var(--muted);">Waiting for first capture...</span>
      </div>
    </div>

    <div class="card span-6">
      <h2>Performance, Grade &amp; Job ETA</h2>
      <div class="prog-meta">
        <span id="jobProgLabel">Whole Job Progress: 0% (0/0 modules)</span>
        <span id="valJobConf" style="color:#86efac;">Elapsed: 00:00</span>
      </div>
      <div class="bar-wrap"><div id="jobProgBar" class="bar-fill"></div></div>
      <div class="stats-row">
        <div class="stat compact"><div class="lbl">Avg Quiz Solve</div><div class="val" id="valAvgQuiz">—</div></div>
        <div class="stat compact"><div class="lbl">Avg Topic Time</div><div class="val" id="valAvgTopic">—</div></div>
        <div class="stat compact"><div class="lbl">Avg Task Time</div><div class="val" id="valAvgTask">—</div></div>
        <div class="stat compact"><div class="lbl">Module ETA</div><div class="val" id="valModEta">—</div></div>
        <div class="stat compact"><div class="lbl">Whole Job ETA</div><div class="val" id="valJobEta">—</div></div>
        <div class="stat compact"><div class="lbl">Est Total Job</div><div class="val" id="valJobTotal">—</div></div>
        <div class="stat compact"><div class="lbl">Pass / Avg Grade</div><div class="val" id="valPassRate">—</div></div>
        <div class="stat compact"><div class="lbl">Task Pace</div><div class="val" id="valPace">—</div></div>
      </div>
      <div id="analyticsBreakdown" class="breakdown-row">
        <span>Done: 0 topics, 0 quizzes • Pending: 0</span>
        <span>Locks: 0 | CAPTCHAs: 0 | Retries: 0</span>
      </div>
    </div>

    <div class="card span-6">
      <div class="analytics-hdr">
        <h2>Time Taken vs Tasks Done</h2>
        <div style="display:flex; gap:6px; align-items:center;">
          <button id="btnChartCum" class="pill-btn active" onclick="setChartMode('cum')">Cumulative</button>
          <button id="btnChartPer" class="pill-btn" onclick="setChartMode('per')">Per-Task (s)</button>
        </div>
      </div>
      <div class="chart-wrap">
        <svg id="timeChartSvg" viewBox="0 0 560 205" role="img" aria-label="Time taken versus tasks done chart"></svg>
      </div>
      <div id="chartTip" style="font-size:12px; color:var(--muted);">Hover points on chart for exact task duration &amp; cumulative elapsed time</div>
    </div>

    <div class="card span-5">
      <h2>Module Queue (<span id="queueCount">0</span>)</h2>
      <div id="queueList" class="scroll-list">No module items scanned yet...</div>
    </div>

    <div class="card span-7">
      <h2>Live Command Center Log</h2>
      <div id="logBox" class="scroll-list">Waiting to start...</div>
    </div>

    <div class="card span-5">
      <h2>Quiz Grade History</h2>
      <div class="scroll-list" style="max-height:220px;">
        <table>
          <thead><tr><th>Quiz</th><th>Grade</th><th>Attempts</th><th>Status</th></tr></thead>
          <tbody id="gradesBody"></tbody>
        </table>
      </div>
    </div>

    <div class="card span-7">
      <h2>Detailed Run Log File Tail (<span id="fileLogName">—</span>)</h2>
      <div id="fileLogBox" class="scroll-list" style="max-height:220px;">No file log lines yet...</div>
    </div>
  </div>

<script>
let lastShotKey = "";
let loadingShotKey = "";
let shotReqSeq = 0;
let lastShotObjUrl = "";
let pollBusy = false;
let currentPaused = false;
let chartMode = "cum";
let lastAnalytics = {};
const _urlToken = new URLSearchParams(window.location.search).get("token") || "";
const el = (id) => document.getElementById(id);

function fmtSec(sec, zeroAsDash = true) {
  if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return "—";
  const v = Math.round(Number(sec));
  if (v <= 0) return zeroAsDash ? "—" : "0s";
  const h = Math.floor(v / 3600);
  const m = Math.floor((v % 3600) / 60);
  const s = v % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m > 0) return `${m}m ${String(s).padStart(2, "0")}s`;
  return `${s}s`;
}

function setChartMode(mode) {
  chartMode = mode === "per" ? "per" : "cum";
  el("btnChartCum").classList.toggle("active", chartMode === "cum");
  el("btnChartPer").classList.toggle("active", chartMode === "per");
  renderChart(lastAnalytics);
}

function svgEl(tag, attrs = {}, text = null) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  if (text !== null) node.textContent = text;
  return node;
}

function renderChart(a) {
  const svg = el("timeChartSvg");
  if (!svg) return;
  svg.textContent = "";

  const W = 560, H = 205, PL = 52, PR = 18, PT = 14, PB = 26;
  const PW = W - PL - PR, PH = H - PT - PB;
  const tl = (a && Array.isArray(a.timeline)) ? a.timeline : [];

  svg.appendChild(svgEl("rect", { x: PL, y: PT, width: PW, height: PH, fill: "rgba(15,23,42,0.45)", rx: 4 }));

  if (!tl.length) {
    svg.appendChild(svgEl("text", {
      x: W / 2, y: H / 2, "text-anchor": "middle", fill: "#94a3b8", "font-size": 12
    }, "Waiting for first completed task..."));
    return;
  }

  const pts = tl.map((p, idx) => ({
    x: idx + 1,
    y: chartMode === "cum" ? Number(p.elapsed_s || 0) : Number(p.duration_s || 0),
    raw: p,
  }));
  const yMaxRaw = Math.max(10, ...pts.map((p) => p.y), chartMode === "per" ? Number(a.avg_task_sec || 0) : 0);
  const yMax = yMaxRaw * 1.15;
  const xMin = chartMode === "cum" ? 0 : 1;
  const xMax = Math.max(2, pts.length);

  const sx = (xv) => PL + ((xv - xMin) / Math.max(1, xMax - xMin)) * PW;
  const sy = (yv) => PT + PH - (Math.min(yMax, Math.max(0, yv)) / yMax) * PH;

  for (let i = 0; i <= 3; i++) {
    const frac = i / 3;
    const yv = yMax * frac;
    const yp = sy(yv);
    svg.appendChild(svgEl("line", {
      x1: PL, y1: yp, x2: W - PR, y2: yp,
      stroke: "rgba(148,163,184,0.18)", "stroke-dasharray": "3,3"
    }));
    svg.appendChild(svgEl("text", {
      x: PL - 6, y: yp + 4, "text-anchor": "end", fill: "#94a3b8", "font-size": 10
    }, fmtSec(yv, false)));
  }

  const xTicks = Array.from(new Set([1, Math.ceil(pts.length / 2), pts.length]));
  for (const xt of xTicks) {
    svg.appendChild(svgEl("text", {
      x: sx(xt), y: H - 7, "text-anchor": "middle", fill: "#94a3b8", "font-size": 10
    }, `#${xt}`));
  }

  const linePts = chartMode === "cum" ? [{ x: 0, y: 0 }, ...pts] : pts;
  if (chartMode === "cum" && linePts.length >= 2) {
    const areaD = linePts.map((p, i) => `${i === 0 ? "M" : "L"} ${sx(p.x).toFixed(1)} ${sy(p.y).toFixed(1)}`).join(" ")
      + ` L ${sx(linePts[linePts.length - 1].x).toFixed(1)} ${sy(0).toFixed(1)} L ${sx(0).toFixed(1)} ${sy(0).toFixed(1)} Z`;
    svg.appendChild(svgEl("path", { d: areaD, fill: "rgba(56,189,248,0.12)" }));
  }

  if (linePts.length >= 2) {
    const pathD = linePts.map((p, i) => `${i === 0 ? "M" : "L"} ${sx(p.x).toFixed(1)} ${sy(p.y).toFixed(1)}`).join(" ");
    svg.appendChild(svgEl("path", {
      d: pathD, fill: "none", stroke: "#38bdf8", "stroke-width": 2.4, "stroke-linejoin": "round", "stroke-linecap": "round"
    }));
  }

  if (chartMode === "per" && Number(a.avg_task_sec || 0) > 0) {
    const ay = sy(Number(a.avg_task_sec));
    svg.appendChild(svgEl("line", {
      x1: PL, y1: ay, x2: W - PR, y2: ay,
      stroke: "#22c55e", "stroke-width": 1.4, "stroke-dasharray": "5,4"
    }));
    svg.appendChild(svgEl("text", {
      x: W - PR - 2, y: Math.max(PT + 10, ay - 4), "text-anchor": "end", fill: "#86efac", "font-size": 10
    }, `Avg ${fmtSec(a.avg_task_sec, false)}`));
  } else if (chartMode === "cum" && Number(a.job_eta_sec || 0) > 0 && pts.length > 0) {
    const lastPt = pts[pts.length - 1];
    svg.appendChild(svgEl("line", {
      x1: sx(lastPt.x), y1: sy(lastPt.y), x2: W - PR, y2: PT + 4,
      stroke: "#f59e0b", "stroke-width": 1.3, "stroke-dasharray": "4,4"
    }));
  }

  for (const p of pts) {
    const isQuiz = p.raw.item_type === "quiz" || p.raw.item_type === "assessment";
    const color = p.raw.state === "failed" ? "#ef4444" : isQuiz ? "#f59e0b" : "#38bdf8";
    const cx = sx(p.x), cy = sy(p.y);
    svg.appendChild(svgEl("circle", { cx, cy, r: 3.8, fill: color, stroke: "#0b1020", "stroke-width": 1.4 }));
    const hit = svgEl("circle", { cx, cy, r: 9, fill: "transparent", style: "cursor:pointer;" });
    const showTip = () => {
      el("chartTip").textContent = `#${p.x} • ${p.raw.quiz_number || "-"} ${p.raw.label || ""} (${p.raw.item_type || "?"}) — Task: ${fmtSec(p.raw.duration_s, false)} | Cumulative: ${fmtSec(p.raw.elapsed_s, false)}`;
    };
    hit.addEventListener("mouseenter", showTip);
    hit.addEventListener("click", showTip);
    svg.appendChild(hit);
  }
}

function renderAnalytics(d) {
  const a = (d && d.analytics) ? d.analytics : {};
  lastAnalytics = a;

  const jPct = Number(a.job_progress_pct || 0);
  const modDone = Number(a.completed_modules || 0);
  const modPlan = Number(a.planned_modules || 0);
  el("jobProgLabel").textContent = modPlan > 0
    ? `Whole Job Progress: ${jPct.toFixed(1)}% (${modDone}/${modPlan} modules done)`
    : `Module Progress: ${Number(a.module_progress_pct || 0).toFixed(1)}%`;
  el("valJobConf").textContent = `Elapsed: ${d.uptime || "00:00"}`;
  el("jobProgBar").style.width = `${Math.min(100, Math.max(0, jPct))}%`;

  el("valAvgQuiz").textContent = fmtSec(a.avg_quiz_sec);
  el("valAvgTopic").textContent = fmtSec(a.avg_topic_sec);
  el("valAvgTask").textContent = fmtSec(a.avg_task_sec);
  el("valModEta").textContent = Number(a.pending_in_module || 0) === 0 && Number(a.tasks_done || 0) > 0
    ? "0s"
    : fmtSec(a.module_eta_sec);
  el("valJobEta").textContent = (jPct >= 100 && Number(a.tasks_done || 0) > 0) ? "0s" : fmtSec(a.job_eta_sec);
  el("valJobTotal").textContent = fmtSec(a.est_total_job_sec);

  const hasRes = (Number(d.quizzes_passed || 0) + Number(d.quizzes_failed || 0)) > 0;
  const passStr = hasRes ? `${Number(a.pass_rate_pct || 0).toFixed(0)}%` : "—";
  const gradeStr = a.avg_grade_pct !== null && a.avg_grade_pct !== undefined ? `${Number(a.avg_grade_pct).toFixed(0)}% avg` : "—";
  el("valPassRate").textContent = hasRes ? `${passStr} / ${gradeStr}` : "—";

  const tph = Number(a.tasks_per_hour || 0);
  el("valPace").textContent = tph > 0 ? `${tph.toFixed(1)}/hr` : "—";

  el("analyticsBreakdown").innerHTML = "";
  const leftSpan = document.createElement("span");
  leftSpan.textContent = `Done: ${a.topics_done ?? 0} topics, ${a.quizzes_done ?? 0} quizzes • Pending in mod: ${a.pending_in_module ?? 0} • ${Number(a.questions_per_min || 0).toFixed(1)} Q/min`;
  const rightSpan = document.createElement("span");
  rightSpan.textContent = `Locks: ${a.session_locks ?? 0} | CAPTCHAs: ${a.captchas ?? 0} | Retries: ${a.retries ?? 0}`;
  el("analyticsBreakdown").append(leftSpan, rightSpan);

  renderChart(a);
}

function setLogLines(box, lines) {
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 36;
  box.textContent = "";
  if (!lines || !lines.length) {
    box.textContent = "Waiting...";
    return;
  }
  for (const line of lines) {
    const div = document.createElement("div");
    div.className = "log-line";
    if (line.includes("✓") || line.includes("PASSED")) div.classList.add("log-ok");
    else if (line.includes("⚠") || line.includes("WARNING") || line.includes("🛡️")) div.classList.add("log-warn");
    else if (line.includes("✗") || line.includes("ERROR")) div.classList.add("log-err");
    div.textContent = line;
    box.appendChild(div);
  }
  if (atBottom) box.scrollTop = box.scrollHeight;
}

function renderQueue(items) {
  const box = el("queueList");
  el("queueCount").textContent = String((items || []).length);
  box.textContent = "";
  if (!items || !items.length) {
    box.textContent = "No module items scanned yet...";
    return;
  }
  for (const it of items) {
    const row = document.createElement("div");
    row.className = "queue-item " + (it.state || "pending");
    const left = document.createElement("span");
    const icon = it.state === "done" ? "✓" : it.state === "current" ? "▶" : it.state === "failed" ? "✗" : "•";
    left.textContent = `${icon} ${it.quiz_number || "-"} ${it.text || ""}`;
    const right = document.createElement("span");
    right.className = "badge";
    right.textContent = it.item_type || "?";
    row.appendChild(left);
    row.appendChild(right);
    box.appendChild(row);
  }
}

function renderGrades(results) {
  const tbody = el("gradesBody");
  tbody.textContent = "";
  const entries = Object.entries(results || {}).slice(-20).reverse();
  for (const [k, v] of entries) {
    const tr = document.createElement("tr");
    const c1 = document.createElement("td"); c1.textContent = k;
    const c2 = document.createElement("td"); c2.textContent = (v.latest_grade ?? "-") + "%";
    const c3 = document.createElement("td"); c3.textContent = String(v.attempts ?? "-");
    const c4 = document.createElement("td"); c4.textContent = v.passed ? "PASS ✓" : "FAIL";
    c4.style.color = v.passed ? "#86efac" : "#fca5a5";
    tr.append(c1, c2, c3, c4);
    tbody.appendChild(tr);
  }
}

function renderPauseBtn(paused) {
  currentPaused = Boolean(paused);
  const btn = el("btnPause");
  if (!btn) return;
  btn.classList.toggle("paused", currentPaused);
  btn.textContent = currentPaused ? "▶ Resume" : "⏸ Pause";
  btn.title = currentPaused ? "Resume automation" : "Pause automation safely at next step";
}

async function togglePause() {
  const btn = el("btnPause");
  if (btn) btn.disabled = true;
  try {
    const hdrs = { "Content-Type": "application/json" };
    if (_urlToken) hdrs["X-Dash-Token"] = _urlToken;
    const res = await fetch("/api/pause", {
      method: "POST",
      cache: "no-store",
      headers: hdrs,
      body: JSON.stringify({ paused: !currentPaused }),
    });
    if (res.ok) {
      const out = await res.json();
      renderPauseBtn(out.paused);
      const sp = el("statusPill");
      sp.textContent = `${out.status_emoji || "▶"} ${out.status || "IDLE"}`;
      await poll();
    }
  } catch (e) {
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function poll() {
  if (pollBusy) return;
  pollBusy = true;
  try {
    const hdrs = _urlToken ? { "X-Dash-Token": _urlToken } : {};
    const res = await fetch("/api/state", { cache: "no-store", headers: hdrs });
    if (!res.ok) throw new Error(res.statusText);
    const d = await res.json();

    renderPauseBtn(d.paused);
    const sp = el("statusPill");
    sp.textContent = `${d.status_emoji || "▶"} ${d.status || "IDLE"}`;
    sp.className = "pill " + (d.error_count > 0 && d.status.includes("ERROR") ? "err" : d.paused || d.status.includes("PAUSED") || d.status.includes("CAPTCHA") || d.status.includes("LOCK") || d.status.includes("LOADING") ? "warn" : "live");

    const cp = el("captchaPill");
    cp.textContent = d.captcha_status || "✅ Clear";
    cp.className = "pill " + (String(d.captcha_status).includes("DETECTED") ? "err" : "live");

    el("metaCourse").textContent = `Course: ${d.course_code || "—"}`;
    el("metaMode").textContent = `Mode: ${d.mode_name || "—"}`;
    el("metaUptime").textContent = `Uptime: ${d.uptime || "00:00"}`;
    el("metaConn").textContent = "● Live";
    el("metaConn").className = "pill live";

    el("valModule").textContent = d.module_name || "—";
    el("valQuiz").textContent = d.current_quiz || "—";
    el("valQuizProg").textContent = d.quiz_progress || "0/0";
    el("valQuestion").textContent = d.current_question ? `[${d.question_progress}] ${d.current_question}` : "—";
    el("valAnswer").textContent = d.current_answer || "—";
    el("valConf").textContent = `${Math.round((d.confidence || 0) * 100)}%`;
    el("valContext").textContent = `${(d.context_chars || 0).toLocaleString()} chars`;

    const parts = String(d.quiz_progress || "0/0").split("/");
    const cur = parseInt(parts[0] || "0", 10), tot = parseInt(parts[1] || "0", 10);
    el("progBar").style.width = tot > 0 ? `${Math.min(100, Math.round((cur / tot) * 100))}%` : "0%";

    el("stPassed").textContent = String(d.quizzes_passed ?? 0);
    el("stFailed").textContent = String(d.quizzes_failed ?? 0);
    el("stQuestions").textContent = String(d.total_questions_answered ?? 0);
    el("stCached").textContent = String(d.memory_stats?.cached_answers ?? 0);
    el("stErrors").textContent = String(d.error_count ?? 0);
    el("geminiReply").textContent = d.last_gemini_reply || "Waiting for Gemini Vision query...";

    renderQueue(d.queue_items);
    setLogLines(el("logBox"), d.activity_log);
    el("fileLogName").textContent = d.file_log_name || "—";
    setLogLines(el("fileLogBox"), d.file_log_tail);
    renderGrades(d.quiz_results);
    renderAnalytics(d);

    if (d.latest_screenshot && d.latest_screenshot.name) {
      const shot = d.latest_screenshot;
      const key = `${shot.seq || 0}:${shot.mtime}:${shot.name}`;
      if (key !== lastShotKey && key !== loadingShotKey) {
        loadingShotKey = key;
        const reqId = ++shotReqSeq;
        const tokQ = _urlToken ? `&token=${encodeURIComponent(_urlToken)}` : "";
        const imgUrl = `/api/latest-screenshot?k=${encodeURIComponent(key)}&r=${reqId}${tokQ}`;
        fetch(imgUrl, { cache: "no-store", headers: hdrs })
          .then((r) => {
            if (!r.ok) throw new Error(r.statusText);
            return r.blob();
          })
          .then((blob) => {
            if (reqId !== shotReqSeq) return;
            const objUrl = URL.createObjectURL(blob);
            const pre = new Image();
            pre.onload = () => {
              if (reqId !== shotReqSeq) {
                URL.revokeObjectURL(objUrl);
                return;
              }
              lastShotKey = key;
              loadingShotKey = "";
              const img = el("shotImg");
              const prevObjUrl = lastShotObjUrl;
              lastShotObjUrl = objUrl;
              img.src = objUrl;
              img.style.display = "block";
              el("shotEmpty").style.display = "none";
              el("shotName").textContent = shot.name;
              if (prevObjUrl) setTimeout(() => URL.revokeObjectURL(prevObjUrl), 250);
            };
            pre.onerror = () => {
              URL.revokeObjectURL(objUrl);
              if (reqId === shotReqSeq) loadingShotKey = "";
            };
            pre.src = objUrl;
          })
          .catch(() => {
            if (reqId === shotReqSeq) loadingShotKey = "";
          });
      } else if (key === lastShotKey) {
        el("shotName").textContent = shot.name;
      }
    }
  } catch (e) {
    el("metaConn").textContent = "● Offline / Finished";
    el("metaConn").className = "pill err";
  } finally {
    pollBusy = false;
  }
}
poll();
setInterval(poll, 1000);
</script>
</body>
</html>
"""


class _CommandCenterHandler(BaseHTTPRequestHandler):
    """Serves Web Command Center UI, live JSON state, and sandboxed PNG screenshots."""

    def __init__(self, dashboard: "WebMirrorDashboard", *args, **kwargs):
        self.dashboard = dashboard
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args):
        return  # Keep terminal Dashboard clean

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        data: bytes,
        extra_headers: Optional[Dict[str, str]] = None,
    ):
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _is_local_direct_request(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        has_proxy = any(
            self.headers.get(h)
            for h in ("CF-Connecting-IP", "CF-Ray", "X-Forwarded-For", "X-Forwarded-Host")
        )
        return host in ("127.0.0.1", "localhost", "") and not has_proxy

    def _has_valid_token(self, parsed) -> Tuple[bool, bool]:
        """Return (is_authorized, matched_via_query_param). Direct localhost bypasses token check."""
        if self._is_local_direct_request():
            return True, False
        expected = self.dashboard._access_token
        qs = parse_qs(parsed.query)
        q_tok = (qs.get("token") or [""])[0]
        if q_tok and hmac.compare_digest(q_tok, expected):
            return True, True
        h_tok = (self.headers.get("X-Dash-Token") or "").strip()
        if h_tok and hmac.compare_digest(h_tok, expected):
            return True, False
        raw_cookie = self.headers.get("Cookie") or ""
        if raw_cookie:
            try:
                c = SimpleCookie()
                c.load(raw_cookie)
                m = c.get("quiz_dash_token")
                if m and hmac.compare_digest(m.value, expected):
                    return True, False
            except Exception:
                pass
        return False, False

    def do_GET(self):
        parsed = urlparse(self.path)
        ok, from_query = self._has_valid_token(parsed)
        if not ok:
            self._send_bytes(
                HTTPStatus.FORBIDDEN,
                "text/plain; charset=utf-8",
                b"Forbidden: open the full link containing ?token=... sent to Telegram.",
            )
            return

        if parsed.path == "/":
            extra = None
            if from_query:
                extra = {
                    "Set-Cookie": f"quiz_dash_token={self.dashboard._access_token}; Path=/; HttpOnly; SameSite=Lax"
                }
            self._send_bytes(
                HTTPStatus.OK,
                "text/html; charset=utf-8",
                _HTML_PAGE.encode("utf-8"),
                extra_headers=extra,
            )
            return

        if parsed.path == "/api/state":
            payload = json.dumps(self.dashboard.to_state_dict(), ensure_ascii=False).encode("utf-8")
            self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", payload)
            return

        if parsed.path == "/api/latest-screenshot":
            shot = self.dashboard.get_latest_screenshot(include_bytes=True)
            if shot and shot.get("bytes") is not None:
                self._send_bytes(HTTPStatus.OK, shot["mime"], shot["bytes"])
                return
            self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain", b"No screenshot available")
            return

        if parsed.path == "/api/screenshot":
            qs = parse_qs(parsed.query)
            raw_name = (qs.get("name") or [""])[0]
            # Strictly forbid traversal: single filename inside SCREENSHOTS_DIR only
            if not raw_name or Path(raw_name).name != raw_name or not raw_name.lower().endswith(".png"):
                self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain", b"Invalid screenshot")
                return
            shots_root = SCREENSHOTS_DIR.resolve()
            candidate = (shots_root / raw_name).resolve()
            if candidate.parent != shots_root or not candidate.is_file():
                self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")
                return
            self._send_bytes(HTTPStatus.OK, "image/png", candidate.read_bytes())
            return

        self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")

    def do_POST(self):
        parsed = urlparse(self.path)
        ok, _ = self._has_valid_token(parsed)
        if not ok:
            self._send_bytes(
                HTTPStatus.FORBIDDEN,
                "text/plain; charset=utf-8",
                b"Forbidden: open the full link containing ?token=... sent to Telegram.",
            )
            return

        if parsed.path == "/api/pause":
            try:
                raw_len = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                raw_len = 0
            body = b""
            if 0 < raw_len <= 4096:
                body = self.rfile.read(raw_len)
            target_paused = None
            if body:
                try:
                    data = json.loads(body.decode("utf-8"))
                    if isinstance(data, dict) and "paused" in data:
                        target_paused = bool(data["paused"])
                except Exception:
                    pass
            if target_paused is None:
                target_paused = not self.dashboard.is_paused()
            now_paused = self.dashboard.set_paused(target_paused)
            payload = json.dumps(
                {
                    "ok": True,
                    "paused": now_paused,
                    "status": self.dashboard.status,
                    "status_emoji": self.dashboard.status_emoji,
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", payload)
            return

        self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")


class WebMirrorDashboard(Dashboard):
    """
    Drop-in Dashboard subclass that keeps the Rich terminal UI intact while streaming
    live telemetry, logs, queue state, grades, and screenshots to 127.0.0.1.
    """

    def __init__(self, max_log_lines: int = 15, port: int = 8765, enable_terminal: bool = True):
        super().__init__(max_log_lines=max_log_lines)
        if not enable_terminal:
            self.disable()
        self._lock = threading.RLock()
        self._requested_port = port
        self.web_port: Optional[int] = None
        self.web_url: Optional[str] = None
        self.tunnel_url: Optional[str] = None
        self._access_token: str = secrets.token_urlsafe(16)
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._tunnel_proc: Optional[subprocess.Popen] = None
        self._tunnel_thread: Optional[threading.Thread] = None
        self._tg_watch_stop = threading.Event()
        self._tg_watch_thread: Optional[threading.Thread] = None

        self._started_ts = time.time()
        self.course_code: str = ""
        self.mode_name: str = ""
        self.context_chars: int = 0
        self.last_gemini_reply: str = ""
        self.queue_items: List[Dict[str, Any]] = []
        self._web_log: deque = deque(maxlen=250)
        self._memory_ref = None
        self._total_modules_planned: int = 0
        self._completed_modules_count: int = 0
        self._last_task_done_ts: float = self._started_ts
        self._item_start_ts: Dict[int, float] = {}
        self._recorded_queue_ids: set = set()
        self._task_timeline: List[Dict[str, Any]] = []
        self._session_lock_hits: int = 0
        self._captcha_hits: int = 0
        self._retry_hits: int = 0
        self._live_frame_bytes: Optional[bytes] = None
        self._live_frame_mime: str = "image/jpeg"
        self._live_frame_name: str = ""
        self._live_frame_seq: int = 0
        self._live_frame_ts: float = 0.0
        self._paused: bool = False
        self._pre_pause_status: Optional[Tuple[str, str]] = None

    def set_status(self, status: str, emoji: str = "▶"):
        with self._lock:
            if self._paused and status != "PAUSED":
                self._pre_pause_status = (status, emoji)
                return
            super().set_status(status, emoji)

    def is_paused(self) -> bool:
        with self._lock:
            return bool(self._paused)

    def set_paused(self, paused: bool) -> bool:
        """Pause or resume automation safely while preserving prior dashboard status."""
        want = bool(paused)
        with self._lock:
            if want == self._paused:
                return self._paused
            self._paused = want
            if want:
                if self.status != "PAUSED":
                    self._pre_pause_status = (self.status, getattr(self, "status_emoji", "▶"))
                super().set_status("PAUSED", "⏸")
                self.log("Automation paused from Web Dashboard", "⏸")
            else:
                prev = self._pre_pause_status
                self._pre_pause_status = None
                if prev and prev[0] != "PAUSED":
                    super().set_status(prev[0], prev[1])
                elif self.status == "PAUSED":
                    super().set_status("RUNNING", "▶")
                self.log("Automation resumed from Web Dashboard", "▶")
            return self._paused

    async def wait_if_paused(self, check_interval: float = 0.25):
        """Suspend coroutine while Web Dashboard pause is active."""
        while self.is_paused():
            await asyncio.sleep(check_interval)

    # ─── Extended Telemetry Setters ─────────────────────────

    def set_job_plan(self, total_modules: int, completed_modules: int = 0):
        with self._lock:
            self._total_modules_planned = max(0, int(total_modules))
            done = max(0, int(completed_modules))
            if self._total_modules_planned > 0:
                done = min(done, self._total_modules_planned)
            self._completed_modules_count = done

    def set_course(self, course_code: str):
        with self._lock:
            self.course_code = course_code

    def set_mode(self, mode_name: str):
        with self._lock:
            self.mode_name = mode_name

    def set_memory(self, memory_manager):
        with self._lock:
            self._memory_ref = memory_manager

    def set_context_chars(self, count: int):
        with self._lock:
            self.context_chars = int(count)

    def set_gemini_reply(self, reply: str):
        with self._lock:
            self.last_gemini_reply = (reply or "").strip()

    def set_queue(self, items: List[dict], current_index: int = -1):
        with self._lock:
            self._item_start_ts = {}
            self._recorded_queue_ids = set()
            out: List[Dict[str, Any]] = []
            for idx, it in enumerate(items):
                if idx == current_index:
                    state = "current"
                    self._item_start_ts[idx] = time.time()
                elif it.get("is_completed"):
                    state = "done"
                    self._recorded_queue_ids.add(idx)
                else:
                    state = "pending"
                out.append(
                    {
                        "index": idx + 1,
                        "item_type": it.get("item_type", "?"),
                        "quiz_number": it.get("quiz_number") or "-",
                        "text": it.get("text", "Unknown"),
                        "state": state,
                    }
                )
            self.queue_items = out

    def mark_queue_item(self, index: int, state: str):
        with self._lock:
            if 0 <= index < len(self.queue_items):
                self.queue_items[index]["state"] = state
                if state == "current":
                    self._item_start_ts[index] = time.time()
                elif state in ("done", "failed") and index not in self._recorded_queue_ids:
                    self._recorded_queue_ids.add(index)
                    now_ts = time.time()
                    duration_s = round(max(0.1, now_ts - self._last_task_done_ts), 1)
                    self._last_task_done_ts = now_ts
                    elapsed_s = round(max(0.0, now_ts - self._started_ts), 1)
                    item = self.queue_items[index]
                    self._task_timeline.append(
                        {
                            "seq": len(self._task_timeline) + 1,
                            "item_type": item.get("item_type", "?"),
                            "quiz_number": item.get("quiz_number") or "-",
                            "label": (item.get("text") or "Unknown")[:48],
                            "state": state,
                            "duration_s": duration_s,
                            "elapsed_s": elapsed_s,
                            "module": self.module_name,
                        }
                    )

    def log(self, message: str, icon: str = "→"):
        with self._lock:
            timestamp = datetime.now().strftime("%H:%M:%S")
            entry = f"{timestamp}  {icon} {message}"
            self.activity_log.append(entry)
            self._web_log.append(entry)
            low = message.lower()
            if "session lock" in low or "session_lock" in low:
                self._session_lock_hits += 1
            if "captcha detected" in low or "captcha still" in low:
                self._captcha_hits += 1
            if "retrying" in low or "retry" in low:
                self._retry_hits += 1
        logger.info(message)

    # ─── State & Disk Helpers ───────────────────────────────

    def set_live_frame(
        self,
        image: Any,
        label: str = "live",
        force: bool = False,
        min_interval: float = 0.8,
    ) -> bool:
        """Store compressed in-memory live viewport frame for low-latency Web View streaming."""
        if image is None:
            return False
        now = time.time()
        with self._lock:
            if not force and self._live_frame_bytes is not None and (now - self._live_frame_ts) < max(0.1, float(min_interval)):
                return False

        # Resize/compress outside self._lock so capture encoding never stalls dashboard reads
        mime = "image/jpeg"
        buf = io.BytesIO()
        try:
            frame = image
            w, h = getattr(frame, "size", (0, 0))
            if w > 1280 and h > 0:
                new_h = max(1, int(round(h * 1280.0 / w)))
                frame = frame.resize((1280, new_h))
            if getattr(frame, "mode", "RGB") != "RGB":
                frame = frame.convert("RGB")
            frame.save(buf, format="JPEG", quality=72, optimize=True)
        except Exception:
            buf = io.BytesIO()
            try:
                image.save(buf, format="PNG")
                mime = "image/png"
            except Exception:
                return False

        data = buf.getvalue()
        if not data:
            return False

        clean_lbl = "".join(c if c.isalnum() or c in "-_." else "_" for c in (label or "live")).strip("_") or "live"
        frame_name = f"{datetime.now().strftime('%H:%M:%S')} · {clean_lbl}"
        with self._lock:
            self._live_frame_seq += 1
            self._live_frame_bytes = data
            self._live_frame_mime = mime
            self._live_frame_name = frame_name
            self._live_frame_ts = time.time()
        return True

    def get_live_frame(self) -> Optional[Tuple[bytes, str, str, float, int]]:
        """Return (bytes, mime, label_name, timestamp, monotonic_seq) of current in-memory frame."""
        with self._lock:
            if self._live_frame_bytes is None:
                return None
            return (
                self._live_frame_bytes,
                self._live_frame_mime,
                self._live_frame_name,
                self._live_frame_ts,
                self._live_frame_seq,
            )

    def get_latest_screenshot(self, include_bytes: bool = False) -> Optional[Dict[str, Any]]:
        """Return metadata (and optionally bytes) for the freshest screenshot source (live memory vs disk)."""
        live = self.get_live_frame()
        latest_path = self._latest_screenshot_path()
        disk_mtime = 0.0
        if latest_path is not None:
            try:
                disk_mtime = float(latest_path.stat().st_mtime)
            except Exception:
                latest_path = None

        if live is not None:
            data, mime, fname, fts, fseq = live
            if latest_path is None or disk_mtime <= fts + 1.0:
                res: Dict[str, Any] = {
                    "name": fname,
                    "mtime": round(fts, 3),
                    "seq": fseq,
                    "mime": mime,
                }
                if include_bytes:
                    res["bytes"] = data
                return res

        if latest_path is not None and latest_path.is_file():
            res = {
                "name": latest_path.name,
                "mtime": round(disk_mtime, 3),
                "seq": 0,
                "mime": "image/png",
            }
            if include_bytes:
                try:
                    res["bytes"] = latest_path.read_bytes()
                except Exception:
                    return None
            return res
        return None

    @staticmethod
    def _latest_screenshot_path() -> Optional[Path]:
        if not SCREENSHOTS_DIR.exists():
            return None
        try:
            shots = [p for p in SCREENSHOTS_DIR.glob("*.png") if p.is_file()]
            if not shots:
                return None
            return max(shots, key=lambda p: p.stat().st_mtime)
        except Exception:
            return None

    @staticmethod
    def _latest_log_tail(max_lines: int = 80) -> tuple[str, List[str]]:
        if not LOGS_DIR.exists():
            return "—", []
        try:
            logs = [p for p in LOGS_DIR.glob("run_*.log") if p.is_file()]
            if not logs:
                return "—", []
            latest = max(logs, key=lambda p: p.stat().st_mtime)
            lines = latest.read_text(encoding="utf-8", errors="replace").splitlines()
            return latest.name, lines[-max_lines:]
        except Exception:
            return "—", []

    def _compute_analytics(self, elapsed_raw: float, quiz_results: dict) -> Dict[str, Any]:
        done_events = [pt for pt in self._task_timeline if pt["state"] == "done"]
        topic_durs = [pt["duration_s"] for pt in done_events if pt["item_type"] == "topic"]
        quiz_durs = [pt["duration_s"] for pt in done_events if pt["item_type"] in ("quiz", "assessment")]
        all_durs = [pt["duration_s"] for pt in done_events]

        tasks_done = len(done_events)
        topics_done = len(topic_durs)
        quizzes_done = len(quiz_durs)
        avg_topic_sec = round(sum(topic_durs) / topics_done, 1) if topics_done else 0.0
        avg_quiz_sec = round(sum(quiz_durs) / quizzes_done, 1) if quizzes_done else 0.0
        avg_task_sec = round(sum(all_durs) / tasks_done, 1) if tasks_done else 0.0

        mod_total = len(self.queue_items)
        mod_done = sum(1 for it in self.queue_items if it.get("state") == "done")
        mod_pending = max(0, mod_total - mod_done)
        mod_frac = (mod_done / mod_total) if mod_total > 0 else 0.0

        rem_topics = sum(
            1 for it in self.queue_items if it.get("state") != "done" and it.get("item_type") == "topic"
        )
        rem_other = max(0, mod_pending - rem_topics)
        t_est = avg_topic_sec if avg_topic_sec > 0 else avg_task_sec
        q_est = avg_quiz_sec if avg_quiz_sec > 0 else avg_task_sec
        module_eta_sec = round(rem_topics * t_est + rem_other * q_est, 1) if mod_pending > 0 else 0.0

        if self._total_modules_planned > 0:
            effective_units = min(float(self._total_modules_planned), self._completed_modules_count + mod_frac)
            job_frac = min(1.0, max(0.0, effective_units / self._total_modules_planned))
        else:
            job_frac = mod_frac

        job_progress_pct = round(job_frac * 100.0, 1)
        if job_frac > 0 and elapsed_raw > 0 and (tasks_done > 0 or self._completed_modules_count > 0):
            est_total_job_sec = round(elapsed_raw / job_frac, 1)
            job_eta_sec = round(max(0.0, est_total_job_sec - elapsed_raw), 1)
        else:
            est_total_job_sec = 0.0
            job_eta_sec = 0.0

        total_quizzes_judged = self.quizzes_passed + self.quizzes_failed
        pass_rate_pct = round((self.quizzes_passed / total_quizzes_judged) * 100.0, 1) if total_quizzes_judged else 0.0

        grades = []
        for v in (quiz_results or {}).values():
            try:
                g = v.get("latest_grade")
                if g is not None:
                    grades.append(float(g))
            except Exception:
                pass
        avg_grade_pct = round(sum(grades) / len(grades), 1) if grades else None

        tasks_per_hour = round(tasks_done / (elapsed_raw / 3600.0), 1) if elapsed_raw > 0 and tasks_done else 0.0
        questions_per_min = (
            round(self.total_questions_answered / (elapsed_raw / 60.0), 1)
            if elapsed_raw > 0 and self.total_questions_answered
            else 0.0
        )

        return {
            "tasks_done": tasks_done,
            "topics_done": topics_done,
            "quizzes_done": quizzes_done,
            "avg_topic_sec": avg_topic_sec,
            "avg_quiz_sec": avg_quiz_sec,
            "avg_task_sec": avg_task_sec,
            "pending_in_module": mod_pending,
            "module_progress_pct": round(mod_frac * 100.0, 1),
            "module_eta_sec": module_eta_sec,
            "planned_modules": self._total_modules_planned,
            "completed_modules": self._completed_modules_count,
            "job_progress_pct": job_progress_pct,
            "est_total_job_sec": est_total_job_sec,
            "job_eta_sec": job_eta_sec,
            "pass_rate_pct": pass_rate_pct,
            "avg_grade_pct": avg_grade_pct,
            "tasks_per_hour": tasks_per_hour,
            "questions_per_min": questions_per_min,
            "session_locks": self._session_lock_hits,
            "captchas": self._captcha_hits,
            "retries": self._retry_hits,
            "elapsed_sec": round(elapsed_raw, 1),
            "timeline": list(self._task_timeline[-300:]),
        }

    def to_state_dict(self) -> Dict[str, Any]:
        # Perform potentially slow disk scans outside self._lock so logging/UI updates never block
        shot_meta = self.get_latest_screenshot(include_bytes=False)
        file_log_name, file_log_tail = self._latest_log_tail()

        with self._lock:
            elapsed_raw = max(0.0, time.time() - self._started_ts)
            elapsed = int(elapsed_raw)
            h, rem = divmod(elapsed, 3600)
            m, s = divmod(rem, 60)
            uptime = f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

            mem_stats = {}
            quiz_results = {}
            if self._memory_ref is not None:
                try:
                    mem_stats = self._memory_ref.get_stats()
                    quiz_results = dict(self._memory_ref.quiz_results)
                except Exception:
                    pass

            analytics = self._compute_analytics(elapsed_raw, quiz_results)

            return {
                "status": self.status,
                "status_emoji": self.status_emoji,
                "paused": self._paused,
                "course_code": self.course_code,
                "mode_name": self.mode_name,
                "module_name": self.module_name,
                "current_quiz": self.current_quiz,
                "quiz_progress": self.quiz_progress,
                "current_question": self.current_question,
                "question_progress": self.question_progress,
                "current_answer": self.current_answer,
                "confidence": self.confidence,
                "captcha_status": self.captcha_status,
                "quizzes_passed": self.quizzes_passed,
                "quizzes_failed": self.quizzes_failed,
                "total_questions_answered": self.total_questions_answered,
                "error_count": self.error_count,
                "uptime": uptime,
                "context_chars": self.context_chars,
                "last_gemini_reply": self.last_gemini_reply,
                "queue_items": list(self.queue_items),
                "activity_log": list(self._web_log),
                "memory_stats": mem_stats,
                "quiz_results": quiz_results,
                "latest_screenshot": shot_meta,
                "file_log_name": file_log_name,
                "file_log_tail": file_log_tail,
                "analytics": analytics,
                "web_url": self.web_url,
                "tunnel_url": self.tunnel_url,
            }

    # ─── Web Server Lifecycle ───────────────────────────────

    def start_web(self) -> str:
        """Start localhost HTTP dashboard server and return its base URL."""
        if self._httpd is not None and self.web_url:
            return self.web_url

        handler_cls = partial(_CommandCenterHandler, self)
        ports = [0] if self._requested_port == 0 else list(range(self._requested_port, self._requested_port + 16))
        last_err: Optional[Exception] = None
        for p in ports:
            try:
                httpd = ThreadingHTTPServer(("127.0.0.1", p), handler_cls)
                httpd.daemon_threads = True
                self._httpd = httpd
                self.web_port = httpd.server_address[1]
                self.web_url = f"http://127.0.0.1:{self.web_port}"
                self._thread = threading.Thread(
                    target=httpd.serve_forever, kwargs={"poll_interval": 0.25}, daemon=True
                )
                self._thread.start()
                return self.web_url
            except OSError as exc:
                last_err = exc
        raise RuntimeError(f"Could not bind localhost web dashboard: {last_err}")

    def stop_web(self):
        """Shut down Cloudflare tunnel, Telegram watcher, and localhost HTTP server cleanly."""
        self.stop_tunnel()
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    # ─── Cloudflare Quick Tunnel & Telegram Ping ────────────

    def start_tunnel(self, timeout: float = 20.0) -> Optional[str]:
        """Expose local dashboard over a temporary *.trycloudflare.com HTTPS URL."""
        if self.tunnel_url and self._tunnel_proc is not None and self._tunnel_proc.poll() is None:
            return self.tunnel_url
        if not self.web_port:
            self.start_web()

        exe = _find_cloudflared_exe()
        if not exe:
            logger.warning("cloudflared.exe not found — skipping Cloudflare remote link")
            return None

        cmd = [
            exe,
            "tunnel",
            "--url",
            f"http://127.0.0.1:{self.web_port}",
            "--no-autoupdate",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as e:
            logger.warning(f"Could not launch cloudflared tunnel: {e}")
            return None

        self._tunnel_proc = proc
        found_url: Dict[str, Optional[str]] = {"base": None}
        found_ev = threading.Event()

        def _drain_reader():
            stream = proc.stdout
            if stream is None:
                found_ev.set()
                return
            try:
                for raw_line in iter(stream.readline, ""):
                    if not found_url["base"]:
                        m = _CLOUDFLARE_URL_RE.search(raw_line)
                        if m:
                            found_url["base"] = m.group(0).rstrip("/")
                            found_ev.set()
            except Exception:
                pass
            finally:
                found_ev.set()

        self._tunnel_thread = threading.Thread(target=_drain_reader, daemon=True)
        self._tunnel_thread.start()
        found_ev.wait(timeout=timeout)

        base = found_url["base"]
        if not base:
            logger.warning("Cloudflare quick tunnel did not emit URL before timeout")
            self.stop_tunnel()
            return None

        self.tunnel_url = f"{base}/?token={self._access_token}"
        self.log_info(f"🌍 Cloudflare remote dashboard: {self.tunnel_url}")
        return self.tunnel_url

    def stop_tunnel(self):
        """Terminate running cloudflared tunnel process and Telegram watcher."""
        self._tg_watch_stop.set()
        if self._tunnel_proc is not None:
            try:
                if self._tunnel_proc.poll() is None:
                    self._tunnel_proc.terminate()
                    try:
                        self._tunnel_proc.wait(timeout=2.5)
                    except Exception:
                        self._tunnel_proc.kill()
            except Exception:
                pass
            self._tunnel_proc = None
        self.tunnel_url = None

    def notify_telegram_start(
        self,
        tunnel_url: Optional[str] = None,
        courses: Optional[List[str]] = None,
        mode_label: str = "",
    ) -> bool:
        """Ping the user on Telegram with the temporary Cloudflare link when run starts."""
        bot_token, cfg_chat_id = _load_telegram_config()
        if not bot_token:
            return False

        link = tunnel_url or self.tunnel_url or self.web_url or ""
        course_str = ", ".join(courses) if courses else (self.course_code or "—")
        lines = [
            "🎓 Quiz Solver Started",
            f"📚 Courses: {course_str}",
        ]
        if mode_label:
            lines.append(f"⚙️ Mode: {mode_label}")
        if link:
            lines.append(f"🌍 Remote Dashboard:\n{link}")
        if self.web_url:
            lines.append(f"🖥️ Local: {self.web_url}")
        text = "\n".join(lines)

        chat_id = cfg_chat_id or _discover_telegram_chat_id(bot_token)
        if chat_id:
            ok = _send_telegram_message(bot_token, chat_id, text)
            if ok:
                self.log_success("📱 Telegram notification sent with remote dashboard link")
            else:
                logger.warning("Telegram sendMessage failed — check bot/network connection")
            return ok

        self.log_warning(
            "Telegram chat_id not found yet — send /start to your Telegram bot to receive the link automatically"
        )

        def _watch_for_start():
            deadline = time.time() + 900.0
            while not self._tg_watch_stop.is_set() and time.time() < deadline:
                if self._tg_watch_stop.wait(5.0):
                    return
                cid = _discover_telegram_chat_id(bot_token)
                if cid:
                    if _send_telegram_message(bot_token, cid, text):
                        self.log_success("📱 Telegram linked & remote dashboard link sent!")
                    return

        self._tg_watch_stop.clear()
        self._tg_watch_thread = threading.Thread(target=_watch_for_start, daemon=True)
        self._tg_watch_thread.start()
        return False
