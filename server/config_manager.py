import json
import threading
from pathlib import Path
from typing import Any
from .models import GlobalConfig, PoolTier

class ConfigManager:
    """Manages the global configuration for the Quiz Solver server."""
    
    def __init__(self, config_path: str = "server/pool_config.json"):
        self.config_path = Path(config_path)
        self._lock = threading.Lock()
        self.config = self._load()

    def _load(self) -> GlobalConfig:
        if not self.config_path.exists():
            default_config = GlobalConfig()
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            self.config_path.write_text(default_config.model_dump_json(indent=4))
            return default_config
        try:
            return GlobalConfig.model_validate_json(self.config_path.read_text())
        except Exception:
            return GlobalConfig()

    def get_config(self) -> GlobalConfig:
        """Returns the current configuration."""
        with self._lock:
            return self.config

    def update_pool(self, tier: str, **kwargs: Any) -> None:
        """Updates a specific pool tier's configuration."""
        with self._lock:
            if tier in self.config.pools:
                for k, v in kwargs.items():
                    if hasattr(self.config.pools[tier], k):
                        setattr(self.config.pools[tier], k, v)
                self.save()

    def update_surge(self, enabled: bool, multiplier: float, start: int, end: int) -> None:
        """Updates surge pricing configuration."""
        with self._lock:
            self.config.surge_enabled = enabled
            self.config.surge_multiplier = multiplier
            self.config.surge_start_hour = start
            self.config.surge_end_hour = end
            self.save()

    def save(self) -> None:
        """Saves the current configuration to disk."""
        self.config_path.write_text(self.config.model_dump_json(indent=4))

    def reload(self) -> None:
        """Reloads the configuration from disk."""
        with self._lock:
            self.config = self._load()
