"""
═══════════════════════════════════════════════════════════════
  task_manager.py — Task Queue & State Tracker
  Manages tasks created from the dashboard and sent to client.
═══════════════════════════════════════════════════════════════
"""

import logging
from datetime import datetime
from typing import Optional
from collections import deque

from .models import Task, TaskCreate, TaskStatus, StatusUpdate

logger = logging.getLogger("server")


class TaskManager:
    """In-memory task management with queue."""

    def __init__(self):
        self.tasks: dict[str, Task] = {}       # id → Task
        self.queue: deque[str] = deque()        # Task IDs waiting to be sent
        self.current_task_id: Optional[str] = None
        self.activity_log: deque[dict] = deque(maxlen=100)

    def create_task(self, req: TaskCreate) -> Task:
        """Create a new task and add to queue."""
        task = Task(
            course_code=req.course_code,
            modules=req.modules,
            mode=req.mode,
            include_assessment=req.include_assessment,
            api_key=req.api_key,
        )
        self.tasks[task.id] = task
        self.queue.append(task.id)

        self._log(f"Task {task.id} created: {task.course_code} modules={task.modules} mode={task.mode.name}")
        return task

    def get_next_task(self) -> Optional[Task]:
        """Get the next pending task from the queue."""
        while self.queue:
            task_id = self.queue.popleft()
            task = self.tasks.get(task_id)
            if task and task.status == TaskStatus.PENDING:
                task.status = TaskStatus.SENT
                self.current_task_id = task_id
                self._log(f"Task {task_id} sent to client")
                return task
        return None

    def update_status(self, update: StatusUpdate):
        """Apply a status update from the client."""
        task = self.tasks.get(update.task_id)
        if not task:
            logger.warning(f"Status update for unknown task: {update.task_id}")
            return

        task.status = update.status
        task.current_module = update.current_module or task.current_module
        task.current_item = update.current_item or task.current_item
        task.progress_text = update.progress_text or task.progress_text
        task.quizzes_attempted = update.quizzes_attempted
        task.quizzes_passed = update.quizzes_passed
        task.quizzes_failed = update.quizzes_failed
        task.errors = update.errors

        if update.status == TaskStatus.RUNNING and not task.started_at:
            task.started_at = datetime.now()
        elif update.status in (TaskStatus.COMPLETED, TaskStatus.FAILED):
            task.completed_at = datetime.now()
            self.current_task_id = None

        if update.log_message:
            self._log(f"[{update.task_id}] {update.log_message}")

    def set_assessment_waiting(self, task_id: str, waiting: bool):
        """Mark a task as waiting for assessment permission."""
        task = self.tasks.get(task_id)
        if task:
            task.assessment_waiting = waiting
            if waiting:
                task.status = TaskStatus.PAUSED
                self._log(f"Task {task_id}: Assessment waiting for permission")

    def cancel_task(self, task_id: str) -> bool:
        """Cancel a task."""
        task = self.tasks.get(task_id)
        if not task:
            return False
        if task.status in (TaskStatus.PENDING, TaskStatus.SENT, TaskStatus.RUNNING, TaskStatus.PAUSED):
            task.status = TaskStatus.CANCELLED
            task.completed_at = datetime.now()
            if task_id in self.queue:
                self.queue.remove(task_id)
            if self.current_task_id == task_id:
                self.current_task_id = None
            self._log(f"Task {task_id} cancelled")
            return True
        return False

    def get_task(self, task_id: str) -> Optional[Task]:
        """Get a task by ID."""
        return self.tasks.get(task_id)

    def get_all_tasks(self) -> list[Task]:
        """Get all tasks, newest first."""
        return sorted(self.tasks.values(), key=lambda t: t.created_at, reverse=True)

    def get_activity_log(self) -> list[dict]:
        """Get recent activity log entries."""
        return list(self.activity_log)

    def _log(self, message: str):
        """Add an entry to the activity log."""
        entry = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "message": message,
        }
        self.activity_log.append(entry)
        logger.info(message)
