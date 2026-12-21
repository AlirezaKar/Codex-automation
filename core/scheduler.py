from __future__ import annotations
import asyncio, logging
from datetime import timezone
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from database.models import Task, Project, Execution, ResetCycle
from core.task_queue import ACTIVE, PRIORITY

log=logging.getLogger(__name__)

class Scheduler:
    def __init__(self,session_factory,usage_monitor,executor,poll_interval=300,enabled=True,minimum_secondary=1):
        self.session_factory=session_factory;self.usage=usage_monitor;self.executor=executor
        self.poll_interval=poll_interval;self.enabled=enabled;self.minimum_secondary=minimum_secondary
        self._stop=asyncio.Event();self._lock=asyncio.Lock();self.last_decision="waiting for fresh usage data";self.last_run=None

    async def check_once(self):
        snap=self.usage.current
        if not self.enabled:self.last_decision="scheduler paused";return None
        if not snap or not self.usage.fresh() or not snap.valid or not snap.authenticated:
            self.last_decision="blocked: usage data is unavailable, stale, invalid, or unauthenticated";return None
        windows=snap.windows
        if not windows:self.last_decision="blocked: no usage windows";return None
        short=min(windows,key=lambda w:w.window_duration_minutes or 10**9)
        if short.remaining_percent != 100:
            self.last_decision="waiting: short-term allowance is not fully replenished";return None
        if any(w is not short and w.remaining_percent < self.minimum_secondary for w in windows):
            self.last_decision="blocked: another applicable allowance is exhausted";return None
        # A timestamp-backed server reset boundary is required to identify a cycle safely.
        if not short.resets_at:
            self.last_decision="blocked: server did not provide a reliable reset boundary";return None
        scope=snap.account_scope
        if not scope or scope == "unknown-account":
            self.last_decision="blocked: account identity is unavailable; reset cycles cannot be safely scoped";return None
        cycle=short.resets_at.astimezone(timezone.utc).isoformat()
        async with self._lock:
            task_id=self._claim(scope,short.limit_id,cycle)
            if not task_id:
                self.last_decision="waiting: no eligible task, active task, or this reset cycle was already claimed";return None
            self.last_decision=f"claimed task {task_id} for reset cycle"
            self.last_run=await self.executor.execute_task(task_id)
            return self.last_run

    def manual_preflight(self,task_id):
        snap=self.usage.current
        if not snap or not self.usage.fresh() or not snap.valid or not snap.authenticated:
            raise RuntimeError("Manual execution requires fresh, valid ChatGPT-authenticated usage data")
        if not snap.windows or any(w.remaining_percent < self.minimum_secondary for w in snap.windows):
            raise RuntimeError("Execution is blocked because an applicable allowance is exhausted")
        with self.session_factory() as session:
            if session.scalar(select(Execution.id).where(Execution.status.in_(list(ACTIVE))).limit(1)):
                raise RuntimeError("Another task is already running")
            task=session.get(Task,task_id)
            if not task:raise RuntimeError("Task not found")
            if task.status not in {"PENDING","FAILED","INTERRUPTED"}:raise RuntimeError(f"Task is {task.status.lower()}")
            project=session.get(Project,task.project_id)
            if not project or not project.enabled:raise RuntimeError("Project is unavailable or disabled")
        return True

    async def manual_run(self, task_id):
        self.manual_preflight(task_id)
        async with self._lock:
            with self.session_factory() as session:
                active=session.scalar(select(Execution.id).where(Execution.status.in_(list(ACTIVE))).limit(1))
                if active: raise RuntimeError("Another task is already running")
                task=session.get(Task,task_id)
                if not task: raise RuntimeError("Task not found")
                if task.status not in {"PENDING","FAILED","INTERRUPTED"}: raise RuntimeError(f"Task is {task.status.lower()}")
                project=session.get(Project,task.project_id)
                if not project or not project.enabled: raise RuntimeError("Project is unavailable or disabled")
                task.status="QUEUED";session.commit()
            self.last_run=await self.executor.execute_task(task_id)
            return self.last_run

    def _claim(self,scope,window_id,cycle):
        with self.session_factory() as session:
            try:
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                active=session.scalar(select(Execution.id).where(Execution.status.in_(list(ACTIVE))).limit(1))
                if active:return None
                # Avoid two independently active executions even if execution status is stale.
                task=session.scalar(select(Task).where(Task.status.in_(list(ACTIVE))).limit(1))
                if task:return None
                if session.scalar(select(ResetCycle.id).where(ResetCycle.account_scope==scope,ResetCycle.window_id==window_id,ResetCycle.cycle_key==cycle)):
                    return None
                candidates=list(session.scalars(select(Task).where(Task.status=="PENDING",Task.execution_mode=="on_reset")).all())
                candidates=[t for t in candidates if (p:=session.get(Project,t.project_id)) and p.enabled]
                if not candidates:return None
                chosen=min(candidates,key=lambda t:(PRIORITY.get(t.priority,9),t.created_at))
                session.add(ResetCycle(account_scope=scope,window_id=window_id,cycle_key=cycle,task_id=chosen.id))
                chosen.status="QUEUED"
                session.commit()
                return chosen.id
            except IntegrityError:
                session.rollback();return None

    async def run(self):
        self._stop.clear()
        while not self._stop.is_set():
            try: await self.check_once()
            except Exception: log.exception("Scheduler check failed")
            try: await asyncio.wait_for(self._stop.wait(),self.poll_interval)
            except asyncio.TimeoutError:pass
    def stop(self):self._stop.set()
    def pause(self):self.enabled=False
    def start(self):self.enabled=True
    def status(self):return {"enabled":self.enabled,"poll_interval_seconds":self.poll_interval,"last_decision":self.last_decision,"last_run":self.last_run}
