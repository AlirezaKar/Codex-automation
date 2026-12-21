from __future__ import annotations
import json, uuid
from datetime import datetime, timezone
from sqlalchemy import select
from database.models import Task, Execution
from core.exceptions import StateConflict

PRIORITY = {"critical": 0, "high": 1, "normal": 2, "low": 3}
ACTIVE = {"QUEUED", "RUNNING", "VALIDATING", "COMMITTING"}

class TaskQueue:
    def __init__(self, session_factory):
        self.session_factory = session_factory

    def create(self, project_id, name, prompt, priority="normal", execution_mode="on_reset", options=None):
        if priority not in PRIORITY:
            raise ValueError("priority must be low, normal, high, or critical")
        if execution_mode not in {"on_reset", "manual", "immediate"}:
            raise ValueError("execution_mode must be on_reset, immediate, or manual")
        if not name.strip() or not prompt.strip():
            raise ValueError("Task name and prompt are required")
        task = Task(id=str(uuid.uuid4()), project_id=project_id, name=name.strip(), prompt=prompt,
                    priority=priority, execution_mode=execution_mode,
                    status="PENDING" if execution_mode != "immediate" else "PENDING",
                    options=json.dumps(_safe_options(options or {})))
        with self.session_factory() as session:
            session.add(task); session.commit(); session.refresh(task)
            return task

    def list(self, status=None):
        with self.session_factory() as session:
            query = select(Task).order_by(Task.created_at.desc())
            if status: query = query.where(Task.status == status.upper())
            tasks=list(session.scalars(query).all())
            for task in tasks:_=task.project
            return tasks

    def get(self, task_id):
        with self.session_factory() as session:
            return session.get(Task, task_id)

    def update_pending(self, task_id, **values):
        with self.session_factory() as session:
            task = session.get(Task, task_id)
            if not task: return None
            if task.status != "PENDING": raise StateConflict("Only pending tasks can be edited")
            if values.get("priority") is not None and values["priority"] not in PRIORITY:
                raise ValueError("priority must be low, normal, high, or critical")
            if values.get("execution_mode") is not None and values["execution_mode"] not in {"on_reset", "manual", "immediate"}:
                raise ValueError("execution_mode must be on_reset, immediate, or manual")
            if values.get("name") is not None and not values["name"].strip():raise ValueError("Task name is required")
            if values.get("prompt") is not None and not values["prompt"].strip():raise ValueError("Task prompt is required")
            for key in ("name", "prompt", "priority", "execution_mode"):
                if key in values and values[key] is not None: setattr(task, key, values[key])
            if values.get("options") is not None: task.options = json.dumps(_safe_options(values["options"]))
            task.updated_at = datetime.now(timezone.utc); session.commit(); session.refresh(task)
            return task

    def cancel(self, task_id):
        with self.session_factory() as session:
            task = session.get(Task, task_id)
            if not task: return None
            if task.status not in {"PENDING", "RUNNING"}: raise StateConflict("This task cannot be cancelled")
            task.status = "CANCELLED"; task.updated_at = datetime.now(timezone.utc); session.commit()
            return task

    def explicit_retry(self, task_id):
        with self.session_factory() as session:
            task = session.get(Task, task_id)
            if not task: return None
            if task.status not in {"FAILED", "INTERRUPTED", "CANCELLED"}: raise StateConflict("Only failed, interrupted, or cancelled tasks can be retried")
            task.status = "PENDING"; task.updated_at = datetime.now(timezone.utc); session.commit(); return task

    def next_pending(self, session, modes=("on_reset", "immediate")):
        tasks = list(session.scalars(select(Task).where(Task.status == "PENDING", Task.execution_mode.in_(modes))).all())
        return min(tasks, key=lambda t: (PRIORITY.get(t.priority, 9), t.created_at)) if tasks else None

def _safe_options(options):
    safe = dict(options)
    safe["auto_push"] = False
    safe["auto_resume"] = False
    return safe
