"""
src_os/web_dashboard.py — Legacy compatibility alias.

shortcut: thin re-export wrapper pointing to unified `web.bridge.DashboardBridge`;
remove once all external callers import `web.bridge` directly.
"""

from web.bridge import DashboardBridge as WebMirrorDashboard

__all__ = ["WebMirrorDashboard"]
