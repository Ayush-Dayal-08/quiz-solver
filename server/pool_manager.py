import asyncio
from typing import Dict, Tuple
from .models import PoolTier
from .config_manager import ConfigManager

class PoolManager:
    """Manages concurrency slots and queues for each pool tier."""
    
    def __init__(self, config_manager: ConfigManager):
        self.config_manager = config_manager
        self.active_connections: Dict[str, set] = {tier.value: set() for tier in PoolTier}
        self.queues: Dict[str, list] = {tier.value: [] for tier in PoolTier}
        self.lock = asyncio.Lock()

    async def try_acquire_slot(self, tier: PoolTier, api_key: str) -> Tuple[bool, int]:
        """
        Attempts to acquire a concurrency slot for the given key in the given tier.
        Returns (True, 0) if acquired, (False, queue_position) if full.
        """
        tier_val = tier.value
        config = self.config_manager.get_config().pools.get(tier_val)
        if not config:
            return False, 0
            
        async with self.lock:
            # If already active, return True
            if api_key in self.active_connections[tier_val]:
                return True, 0

            max_concurrent = config.max_concurrent
            
            # Check capacity
            if max_concurrent == -1 or len(self.active_connections[tier_val]) < max_concurrent:
                self.active_connections[tier_val].add(api_key)
                if api_key in self.queues[tier_val]:
                    self.queues[tier_val].remove(api_key)
                return True, 0
            
            # Enqueue if not already in queue
            if api_key not in self.queues[tier_val]:
                self.queues[tier_val].append(api_key)
            
            queue_position = self.queues[tier_val].index(api_key) + 1
            return False, queue_position

    async def release_slot(self, tier: PoolTier, api_key: str):
        """Releases a concurrency slot."""
        tier_val = tier.value
        async with self.lock:
            if api_key in self.active_connections[tier_val]:
                self.active_connections[tier_val].remove(api_key)
            if api_key in self.queues[tier_val]:
                self.queues[tier_val].remove(api_key)

    async def get_pool_status(self) -> dict:
        """Returns the current status of all pools for admin monitoring."""
        config = self.config_manager.get_config()
        status = {}
        async with self.lock:
            for tier in PoolTier:
                t = tier.value
                pool_conf = config.pools.get(t)
                cap = pool_conf.max_concurrent if pool_conf else 0
                status[t] = {
                    "active": len(self.active_connections[t]),
                    "capacity": cap,
                    "queue": len(self.queues[t])
                }
        return status

    async def get_active_count(self, tier: PoolTier) -> int:
        """Returns the number of active connections in a tier."""
        async with self.lock:
            return len(self.active_connections[tier.value])

    async def get_queue_count(self, tier: PoolTier) -> int:
        """Returns the number of queued connections in a tier."""
        async with self.lock:
            return len(self.queues[tier.value])
