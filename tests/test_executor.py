import asyncio, json, subprocess
from pathlib import Path
from sqlalchemy import select
from database.models import Project, Task, Execution
from core.executor import CodexExecutor
from core.task_queue import TaskQueue
from core.git_manager import GitManager

def git(path,*args):return subprocess.run(['git','-C',str(path),*args],check=True,capture_output=True,text=True)

class FakeWriter:
    def write(self,data):self.data=data
    async def drain(self):pass
    def close(self):pass

class FakeProcess:
    _pid=9001
    def __init__(self,output):
        self.pid=FakeProcess._pid;FakeProcess._pid+=1
        self.stdin=FakeWriter();self.stdout=asyncio.StreamReader();self.returncode=None
        self.stdout.feed_data((json.dumps(output)+'\n').encode());self.stdout.feed_eof()
    async def wait(self):self.returncode=0;return 0
    def terminate(self):self.returncode=-15
    def kill(self):self.returncode=-9


def repository(tmp_path,db):
    repo=tmp_path/'repo';repo.mkdir();git(repo,'init','-b','main');git(repo,'config','user.name','Test');git(repo,'config','user.email','test@example.invalid')
    (repo/'base.txt').write_text('base\n');git(repo,'add','base.txt');git(repo,'commit','-m','initial')
    with db() as session:session.add(Project(id='demo',name='Demo',path=str(repo),base_branch='main',config='{}'));session.commit()
    return repo

def test_executor_runs_jsonl_and_commits(monkeypatch,db,tmp_path):
    repo=repository(tmp_path,db);task=TaskQueue(db).create('demo','Implement feature','Add a feature',options={'use_worktree':True,'auto_commit':True})
    async def fake_spawn(*args,**kwargs):
        proc=FakeProcess({'type':'thread.started','thread_id':'session-123'})
        # Simulate agent output without requiring a live Codex binary.
        worktree=Path(kwargs['cwd']);(worktree/'feature.txt').write_text('generated\n')
        return proc
    monkeypatch.setattr(asyncio,'create_subprocess_exec',fake_spawn)
    executor=CodexExecutor(db,'fake-codex',GitManager(tmp_path/'worktrees'),default_timeout=2)
    result=asyncio.run(executor.execute_task(task.id))
    assert result['status']=='COMPLETED' and result['commit_hash']
    assert not (repo/'feature.txt').exists()
    with db() as session:
        saved=session.scalar(select(Execution).where(Execution.task_id==task.id))
        assert saved.session_id=='session-123'
        assert session.get(Task,task.id).status=='COMPLETED'

def test_validation_failure_fails_without_commit(monkeypatch,db,tmp_path):
    repository(tmp_path,db)
    with db() as session:
        project=session.get(Project,'demo');project.config=json.dumps({'validation':{'commands':["python -c 'raise SystemExit(1)'" ]}});session.commit()
    task=TaskQueue(db).create('demo','Fail validation','Add a feature',options={'use_worktree':True})
    async def fake_spawn(*args,**kwargs):
        proc=FakeProcess({'type':'thread.started','thread_id':'session-456'})
        (Path(kwargs['cwd'])/'feature.txt').write_text('not committed\n')
        return proc
    monkeypatch.setattr(asyncio,'create_subprocess_exec',fake_spawn)
    result=asyncio.run(CodexExecutor(db,'fake',GitManager(tmp_path/'worktrees'),default_timeout=2).execute_task(task.id))
    assert result['status']=='FAILED'
    assert 'Validation failed' in result['error']
    with db() as session:
        saved=session.scalar(select(Execution).where(Execution.task_id==task.id))
        assert saved.commit_hash is None
        assert session.get(Task,task.id).status=='FAILED'
