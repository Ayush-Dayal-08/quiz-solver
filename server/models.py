"""
═══════════════════════════════════════════════════════════════
  models.py — Pydantic Data Models for Server
  Defines task, client, API key, and status structures.
═══════════════════════════════════════════════════════════════
"""

import uuid
import secrets
from datetime import datetime
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field


class PoolTier(str, Enum):
    FREE = "free"
    VIP = "vip"
    PRIVATE = "private"
    GHOST = "ghost"


class PoolConfig(BaseModel):
    """Configuration for a single pool tier."""
    tier: PoolTier
    time_limit_minutes: int = 45
    cooldown_hours: float = 5.0  # Only used for Free tier
    max_concurrent: int = 1     # -1 means unlimited
    price_inr: int = 0          # Price in rupees (0 = free)
    insurance_price_inr: int = 20
    enabled: bool = True


class GlobalConfig(BaseModel):
    """Master configuration managed by admin."""
    pools: dict[str, PoolConfig] = Field(default_factory=lambda: {
        "free": PoolConfig(tier=PoolTier.FREE, time_limit_minutes=45, cooldown_hours=5.0, max_concurrent=1, price_inr=0),
        "vip": PoolConfig(tier=PoolTier.VIP, time_limit_minutes=60, cooldown_hours=0, max_concurrent=2, price_inr=40),
        "private": PoolConfig(tier=PoolTier.PRIVATE, time_limit_minutes=120, cooldown_hours=0, max_concurrent=-1, price_inr=100),
        "ghost": PoolConfig(tier=PoolTier.GHOST, time_limit_minutes=120, cooldown_hours=0, max_concurrent=-1, price_inr=299),
    })
    # Squad Pack
    squad_pack_size: int = 5
    squad_pack_discount_percent: int = 25  # 25% off
    # Surge pricing
    surge_enabled: bool = False
    surge_multiplier: float = 1.5
    surge_start_hour: int = 21  # 9 PM
    surge_end_hour: int = 24    # Midnight
    # Allowed email domain
    allowed_domain: str = "amityonline.com"


class UserAccount(BaseModel):
    """A registered user (Google-authenticated student)."""
    email: str
    name: str = ""
    picture_url: str = ""
    referral_code: str = Field(default_factory=lambda: secrets.token_urlsafe(6))
    referred_by: Optional[str] = None  # referral_code of referrer
    created_at: datetime = Field(default_factory=datetime.now)
    last_free_key_at: Optional[datetime] = None  # For 5-hour cooldown tracking
    # Referral milestones tracking
    referral_free_count: int = 0   # How many free keys the referred user generated
    referral_vip_count: int = 0    # How many VIP keys the referred user bought
    referral_private_count: int = 0  # How many Private keys the referred user bought
    # Rewards earned
    rewards_earned: list[str] = Field(default_factory=list)  # List of reward key IDs


class TaskStatus(str, Enum):
    PENDING = "pending"
    SENT = "sent"           # Sent to client
    RUNNING = "running"     # Client is executing
    PAUSED = "paused"       # Waiting for user action (e.g., assessment proceed)
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskMode(int, Enum):
    SEQUENTIAL = 1
    SELECTIVE = 2


class TaskCreate(BaseModel):
    """Request body when creating a new task from the dashboard."""
    course_code: str = Field(..., min_length=2, max_length=20)
    modules: list[int] = Field(..., min_length=1)
    mode: TaskMode = TaskMode.SEQUENTIAL
    include_assessment: bool = False
    api_key: Optional[str] = None  # Track which key initiated this


class Task(BaseModel):
    """Full task model with status tracking."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    course_code: str
    modules: list[int]
    mode: TaskMode
    include_assessment: bool = False
    api_key: Optional[str] = None  # Track which key owns this task
    status: TaskStatus = TaskStatus.PENDING
    created_at: datetime = Field(default_factory=datetime.now)
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    
    # Progress tracking
    current_module: Optional[int] = None
    current_item: Optional[str] = None
    progress_text: str = ""
    quizzes_attempted: int = 0
    quizzes_passed: int = 0
    quizzes_failed: int = 0
    errors: int = 0

    # Assessment permission
    assessment_waiting: bool = False


class APIKey(BaseModel):
    """API key for client authentication."""
    key: str = Field(default_factory=lambda: f"qsk_{secrets.token_hex(16)}")
    name: str = "default"
    tier: PoolTier = PoolTier.FREE
    owner_email: Optional[str] = None
    shareable: bool = False
    created_at: datetime = Field(default_factory=datetime.now)
    active: bool = True
    last_used: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    time_limit_minutes: int = 45  # Configurable per key


class ClientInfo(BaseModel):
    """Connected client information."""
    api_key: str
    api_key_name: str
    connected_at: datetime = Field(default_factory=datetime.now)
    last_heartbeat: datetime = Field(default_factory=datetime.now)
    ip_address: str = ""
    hostname: str = ""


class WSMessage(BaseModel):
    """WebSocket message format (bidirectional)."""
    type: str               # "command", "status", "heartbeat", "log", "assessment_response"
    data: dict = {}


class StatusUpdate(BaseModel):
    """Status update from client to server."""
    task_id: str
    status: TaskStatus
    current_module: Optional[int] = None
    current_item: Optional[str] = None
    progress_text: str = ""
    quizzes_attempted: int = 0
    quizzes_passed: int = 0
    quizzes_failed: int = 0
    errors: int = 0
    log_message: Optional[str] = None
