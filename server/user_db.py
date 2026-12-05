import sqlite3
import threading
from typing import Optional, List, Tuple
from datetime import datetime, timedelta
from .models import UserAccount

class UserDB:
    """SQLite-based database for managing user accounts and referrals."""
    
    def __init__(self, db_path: str = "server/users.db"):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_db()
        
    def _init_db(self):
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute('''
                    CREATE TABLE IF NOT EXISTS users (
                        email TEXT PRIMARY KEY,
                        name TEXT,
                        picture_url TEXT,
                        referral_code TEXT UNIQUE,
                        referred_by TEXT,
                        created_at TIMESTAMP,
                        last_free_key_at TIMESTAMP,
                        referral_free_count INTEGER,
                        referral_vip_count INTEGER,
                        referral_private_count INTEGER,
                        rewards_earned TEXT
                    )
                ''')
                
    def _row_to_model(self, row: tuple) -> UserAccount:
        return UserAccount(
            email=row[0],
            name=row[1],
            picture_url=row[2],
            referral_code=row[3],
            referred_by=row[4],
            created_at=datetime.fromisoformat(row[5]) if row[5] else datetime.now(),
            last_free_key_at=datetime.fromisoformat(row[6]) if row[6] else None,
            referral_free_count=row[7],
            referral_vip_count=row[8],
            referral_private_count=row[9],
            rewards_earned=row[10].split(",") if row[10] else []
        )

    def create_or_get_user(self, email: str, name: str, picture_url: str, referred_by_code: Optional[str] = None) -> Tuple[UserAccount, bool]:
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.execute("SELECT * FROM users WHERE email = ?", (email,))
                row = cursor.fetchone()
                if row:
                    return self._row_to_model(row), False
                
                new_user = UserAccount(email=email, name=name, picture_url=picture_url)
                if referred_by_code:
                    ref_cursor = conn.execute("SELECT referral_code FROM users WHERE referral_code = ?", (referred_by_code,))
                    if ref_cursor.fetchone():
                        new_user.referred_by = referred_by_code
                        
                conn.execute('''
                    INSERT INTO users (
                        email, name, picture_url, referral_code, referred_by,
                        created_at, last_free_key_at, referral_free_count,
                        referral_vip_count, referral_private_count, rewards_earned
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (
                    new_user.email, new_user.name, new_user.picture_url, new_user.referral_code,
                    new_user.referred_by, new_user.created_at.isoformat(),
                    new_user.last_free_key_at.isoformat() if new_user.last_free_key_at else None,
                    new_user.referral_free_count, new_user.referral_vip_count,
                    new_user.referral_private_count, ",".join(new_user.rewards_earned)
                ))
                return new_user, True

    def get_user_by_referral_code(self, referral_code: str) -> Optional[UserAccount]:
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.execute("SELECT * FROM users WHERE referral_code = ?", (referral_code,))
                row = cursor.fetchone()
                return self._row_to_model(row) if row else None

    def get_user(self, email: str) -> Optional[UserAccount]:
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.execute("SELECT * FROM users WHERE email = ?", (email,))
                row = cursor.fetchone()
                return self._row_to_model(row) if row else None

    def update_last_free_key(self, email: str):
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "UPDATE users SET last_free_key_at = ? WHERE email = ?",
                    (datetime.now().isoformat(), email)
                )

    def can_generate_free_key(self, email: str, cooldown_hours: float) -> Tuple[bool, float]:
        user = self.get_user(email)
        if not user or not user.last_free_key_at:
            return True, 0.0
            
        cooldown_delta = timedelta(hours=cooldown_hours)
        next_available = user.last_free_key_at + cooldown_delta
        now = datetime.now()
        
        if now >= next_available:
            return True, 0.0
            
        remaining_hours = (next_available - now).total_seconds() / 3600
        return False, remaining_hours

    def get_referrer(self, email: str) -> Optional[UserAccount]:
        user = self.get_user(email)
        if not user or not user.referred_by:
            return None
            
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.execute("SELECT * FROM users WHERE referral_code = ?", (user.referred_by,))
                row = cursor.fetchone()
                return self._row_to_model(row) if row else None

    def increment_referral_count(self, referrer_email: str, tier: str):
        col_map = {
            "free": "referral_free_count",
            "vip": "referral_vip_count",
            "private": "referral_private_count"
        }
        col_name = col_map.get(tier)
        if not col_name:
            return
            
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    f"UPDATE users SET {col_name} = {col_name} + 1 WHERE email = ?",
                    (referrer_email,)
                )

    def add_reward(self, email: str, key_id: str):
        user = self.get_user(email)
        if not user:
            return
            
        rewards = user.rewards_earned
        if key_id not in rewards:
            rewards.append(key_id)
            with self._lock:
                with sqlite3.connect(self.db_path) as conn:
                    conn.execute(
                        "UPDATE users SET rewards_earned = ? WHERE email = ?",
                        (",".join(rewards), email)
                    )

    def get_all_users(self) -> List[UserAccount]:
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.execute("SELECT * FROM users")
                return [self._row_to_model(row) for row in cursor.fetchall()]
                
    def get_user_count(self) -> int:
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.execute("SELECT COUNT(*) FROM users")
                return cursor.fetchone()[0]

    def get_referral_stats(self, email: str) -> dict:
        user = self.get_user(email)
        if not user:
            return {"total_referrals": 0, "rewards_earned": 0}
            
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.execute("SELECT COUNT(*) FROM users WHERE referred_by = ?", (user.referral_code,))
                total_referrals = cursor.fetchone()[0]
                
        return {
            "total_referrals": total_referrals,
            "rewards_earned": len(user.rewards_earned)
        }
