import json
import logging
from pathlib import Path
from typing import List, Dict, Any
from datetime import datetime

logger = logging.getLogger("server")

class PaymentDB:
    def __init__(self, data_dir: str = "data"):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "payments.json"
        
        self.payments: List[Dict[str, Any]] = []
        self._load()

    def _load(self):
        if self.db_path.exists():
            try:
                with open(self.db_path, "r", encoding="utf-8") as f:
                    self.payments = json.load(f)
            except Exception as e:
                logger.error(f"Failed to load payments: {e}")
                self.payments = []

    def _save(self):
        with open(self.db_path, "w", encoding="utf-8") as f:
            json.dump(self.payments, f, indent=4)

    def record_payment(self, payment_id: str, order_id: str, email: str, tier: str, amount: int):
        payment = {
            "payment_id": payment_id,
            "order_id": order_id,
            "email": email,
            "tier": tier,
            "amount": amount,
            "timestamp": datetime.now().isoformat(),
            "status": "success"
        }
        self.payments.append(payment)
        self._save()
        return payment

    def get_user_payments(self, email: str) -> List[Dict]:
        return [p for p in self.payments if p["email"] == email]

    def get_all_payments(self) -> List[Dict]:
        return self.payments
