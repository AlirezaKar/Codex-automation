from __future__ import annotations
import asyncio, json, logging, os, re, shlex, signal, subprocess, uuid
from datetime import datetime, timezone
from pathlib import Path
from sqlalchemy import select
from database.models import Task, Project, Execution, ExecutionEvent
from core.git_manager import GitManager
from core.exceptions import WorkflowError, StateConflict
from core.security import redact_secrets

log=logging.getLogger(__name__)

class CodexExecutor:
    def __init__(self, session_factory, executable="codex", git_manager=None, default_timeout=120, sandbox="workspace-write", on_event=None):
        self.session_factory=session_factory; self.executable=executable
        self.git=git_manager or GitManager(); self.default_timeout=default_timeout; self.sandbox=sandbox
        self.on_event=on_event
        self._processes={}; self._running={}; self._cancelled=set()

    async def execute_task(self, task_id: str):
        with self.session_factory() as session:
            task=session.get(Task,task_id)
            if not task: raise WorkflowError("Task not found")
            if task.status not in {"PENDING","QUEUED"}: raise StateConflict(f"Task is {task.status.lower()}")
            project=session.get(Project,task.project_id)
            if not project or not project.enabled: raise WorkflowError("Project is unavailable or disabled")
            execution=Execution(id=str(uuid.uuid4()),task_id=task.id,status="RUNNING")
            task.status="RUNNING"; session.add(execution); session.commit()
            execution_id=execution.id
            snapshot={"task_id":task.id,"name":task.name,"prompt":task.prompt,"options":json.loads(task.options or "{}"),"project_id":project.id,"project_name":project.name,"project_path":project.path,"base_branch":project.base_branch,"project_config":json.loads(project.config or "{}")}
        runner=asyncio.current_task(); self._running[execution_id]=runner
        try:
            options=snapshot["options"]
            config=snapshot["project_config"]
            if options.get("use_worktree",True):
                worktree,branch=await asyncio.to_thread(self.git.create_worktree,_simple_project(snapshot),_simple_task(snapshot))
            else:
                # Never execute directly in a registered checkout containing user modifications.
                status=await asyncio.to_thread(self.git.inspect,snapshot["project_path"])
                if status["dirty"]: raise WorkflowError("Direct execution is blocked because the project has uncommitted changes; enable isolated worktrees")
                raise WorkflowError("Direct execution is disabled; use an isolated worktree")
            self._update_execution(execution_id,worktree=str(worktree))
            await self._event(execution_id,"execution.started",{"task_id":snapshot["task_id"],"task_name":snapshot["name"],"worktree":str(worktree),"branch":branch})
            timeout=int(options.get("timeout_minutes") or config.get("timeout_minutes") or self.default_timeout)*60
            command=[self.executable,"-a","never","exec","--json","--sandbox",str(config.get("sandbox",self.sandbox))]
            if options.get("model"): command.extend(["--model",str(options["model"])])
            if options.get("reasoning_effort"): command.extend(["-c",f"model_reasoning_effort={options['reasoning_effort']}"])
            command.append("-")
            session_id=None; out_tail=[]; rate_limited=False
            steps=options.get("workflow_steps") or [{"name":"Codex task","prompt":snapshot["prompt"]}]
            if not isinstance(steps,list) or not steps: raise WorkflowError("Workflow has no valid steps")
            deadline=asyncio.get_running_loop().time()+timeout
            for step_index,step in enumerate(steps,1):
                step_name=str(step.get("name") or f"Step {step_index}")
                step_prompt=str(step.get("prompt") or "")
                if not step_prompt.strip(): raise WorkflowError(f"Workflow step {step_name} has an empty prompt")
                await self._event(execution_id,"workflow.step.started",{"step":step_index,"name":step_name,"total":len(steps)})
                process_options={"creationflags":subprocess.CREATE_NEW_PROCESS_GROUP} if os.name=="nt" else {"start_new_session":True}
                proc=await asyncio.create_subprocess_exec(*command,cwd=str(worktree),stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.STDOUT,**process_options)
                self._processes[execution_id]=proc
                proc.stdin.write(step_prompt.encode()); await proc.stdin.drain(); proc.stdin.close()
                async def consume(current_proc):
                    nonlocal session_id, rate_limited
                    while line:=await current_proc.stdout.readline():
                        text=line.decode(errors="replace").rstrip()
                        if not text: continue
                        if re.search(r"rate.?limit|usage.?limit|too many requests",text,re.I):rate_limited=True
                        out_tail.append(text)
                        if len(out_tail)>30: out_tail.pop(0)
                        try:
                            event=json.loads(text)
                            session_id=session_id or event.get("thread_id") or event.get("session_id")
                            await self._event(execution_id,event.get("type","codex.output"),event)
                            if event.get("type") in {"item.completed","item.updated"}:
                                item=event.get("item",{})
                                if item.get("type") in {"agent_message","command_execution"}:
                                    await self._event(execution_id,"output",{"step":step_index,"text":item.get("text") or item.get("aggregated_output") or ""})
                        except json.JSONDecodeError:
                            await self._event(execution_id,"output",{"step":step_index,"text":text})
                reader=asyncio.create_task(consume(proc))
                remaining=deadline-asyncio.get_running_loop().time()
                try:
                    if remaining<=0: raise asyncio.TimeoutError
                    await asyncio.wait_for(proc.wait(),timeout=remaining)
                except asyncio.TimeoutError:
                    await self._terminate(proc);raise WorkflowError(f"Codex timed out after {timeout//60} minutes")
                await reader
                self._update_execution(execution_id,exit_code=proc.returncode,session_id=session_id)
                if execution_id in self._cancelled: raise _Interrupted("Execution cancelled by user")
                if rate_limited:raise _Interrupted("Codex reported a rate limit; manual intervention is required")
                if proc.returncode != 0:
                    message="\n".join(out_tail)[-5000:]
                    raise WorkflowError(f"Codex step {step_name} exited with code {proc.returncode}:\n{message}")
                await self._event(execution_id,"workflow.step.completed",{"step":step_index,"name":step_name})
            self._set_task(execution_id,"VALIDATING")
            await self._event(execution_id,"validation.started",{})
            commands=options.get("validation_commands") or (config.get("validation",{}).get("commands",[]) if isinstance(config.get("validation",{}),dict) else [])
            commit_hash=await asyncio.to_thread(self.git.validate_and_commit,worktree,commands,snapshot["task_id"],snapshot["project_name"],bool(options.get("auto_commit",True)))
            if commit_hash:
                self._set_task(execution_id,"COMMITTING")
            self._finish(execution_id,"COMPLETED",exit_code=0,commit_hash=commit_hash)
            await self._event(execution_id,"execution.completed",{"task_id":snapshot["task_id"],"task_name":snapshot["name"],"commit_hash":commit_hash,"worktree":str(worktree)})
            return {"execution_id":execution_id,"status":"COMPLETED","commit_hash":commit_hash,"worktree":str(worktree)}
        except _Interrupted as exc:
            self._finish(execution_id,"INTERRUPTED",error=str(exc)); await self._event(execution_id,"execution.interrupted",{"task_id":snapshot["task_id"],"task_name":snapshot["name"],"error":str(exc)})
            return {"execution_id":execution_id,"status":"INTERRUPTED","error":str(exc)}
        except Exception as exc:
            log.error("Execution failed %s: %s",execution_id,redact_secrets(exc))
            safe_error=redact_secrets(exc)
            self._finish(execution_id,"FAILED",error=safe_error); await self._event(execution_id,"execution.failed",{"task_id":snapshot["task_id"],"task_name":snapshot["name"],"error":safe_error})
            return {"execution_id":execution_id,"status":"FAILED","error":safe_error}
        finally:
            self._processes.pop(execution_id,None); self._running.pop(execution_id,None); self._cancelled.discard(execution_id)

    async def execute(self, task, project):
        return await self.execute_task(task.id)

    async def resume(self, execution_id, prompt):
        raise WorkflowError("Manual session resume is not supported by this installed integration; use explicit retry to start a fresh Codex session")

    async def cancel(self, execution_id):
        proc=self._processes.get(execution_id)
        if not proc: raise WorkflowError("Execution is not running")
        self._cancelled.add(execution_id); await self._terminate(proc)

    async def get_status(self, execution_id):
        with self.session_factory() as session:
            execution=session.get(Execution,execution_id)
            if not execution: return None
            return {"id":execution.id,"status":execution.status,"exit_code":execution.exit_code,"session_id":execution.session_id}

    async def _terminate(self,proc):
        if proc.returncode is not None:return
        if os.name=="nt":
            killer=await asyncio.create_subprocess_exec("taskkill","/PID",str(proc.pid),"/T","/F",stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
            await killer.wait()
        else:
            try:os.killpg(proc.pid,signal.SIGTERM)
            except ProcessLookupError:return
        try:await asyncio.wait_for(proc.wait(),3)
        except asyncio.TimeoutError:
            if os.name=="nt":proc.kill()
            else:
                try:os.killpg(proc.pid,signal.SIGKILL)
                except ProcessLookupError:pass
            await proc.wait()

    def _update_execution(self,eid,**values):
        with self.session_factory() as session:
            row=session.get(Execution,eid)
            if row:
                for k,v in values.items():setattr(row,k,v)
                session.commit()
    def _set_task(self,eid,status):
        with self.session_factory() as session:
            execution=session.get(Execution,eid); task=session.get(Task,execution.task_id)
            execution.status=status; task.status=status; session.commit()
    def _finish(self,eid,status,error=None,exit_code=None,commit_hash=None):
        with self.session_factory() as session:
            execution=session.get(Execution,eid); task=session.get(Task,execution.task_id)
            execution.status=status; execution.ended_at=datetime.now(timezone.utc)
            if error:execution.error=redact_secrets(error)
            if exit_code is not None:execution.exit_code=exit_code
            if commit_hash:execution.commit_hash=commit_hash
            task.status=status; session.commit()
    async def _event(self,eid,kind,payload):
        # Event names are used in the SSE header; restrict them against header injection.
        kind=re.sub(r"[^A-Za-z0-9_.-]","_",str(kind))[:100] or "event"
        text=redact_secrets(json.dumps(payload,default=str))
        with self.session_factory() as session:
            session.add(ExecutionEvent(execution_id=eid,event_type=kind,payload=text));session.commit()
        if self.on_event and kind in {"execution.started","execution.completed","execution.failed","execution.interrupted"}:
            try:
                result=self.on_event(kind,payload)
                if asyncio.iscoroutine(result):await result
            except Exception as exc:
                log.warning("Could not record notification for %s: %s",kind,type(exc).__name__)

class _Interrupted(Exception):pass

def _simple_project(data):
    from types import SimpleNamespace
    return SimpleNamespace(id=data["project_id"],path=data["project_path"],base_branch=data["base_branch"])
def _simple_task(data):
    from types import SimpleNamespace
    return SimpleNamespace(id=data["task_id"],name=data["name"])
