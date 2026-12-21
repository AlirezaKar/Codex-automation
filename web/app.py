from __future__ import annotations
import asyncio, json, logging, secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from fastapi import FastAPI, HTTPException, Request, Response, BackgroundTasks
from fastapi.responses import HTMLResponse, StreamingResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import select, desc
from database.connection import init_db, make_engine
from database.models import Project, Task, Execution, ExecutionEvent, UsageSnapshot, UsageWindowRecord, PromptTemplate, Workflow
from core.config_manager import ConfigManager
from core.app_server import CodexAppServer
from core.usage_monitor import UsageMonitor
from core.scheduler import Scheduler
from core.task_queue import TaskQueue
from core.project_manager import ProjectManager
from core.executor import CodexExecutor
from core.git_manager import GitManager
from core.instance_lock import InstanceLock
from core.exceptions import WorkflowError, StateConflict
from core.security import redact_secrets
from core.notifications import NotificationManager

log=logging.getLogger(__name__)
ROOT=Path(__file__).resolve().parents[1]
_LOCAL_ORIGINS={"http://localhost","http://127.0.0.1","http://[::1]"}
_LOCAL_HOSTS={"localhost","127.0.0.1","::1"}


def _normalize_origin(value):
    """Canonicalize a configured/browser origin; reject URL paths and credentials."""
    from urllib.parse import urlsplit
    if not isinstance(value,str) or not value.strip():return None
    try:parsed=urlsplit(value.strip())
    except ValueError:return None
    if parsed.scheme.lower() not in {"http","https"} or not parsed.hostname:return None
    if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment or parsed.path not in {"","/"}:return None
    try:port=parsed.port
    except ValueError:return None
    host=parsed.hostname.lower()
    if ":" in host:host=f"[{host}]"
    if port and not (parsed.scheme.lower()=="http" and port==80 or parsed.scheme.lower()=="https" and port==443):host+=f":{port}"
    return f"{parsed.scheme.lower()}://{host}"


def _origin_policy(configured_origins):
    """Return exact trusted origins and hostnames; remote origins must use HTTPS."""
    from urllib.parse import urlsplit
    origins=set(_LOCAL_ORIGINS)
    hosts=set(_LOCAL_HOSTS)
    if configured_origins is None:configured_origins=[]
    if not isinstance(configured_origins,list):raise ValueError("security.allowed_origins must be a list of exact origins")
    for value in configured_origins:
        normalized=_normalize_origin(value)
        if not normalized:raise ValueError(f"Invalid security.allowed_origins entry: {value!r}")
        parsed=urlsplit(normalized)
        hostname=(parsed.hostname or "").lower()
        if hostname not in _LOCAL_HOSTS and parsed.scheme!="https":
            raise ValueError("Non-local security.allowed_origins entries must use HTTPS")
        origins.add(normalized);hosts.add(hostname)
    return origins,hosts

class ProjectIn(BaseModel):
    id: str; name: str; path: str; base_branch: str="main"
class ProjectPatch(BaseModel):
    name: str|None=None; path: str|None=None; base_branch: str|None=None; enabled: bool|None=None; config: dict|None=None
class TaskIn(BaseModel):
    name: str; project_id: str; prompt: str; priority: str="normal"; execution_mode: str="on_reset"; options: dict=Field(default_factory=dict)
class TaskPatch(BaseModel):
    name: str|None=None; prompt: str|None=None; priority: str|None=None; execution_mode: str|None=None; options: dict|None=None
class PromptIn(BaseModel):
    name: str; content: str; category: str="general"
class WorkflowIn(BaseModel):
    id: str|None=None; name: str; project_id: str; description: str=""; steps: list[dict]; validation_commands: list[str]=Field(default_factory=list)
class SettingPatch(BaseModel):
    values: dict[str,Any]

