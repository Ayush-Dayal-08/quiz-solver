"""
═══════════════════════════════════════════════════════════════
  auth.py — API Key Management & Client Lock
  Handles key creation, validation, and one-client-at-a-time lock.
═══════════════════════════════════════════════════════════════
"""

import json
import logging
import hmac
import hashlib
import secrets
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional

from .models import APIKey, ClientInfo, PoolTier

logger = logging.getLogger("server")

KEYS_FILE = Path(__file__).parent / "api_keys.json"
HEARTBEAT_TIMEOUT = 60  # seconds — if no heartbeat, free the slot

# Server secret for signing — generated once at startup, lives in memory only
SERVER_SECRET = secrets.token_hex(32)


class AuthManager:
    """Manages API keys and enforces one-client-at-a-time lock."""

    def __init__(self):
        self.api_keys: dict[str, APIKey] = {}
        self.connected_client: Optional[ClientInfo] = None
        self._active_ws = None  # WebSocket reference
        self._session_token: Optional[str] = None
        self._session_secret: Optional[str] = None  # shared secret for HMAC
        self._current_challenge: Optional[str] = None  # pending challenge nonce
        self._challenge_failures: int = 0
        self._load_keys()

    # ─── Key Management ─────────────────────────────────────

    def create_key(self, name: str = "default", tier: PoolTier = PoolTier.FREE, owner_email: Optional[str] = None, shareable: bool = False, time_limit_minutes: int = 45) -> APIKey:
        """Create a new API key."""
        key = APIKey(name=name, tier=tier, owner_email=owner_email, shareable=shareable, time_limit_minutes=time_limit_minutes)
        self.api_keys[key.key] = key
        self._save_keys()
        logger.info(f"Created API key '{name}': {key.key[:12]}...")
        return key

    def revoke_key(self, key: str) -> bool:
        """Revoke (deactivate) an API key."""
        if key in self.api_keys:
            self.api_keys[key].active = False
            self._save_keys()
            logger.info(f"Revoked API key: {key[:12]}...")
            return True
        return False

    def delete_key(self, key: str) -> bool:
        """Delete an API key entirely."""
        if key in self.api_keys:
            del self.api_keys[key]
            self._save_keys()
            return True
        return False

    def list_keys(self) -> list[dict]:
        """List all API keys (masked)."""
        return [
            {
                "key": k.key[:8] + "..." + k.key[-4:],
                "full_key": k.key,
                "name": k.name,
                "tier": k.tier.value,
                "owner_email": k.owner_email,
                "shareable": k.shareable,
                "active": k.active,
                "created_at": k.created_at.isoformat(),
                "last_used": k.last_used.isoformat() if k.last_used else None,
                "expires_at": k.expires_at.isoformat() if getattr(k, "expires_at", None) else None,
                "time_limit_minutes": getattr(k, "time_limit_minutes", 45),
            }
            for k in self.api_keys.values()
        ]

    def validate_key(self, key: str) -> bool:
        """Check if an API key is valid and active, enforcing 45-min expiry."""
        if key in self.api_keys and self.api_keys[key].active:
            now = datetime.now()
            
            # If expired, kill it
            if self.api_keys[key].expires_at and now >= self.api_keys[key].expires_at:
                logger.warning(f"API Key {key[:8]} expired (45 min limit reached). Revoking.")
                self.revoke_key(key)
                return False

            # First use — start the timer (or if we lost the timer due to an old version restart)
            if self.api_keys[key].last_used is None or self.api_keys[key].expires_at is None:
                limit = getattr(self.api_keys[key], "time_limit_minutes", 45)
                # If it was used before, try to estimate from last_used, else just start now
                start_time = self.api_keys[key].last_used if self.api_keys[key].last_used else now
                self.api_keys[key].expires_at = start_time + timedelta(minutes=limit)
                
                # If we retroactively calculated it and it's already expired, kill it now
                if now >= self.api_keys[key].expires_at:
                    logger.warning(f"API Key {key[:8]} retroactively expired. Revoking.")
                    self.revoke_key(key)
                    return False
                    
                logger.info(f"API Key {key[:8]} timer started. Expires at {self.api_keys[key].expires_at}.")

            self.api_keys[key].last_used = now
            self._save_keys()
            return True
        return False

    def get_key_name(self, key: str) -> str:
        """Get the name associated with an API key."""
        if key in self.api_keys:
            return self.api_keys[key].name
        return "unknown"

    # ─── Client Lock (One at a time) ────────────────────────

    def try_connect(self, api_key: str, ip: str = "", hostname: str = "") -> tuple[bool, str, Optional[str]]:
        """
        Try to register a client connection.
        Returns (success, message, session_token).
        """
        if not self.validate_key(api_key):
            return False, "Invalid or revoked API key", None

        # Check if another client is connected
        if self.connected_client:
            # Check heartbeat timeout
            elapsed = (datetime.now() - self.connected_client.last_heartbeat).total_seconds()
            if elapsed < HEARTBEAT_TIMEOUT:
                return False, (
                    f"Another client is already connected "
                    f"('{self.connected_client.api_key_name}' from {self.connected_client.ip_address}). "
                    f"Only one client at a time is allowed."
                ), None
            else:
                # Stale connection — free it
                logger.warning(
                    f"Stale client '{self.connected_client.api_key_name}' "
                    f"timed out (no heartbeat for {elapsed:.0f}s) — freeing slot"
                )
                self.disconnect()

        # Register new client
        self.connected_client = ClientInfo(
            api_key=api_key,
            api_key_name=self.get_key_name(api_key),
            ip_address=ip,
            hostname=hostname,
        )
        
        # Generate session credentials
        self._session_token = secrets.token_hex(16)
        self._session_secret = hmac.new(
            api_key.encode(), SERVER_SECRET.encode(), hashlib.sha256
        ).hexdigest()
        self._current_challenge = None
        self._challenge_failures = 0

        logger.info(f"Client connected: '{self.connected_client.api_key_name}' from {ip}")
        return True, "Connected successfully", self._session_token

    def heartbeat(self):
        """Update the client's last heartbeat timestamp."""
        if self.connected_client:
            self.connected_client.last_heartbeat = datetime.now()

    def generate_challenge(self) -> Optional[str]:
        """Generate a new challenge nonce for heartbeat verification."""
        self._current_challenge = secrets.token_hex(16)
        return self._current_challenge

    def verify_challenge_response(self, response: str) -> bool:
        """
        Verify the client's HMAC response to our challenge.
        Returns True if valid.
        """
        if not self._current_challenge or not self._session_secret:
            return True  # No pending challenge
        
        expected = hmac.new(
            self._session_secret.encode(),
            self._current_challenge.encode(),
            hashlib.sha256
        ).hexdigest()
        
        valid = hmac.compare_digest(expected, response)
        if not valid:
            self._challenge_failures += 1
            logger.warning(f"Challenge-response FAILED (attempt {self._challenge_failures})")
            if self._challenge_failures >= 3:
                logger.error("Too many challenge failures — disconnecting client")
                self.disconnect()
        else:
            self._challenge_failures = 0
        
        self._current_challenge = None  # Used up
        return valid

    def validate_session(self, token: str) -> bool:
        """Validate a session token."""
        return self._session_token is not None and hmac.compare_digest(self._session_token, token)

    def get_server_identity(self) -> dict:
        """Return signed server identity for client verification."""
        import time
        timestamp = str(int(time.time()))
        server_id = "quiz-solver-official-v1"
        message = f"{server_id}:{timestamp}"
        signature = hmac.new(
            SERVER_SECRET.encode(), message.encode(), hashlib.sha256
        ).hexdigest()
        return {
            "server_id": server_id,
            "timestamp": timestamp,
            "signature": signature,
            "version": "1.0.0"
        }

    def revoke_current_client_key(self):
        """Revokes the API key for the currently connected client."""
        if self.connected_client:
            logger.info(f"Task completed! Killing API Key: {self.connected_client.api_key_name}")
            self.revoke_key(self.connected_client.api_key)
            self.disconnect()

    def disconnect(self):
        """Disconnect the current client."""
        if self.connected_client:
            logger.info(f"Client disconnected: '{self.connected_client.api_key_name}'")
        self.connected_client = None
        self._active_ws = None
        self._session_token = None
        self._session_secret = None
        self._current_challenge = None
        self._challenge_failures = 0

    def is_client_connected(self) -> bool:
        """Check if a client is currently connected."""
        if not self.connected_client:
            return False
        # We rely on the WebSocketDisconnect exception in app.py to handle actual disconnects.
        return True

    # ─── Persistence ────────────────────────────────────────

    def _save_keys(self):
        """Save API keys to disk."""
        data = {
            k: {
                "key": v.key,
                "name": v.name,
                "tier": v.tier.value,
                "owner_email": v.owner_email,
                "shareable": v.shareable,
                "active": v.active,
                "created_at": v.created_at.isoformat(),
                "last_used": v.last_used.isoformat() if v.last_used else None,
                "time_limit_minutes": v.time_limit_minutes,
            }
            for k, v in self.api_keys.items()
        }
        KEYS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def _load_keys(self):
        """Load API keys from disk."""
        if not KEYS_FILE.exists():
            # Create a default key on first run
            self.create_key("admin", tier=PoolTier.VIP)
            return

        try:
            data = json.loads(KEYS_FILE.read_text(encoding="utf-8"))
            for k, v in data.items():
                key_obj = APIKey(
                    key=v["key"],
                    name=v["name"],
                    tier=PoolTier(v.get("tier", PoolTier.FREE.value)),
                    owner_email=v.get("owner_email"),
                    shareable=v.get("shareable", False),
                    active=v.get("active", True),
                    created_at=datetime.fromisoformat(v["created_at"]),
                    last_used=datetime.fromisoformat(v["last_used"]) if v.get("last_used") else None,
                    time_limit_minutes=v.get("time_limit_minutes", 45),
                )
                if v.get("expires_at"):
                    key_obj.expires_at = datetime.fromisoformat(v["expires_at"])
                self.api_keys[k] = key_obj
            logger.info(f"Loaded {len(self.api_keys)} API key(s)")
        except Exception as e:
            logger.error(f"Failed to load API keys: {e}")
            if not self.api_keys:
                self.create_key("admin", tier=PoolTier.VIP)
