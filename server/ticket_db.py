import json
import logging
import uuid
from pathlib import Path
from typing import List, Dict, Any
from datetime import datetime

logger = logging.getLogger("server")

class TicketDB:
    def __init__(self, data_dir: str = "data"):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "tickets.json"
        
        self.tickets: List[Dict[str, Any]] = []
        self._load()

    def _load(self):
        if self.db_path.exists():
            try:
                with open(self.db_path, "r", encoding="utf-8") as f:
                    self.tickets = json.load(f)
            except Exception as e:
                logger.error(f"Failed to load tickets: {e}")
                self.tickets = []

    def _save(self):
        with open(self.db_path, "w", encoding="utf-8") as f:
            json.dump(self.tickets, f, indent=4)

    def create_ticket(self, email: str, message: str) -> Dict:
        ticket = {
            "ticket_id": f"tkt_{uuid.uuid4().hex[:8]}",
            "email": email,
            "message": message,
            "status": "OPEN",
            "admin_reply": None,
            "created_at": datetime.now().isoformat(),
            "solved_at": None
        }
        self.tickets.append(ticket)
        self._save()
        return ticket

    def get_user_tickets(self, email: str) -> List[Dict]:
        return [t for t in self.tickets if t["email"] == email]

    def get_all_tickets(self) -> List[Dict]:
        return self.tickets

    def solve_ticket(self, ticket_id: str, reply: str) -> bool:
        for t in self.tickets:
            if t["ticket_id"] == ticket_id:
                t["status"] = "SOLVED"
                t["admin_reply"] = reply
                t["solved_at"] = datetime.now().isoformat()
                self._save()
                return True
        return False