class Services:
    def __init__(self, config_path="config.yaml", session_factory=None):
        from sqlalchemy.orm import sessionmaker
        self.config=ConfigManager(config_path)
        self.db_engine=None
        if session_factory is None:
            self.db_engine=make_engine(self.config.get("database.path","data/state.db"))
            session_factory=sessionmaker(bind=self.db_engine,expire_on_commit=False)
        self.session_factory=session_factory
        self.projects=ProjectManager(session_factory);self.queue=TaskQueue(session_factory)
        self.app_server=CodexAppServer(self.config.get("codex.executable","codex"),self.config.get("codex.request_timeout_seconds",30))
        self.notifications=NotificationManager(session_factory)
        self.monitor=UsageMonitor(self.app_server,session_factory,self.config.get("usage.polling_interval_seconds",300),self.config.get("usage.max_snapshot_age_seconds",360),on_event=self._usage_event)
        git=GitManager(self.config.get("git.worktree_directory","data/worktrees"),self.config.get("git.branch_prefix","codex/"))
        self.executor=CodexExecutor(session_factory,self.config.get("codex.executable","codex"),git,self.config.get("execution.timeout_minutes",120),self.config.get("execution.sandbox","workspace-write"),on_event=self._execution_event)
        self.scheduler=Scheduler(session_factory,self.monitor,self.executor,self.config.get("usage.polling_interval_seconds",300),self.config.get("scheduler.enabled",True),self.config.get("scheduler.minimum_secondary_remaining_percent",1))
        self.monitor_task=None;self.scheduler_task=None;self.server_ready=False
        self.instance_lock=InstanceLock()

    async def _usage_event(self,event,payload):
        if event=="usage.reset":
            message="The Codex short-term allowance has fully replenished. The scheduler will check the queue."
        elif event=="auth.expired":
            message="Codex ChatGPT authentication is missing or expired. Automatic runs are blocked until you sign in again."
        else:return
        try:await self.notifications.publish(event,message)
        except Exception as exc:log.warning("Notification storage failed: %s",type(exc).__name__)

    async def _execution_event(self,event,payload):
        task=payload.get("task_name") or payload.get("task_id") or "Task"
        details={"execution.started":"started", "execution.completed":"completed successfully", "execution.failed":"failed", "execution.interrupted":"was interrupted"}.get(event,event)
        message=f"{task} {details}."
        if event in {"execution.failed","execution.interrupted"} and payload.get("error"):
            message += " " + str(payload["error"])[:800]
        if event=="execution.completed" and payload.get("commit_hash"):
            message += f" Commit {payload['commit_hash'][:12]}."
        try:await self.notifications.publish(event,message)
        except Exception as exc:log.warning("Notification storage failed: %s",type(exc).__name__)

    async def startup(self):
        if not self.instance_lock.acquire():
            raise RuntimeError("Another Codex Workflow Manager instance is already running")
        bind=self.session_factory.kw.get("bind")
        init_db(bind)
        with self.session_factory() as session:
            runtime=self.config.all(session)
            self.scheduler.enabled=bool(runtime.get("scheduler",{}).get("enabled",self.scheduler.enabled))
            self.scheduler.minimum_secondary=float(runtime.get("scheduler",{}).get("minimum_secondary_remaining_percent",self.scheduler.minimum_secondary))
            self.monitor.interval_seconds=int(runtime.get("usage",{}).get("polling_interval_seconds",self.monitor.interval_seconds))
            self.monitor.max_age_seconds=int(runtime.get("usage",{}).get("max_snapshot_age_seconds",self.monitor.max_age_seconds))
            self.scheduler.poll_interval=self.monitor.interval_seconds
        try:
            await self.app_server.start();self.server_ready=True
        except Exception as exc:
            log.warning("Codex App Server unavailable; automatic scheduling remains safely blocked: %s",exc)
        self.monitor_task=asyncio.create_task(self.monitor.run())
        self.scheduler_task=asyncio.create_task(self.scheduler.run())

    async def shutdown(self):
        self.monitor.stop();self.scheduler.stop()
        for task in (self.monitor_task,self.scheduler_task):
            if task:
                task.cancel()
                try: await task
                except asyncio.CancelledError:pass
        await self.app_server.stop()
        self.instance_lock.release()


def create_app(services=None):
    services=services or Services()
    trusted_origins,trusted_hosts=_origin_policy(services.config.get("security.allowed_origins",[]))
    @asynccontextmanager
    async def lifespan(app):
        init_db(services.session_factory.kw.get("bind"))
        # Reconcile jobs left active by a hard process exit; never retry them.
        with services.session_factory() as session:
            recovered=set()
            for execution in session.scalars(select(Execution).where(Execution.status.in_(["RUNNING","QUEUED","VALIDATING","COMMITTING"]))):
                execution.status="INTERRUPTED";execution.ended_at=datetime.now(timezone.utc);execution.error="Application restarted; explicit manual retry required"
                task=session.get(Task,execution.task_id)
                if task and task.status not in {"CANCELLED","COMPLETED"}:task.status="INTERRUPTED"
                recovered.add(execution.task_id)
            # A crash can occur after the cycle/task claim and before an execution row exists.
            for task in session.scalars(select(Task).where(Task.status.in_(["QUEUED","RUNNING","VALIDATING","COMMITTING"]))):
                if task.id not in recovered:
                    task.status="INTERRUPTED"
            session.commit()
        await services.startup()
        try:yield
        finally:await services.shutdown()
    app=FastAPI(title="Codex Workflow Manager",version="0.1.0",lifespan=lifespan)
    app.state.services=services
    app.mount("/static",StaticFiles(directory=str(ROOT/"web/static")),name="static")
    templates=Jinja2Templates(directory=str(ROOT/"web/templates"))

    @app.middleware("http")
    async def csrf_local_guard(request:Request,call_next):
        if request.method in {"POST","PUT","PATCH","DELETE"}:
            origin=request.headers.get("origin")
            if origin:
                normalized=_normalize_origin(origin)
                if normalized not in trusted_origins:
                    return Response("Cross-origin request rejected",status_code=403)
                from urllib.parse import urlsplit
                origin_host=(urlsplit(normalized).hostname or "").lower()
                host_header=request.headers.get("host","")
                request_host=(urlsplit("//"+host_header).hostname or "").lower()
                # Tailscale Serve may pass through the tailnet Host or proxy to the
                # loopback backend Host. Accept loopback proxy Hosts, otherwise require
                # the complete HTTPS Host origin (including any non-default port) to match.
                if request_host and request_host not in _LOCAL_HOSTS:
                    if request_host not in trusted_hosts or _normalize_origin("https://"+host_header)!=normalized:
                        return Response("Origin mismatch",status_code=403)
                if origin_host not in trusted_hosts:
                    return Response("Origin mismatch",status_code=403)
            cookie=request.cookies.get("cwm_csrf")
            token=request.headers.get("x-csrf-token")
            if not cookie or not token or not secrets.compare_digest(cookie,token):
                return Response("CSRF token missing or invalid",status_code=403)
        if not request.cookies.get("cwm_csrf"):
            request.state.csrf_token=secrets.token_urlsafe(24)
        response=await call_next(request)
        if not request.cookies.get("cwm_csrf"):
            secure=request.headers.get("x-forwarded-proto",request.url.scheme)=="https"
            response.set_cookie("cwm_csrf",getattr(request.state,"csrf_token",secrets.token_urlsafe(24)),httponly=False,samesite="strict",secure=secure)
        return response

    def svc(request):return request.app.state.services
    def project_out(p):
        try: config=json.loads(p.config or "{}")
        except Exception:config={}
        return {"id":p.id,"name":p.name,"path":p.path,"base_branch":p.base_branch,"enabled":p.enabled,"config":config,"created_at":p.created_at}
    def task_out(t):
        try:opts=json.loads(t.options or "{}")
        except Exception:opts={}
        return {"id":t.id,"project_id":t.project_id,"name":t.name,"prompt":t.prompt,"priority":t.priority,"execution_mode":t.execution_mode,"status":t.status,"options":opts,"created_at":t.created_at,"updated_at":t.updated_at}
    def execution_out(e):return {"id":e.id,"task_id":e.task_id,"status":e.status,"started_at":e.started_at,"ended_at":e.ended_at,"exit_code":e.exit_code,"session_id":e.session_id,"error":e.error,"worktree":e.worktree,"commit_hash":e.commit_hash}
    def api_error(exc):
        if isinstance(exc,StateConflict):raise HTTPException(409,str(exc))
        if isinstance(exc,WorkflowError):raise HTTPException(400,str(exc))
        if isinstance(exc,ValueError):raise HTTPException(400,str(exc))
        if isinstance(exc,RuntimeError):raise HTTPException(409,str(exc))
        raise HTTPException(400,str(exc))

    @app.get("/health")
    @app.get("/api/v1/csrf")
    def csrf_token(request:Request):
        token=request.cookies.get("cwm_csrf") or getattr(request.state,"csrf_token",None)
        if not token:
            token=secrets.token_urlsafe(24)
        return {"token":token}

    @app.get("/api/v1/health")
    def health(request:Request):
        s=svc(request);return {"status":"ok","database":"ok","app_server":s.server_ready,"authenticated":bool(s.monitor.current and s.monitor.current.authenticated),"usage_fresh":s.monitor.fresh()}

    @app.get("/api/v1/usage")
    def usage(request:Request):
        s=svc(request);snap=s.monitor.current
        if not snap:return {"available":False,"authenticated":False,"valid":False,"windows":[],"message":"No successful usage poll yet"}
        return {"available":s.monitor.fresh(),"authenticated":snap.authenticated,"valid":snap.valid,"timestamp":snap.timestamp,"account_scope":snap.account_scope,"windows":[_window_dict(w) for w in snap.windows]}
    @app.post("/api/v1/usage/refresh")
    async def usage_refresh(request:Request):
        try:
            await svc(request).monitor.poll_once()
        except Exception as exc:raise HTTPException(503,redact_secrets(exc))
        return await usage(request)
    @app.get("/api/v1/usage/history")
    def usage_history(request:Request,limit:int=100):
        with svc(request).session_factory() as session:
            snaps=session.scalars(select(UsageSnapshot).order_by(desc(UsageSnapshot.timestamp)).limit(min(max(limit,1),500))).all()
            return [{"id":x.id,"timestamp":x.timestamp,"authenticated":x.authenticated,"valid":x.valid,"windows":[{"limit_id":w.limit_id,"used_percent":w.used_percent,"remaining_percent":w.remaining_percent,"resets_at":w.resets_at} for w in x.windows]} for x in snaps]

    @app.get("/api/v1/projects")
    def projects_list(request:Request):return [project_out(p) for p in svc(request).projects.list()]
    @app.post("/api/v1/projects",status_code=201)
    def projects_create(body:ProjectIn,request:Request):
        payload=body.model_dump()
        try:return project_out(svc(request).projects.register(project_id=payload.pop("id"),**payload))
        except Exception as exc:api_error(exc)
    @app.get("/api/v1/projects/{project_id}")
    def project_get(project_id:str,request:Request):
        p=svc(request).projects.get(project_id)
        if not p:raise HTTPException(404,"Project not found")
        return project_out(p)
    @app.patch("/api/v1/projects/{project_id}")
    def project_patch(project_id:str,body:ProjectPatch,request:Request):
        try:p=svc(request).projects.update(project_id,**body.model_dump(exclude_unset=True))
        except Exception as exc:api_error(exc)
        if not p:raise HTTPException(404,"Project not found")
        return project_out(p)
    @app.delete("/api/v1/projects/{project_id}")
    def project_delete(project_id:str,request:Request):
        try:ok=svc(request).projects.remove(project_id)
        except Exception as exc:api_error(exc)
        if not ok:raise HTTPException(404,"Project not found")
        return {"deleted":True}

    @app.get("/api/v1/tasks")
    def tasks_list(request:Request,status:str|None=None):return [task_out(t) for t in svc(request).queue.list(status)]
    @app.post("/api/v1/tasks",status_code=201)
    def tasks_create(body:TaskIn,request:Request,background:BackgroundTasks):
        if not svc(request).projects.get(body.project_id):raise HTTPException(404,"Project not found")
        try:t=svc(request).queue.create(**body.model_dump())
        except Exception as exc:api_error(exc)
        if body.execution_mode=="immediate":background.add_task(svc(request).scheduler.manual_run,t.id)
        return task_out(t)
    @app.patch("/api/v1/tasks/{task_id}")
    def task_patch(task_id:str,body:TaskPatch,request:Request):
        try:t=svc(request).queue.update_pending(task_id,**body.model_dump(exclude_unset=True))
        except Exception as exc:api_error(exc)
        if not t:raise HTTPException(404,"Task not found")
        return task_out(t)
    @app.post("/api/v1/tasks/{task_id}/run",status_code=202)
    async def task_run(task_id:str,request:Request,background:BackgroundTasks):
        s=svc(request)
        try:s.scheduler.manual_preflight(task_id)
        except Exception as exc:api_error(exc)
        background.add_task(s.scheduler.manual_run,task_id)
        return {"accepted":True,"task_id":task_id}
    @app.post("/api/v1/tasks/{task_id}/retry",status_code=202)
    async def task_retry(task_id:str,request:Request,background:BackgroundTasks):
        try:t=svc(request).queue.explicit_retry(task_id)
        except Exception as exc:api_error(exc)
        if not t:raise HTTPException(404,"Task not found")
        try:svc(request).scheduler.manual_preflight(task_id)
        except Exception as exc:api_error(exc)
        background.add_task(svc(request).scheduler.manual_run,task_id)
        return {"accepted":True,"task_id":task_id}
    @app.post("/api/v1/tasks/{task_id}/resume",status_code=501)
    async def task_resume(task_id:str,request:Request):
        if not svc(request).queue.get(task_id):raise HTTPException(404,"Task not found")
        raise HTTPException(501,"App Server session resume is not supported by this Codex CLI integration; use explicit retry for a fresh session")
    @app.post("/api/v1/tasks/{task_id}/cancel")
    async def task_cancel(task_id:str,request:Request):
        s=svc(request)
        with s.session_factory() as session:
            task=session.get(Task,task_id)
            if not task:raise HTTPException(404,"Task not found")
            ex=session.scalar(select(Execution).where(Execution.task_id==task_id,Execution.status.in_(["RUNNING","QUEUED","VALIDATING","COMMITTING"])).order_by(desc(Execution.started_at)))
            if task.status=="PENDING":task.status="CANCELLED";session.commit();return {"status":"CANCELLED"}
            if not ex:raise HTTPException(409,"Task is not running")
        try:await s.executor.cancel(ex.id)
        except Exception as exc:raise HTTPException(409,str(exc))
        return {"status":"cancelling"}

    @app.get("/api/v1/executions")
    def executions_list(request:Request,limit:int=100):
        with svc(request).session_factory() as session:
            rows=session.scalars(select(Execution).order_by(desc(Execution.started_at)).limit(min(max(limit,1),500))).all()
            return [execution_out(e) for e in rows]
    @app.get("/api/v1/executions/{execution_id}")
    def execution_get(execution_id:str,request:Request):
        with svc(request).session_factory() as session:
            e=session.get(Execution,execution_id)
            if not e:raise HTTPException(404,"Execution not found")
            return {**execution_out(e),"task":task_out(e.task),"events":[{"timestamp":ev.timestamp,"event_type":ev.event_type,"payload":_json(ev.payload)} for ev in e.events]}
    @app.get("/api/v1/executions/{execution_id}/events")
    async def execution_events(execution_id:str,request:Request,after:int=0):
        s=svc(request)
        with s.session_factory() as session:
            if not session.get(Execution,execution_id):raise HTTPException(404,"Execution not found")
        async def stream():
            last=max(0,after);idle=0
            while True:
                with s.session_factory() as session:
                    rows=[(ev.id,ev.event_type,ev.payload) for ev in session.scalars(select(ExecutionEvent).where(ExecutionEvent.execution_id==execution_id,ExecutionEvent.id>last).order_by(ExecutionEvent.id)).all()]
                    status=session.get(Execution,execution_id).status
                for event_id,event_type,payload in rows:
                    last=event_id
                    yield f"id: {event_id}\nevent: {event_type}\ndata: {payload}\n\n"
                if status not in {"QUEUED","RUNNING","VALIDATING","COMMITTING"} and not rows:break
                idle=0 if rows else idle+1
                if idle>=15:
                    idle=0;yield ": keep-alive\n\n"
                await asyncio.sleep(1)
        return StreamingResponse(stream(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})
    @app.get("/api/v1/executions/{execution_id}/diff")
    def execution_diff(execution_id:str,request:Request):
        with svc(request).session_factory() as session:
            e=session.get(Execution,execution_id)
            if not e:raise HTTPException(404,"Execution not found")
            path=e.worktree;commit_hash=e.commit_hash
        if not path:return {"diff":""}
        try:return {"diff":svc(request).executor.git.diff(path,commit_hash)}
        except Exception as exc:return {"diff":"","error":str(exc)}

    @app.get("/api/v1/scheduler/status")
    def scheduler_status(request:Request):return svc(request).scheduler.status()
    @app.post("/api/v1/scheduler/pause")
    def scheduler_pause(request:Request):
        s=svc(request);s.scheduler.pause()
        with s.session_factory() as session:s.config.update(session,{"scheduler.enabled":False})
        return s.scheduler.status()
    @app.post("/api/v1/scheduler/start")
    def scheduler_start(request:Request):
        s=svc(request);s.scheduler.start()
        with s.session_factory() as session:s.config.update(session,{"scheduler.enabled":True})
        return s.scheduler.status()

    @app.get("/api/v1/prompts")
    def prompts_list(request:Request):
        with svc(request).session_factory() as session:return [{"id":p.id,"name":p.name,"content":p.content,"category":p.category} for p in session.scalars(select(PromptTemplate).order_by(PromptTemplate.name)).all()]
    @app.post("/api/v1/prompts",status_code=201)
    def prompts_create(body:PromptIn,request:Request):
        import uuid
        with svc(request).session_factory() as session:
            p=PromptTemplate(id=str(uuid.uuid4()),**body.model_dump());session.add(p);session.commit()
            return {"id":p.id,"name":p.name,"content":p.content,"category":p.category}
    @app.get("/api/v1/workflows")
    def workflows_list(request:Request):
        with svc(request).session_factory() as session:
            rows=session.scalars(select(Workflow).order_by(Workflow.name)).all()
            return [{"id":w.id,"project_id":w.project_id,"name":w.name,"description":w.description,**_json(w.configuration)} for w in rows]
    @app.post("/api/v1/workflows",status_code=201)
    def workflows_create(body:WorkflowIn,request:Request):
        import uuid
        if not svc(request).projects.get(body.project_id):raise HTTPException(404,"Project not found")
        if not body.steps or any(not isinstance(step,dict) or not str(step.get("prompt","")).strip() for step in body.steps):
            raise HTTPException(400,"Each workflow step must include a non-empty prompt")
        workflow_id=body.id or str(uuid.uuid4())
        if len(workflow_id)>100:raise HTTPException(400,"Workflow ID is too long")
        configuration={"steps":[{"id":str(step.get("id") or f"step-{i+1}"),"name":str(step.get("name") or f"Step {i+1}"),"prompt":str(step["prompt"])} for i,step in enumerate(body.steps)],"validation_commands":body.validation_commands,"auto_commit":True,"auto_push":False}
        with svc(request).session_factory() as session:
            if session.get(Workflow,workflow_id):raise HTTPException(409,"Workflow ID already exists")
            row=Workflow(id=workflow_id,project_id=body.project_id,name=body.name.strip(),description=body.description,configuration=json.dumps(configuration));session.add(row);session.commit()
            return {"id":row.id,"project_id":row.project_id,"name":row.name,"description":row.description,**configuration}
    @app.post("/api/v1/workflows/{workflow_id}/enqueue",status_code=201)
    def workflow_enqueue(workflow_id:str,request:Request):
        with svc(request).session_factory() as session:
            workflow=session.get(Workflow,workflow_id)
            if not workflow:raise HTTPException(404,"Workflow not found")
            data=json.loads(workflow.configuration or "{}")
            project=session.get(Project,workflow.project_id)
            if not project or not project.enabled:raise HTTPException(409,"Workflow project is disabled or unavailable")
            prompt="Execute the following workflow sequentially. Complete each step in order, using the shared repository workspace. Stop if a step cannot be completed.\\n\\n"+"\\n\\n".join(f"## {step.get('name','Step')}\\n{step['prompt']}" for step in data["steps"])
            task=svc(request).queue.create(project_id=workflow.project_id,name=workflow.name,prompt=prompt,priority="normal",execution_mode="on_reset",options={"workflow_steps":data["steps"],"validation_commands":data.get("validation_commands",[]),"auto_commit":data.get("auto_commit",True),"auto_push":False,"use_worktree":True})
            return {"workflow_id":workflow.id,"task":task_out(task)}

    @app.get("/api/v1/notifications")
    def notifications_list(request:Request,limit:int=50,unread_only:bool=False):
        return svc(request).notifications.list(limit,unread_only)
    @app.post("/api/v1/notifications/{notification_id}/read")
    def notification_read(notification_id:int,request:Request):
        if not svc(request).notifications.mark_read(notification_id):raise HTTPException(404,"Notification not found")
        return {"read":True,"id":notification_id}

    @app.get("/api/v1/settings")
    def settings_get(request:Request):
        with svc(request).session_factory() as session:return svc(request).config.all(session)
    @app.patch("/api/v1/settings")
    def settings_patch(body:SettingPatch,request:Request):
        try:
            with svc(request).session_factory() as session: result=svc(request).config.update(session,body.values)
            s=svc(request)
            if "scheduler.enabled" in body.values:
                s.scheduler.start() if body.values["scheduler.enabled"] else s.scheduler.pause()
            if "scheduler.minimum_secondary_remaining_percent" in body.values:
                s.scheduler.minimum_secondary=float(body.values["scheduler.minimum_secondary_remaining_percent"])
            return result
        except Exception as exc:api_error(exc)

    @app.get("/",response_class=HTMLResponse)
    def dashboard(request:Request):
        s=svc(request)
        with s.session_factory() as session:
            projects=list(session.scalars(select(Project).order_by(Project.name)).all())
            tasks=list(session.scalars(select(Task).order_by(desc(Task.created_at)).limit(15)).all())
            for task in tasks:_=task.project
            counts={status:session.scalar(select(Task.id).where(Task.status==status).count()) if False else len(list(session.scalars(select(Task).where(Task.status==status)))) for status in ["PENDING","RUNNING","COMPLETED","FAILED","INTERRUPTED"]}
            executions=list(session.scalars(select(Execution).order_by(desc(Execution.started_at)).limit(8)).all())
        token=request.cookies.get("cwm_csrf","")
        return templates.TemplateResponse(request,"dashboard.html",{"request":request,"services":s,"projects":projects,"tasks":tasks,"counts":counts,"executions":executions,"csrf":token})
    @app.get("/projects",response_class=HTMLResponse)
    def projects_page(request:Request):
        s=svc(request);return templates.TemplateResponse(request,"projects.html",{"request":request,"projects":s.projects.list(),"csrf":request.cookies.get("cwm_csrf","")})
    @app.get("/tasks",response_class=HTMLResponse)
    def tasks_page(request:Request):
        s=svc(request);return templates.TemplateResponse(request,"tasks.html",{"request":request,"projects":s.projects.list(),"tasks":s.queue.list(),"csrf":request.cookies.get("cwm_csrf","")})
    @app.get("/workflows",response_class=HTMLResponse)
    def workflows_page(request:Request):
        s=svc(request)
        with s.session_factory() as session:
            rows=list(session.scalars(select(Workflow).order_by(Workflow.name)).all())
            for workflow in rows:_=workflow.project
        return templates.TemplateResponse(request,"workflows.html",{"request":request,"workflows":rows,"projects":s.projects.list()})
    @app.get("/executions/{execution_id}",response_class=HTMLResponse)
    def execution_page(execution_id:str,request:Request):
        with svc(request).session_factory() as session:
            execution=session.get(Execution,execution_id)
            if not execution:raise HTTPException(404,"Execution not found")
            task=execution.task
            _=task.project
            events=list(execution.events)
        return templates.TemplateResponse(request,"execution.html",{"request":request,"execution":execution,"task":task,"events":events,"last_event_id":events[-1].id if events else 0})
    @app.get("/history",response_class=HTMLResponse)
    def history_page(request:Request):
        with svc(request).session_factory() as session:
            rows=list(session.scalars(select(Execution).order_by(desc(Execution.started_at)).limit(100)).all())
            for execution in rows:
                if execution.task:_=execution.task.project
        return templates.TemplateResponse(request,"history.html",{"request":request,"executions":rows})
    @app.get("/notifications",response_class=HTMLResponse)
    def notifications_page(request:Request):
        notices=svc(request).notifications.list(limit=100)
        return templates.TemplateResponse(request,"notifications.html",{"request":request,"notifications":notices})
    @app.get("/settings",response_class=HTMLResponse)
    def settings_page(request:Request):
        with svc(request).session_factory() as session:data=svc(request).config.all(session)
        return templates.TemplateResponse(request,"settings.html",{"request":request,"settings":data,"scheduler":svc(request).scheduler.status(),"services":svc(request)})
    return app

def _window_dict(w):return {"limit_id":w.limit_id,"window_duration_minutes":w.window_duration_minutes,"used_percent":w.used_percent,"remaining_percent":w.remaining_percent,"resets_at":w.resets_at}
def _json(value):
    try:return json.loads(value)
    except Exception:return {"text":value}

app=create_app()
