import asyncio
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from core.scheduler import Scheduler
from core.usage_monitor import UsageSnapshotData, UsageWindow
from core.task_queue import TaskQueue
from database.models import Project, Task, Execution

class Monitor:
    def __init__(self,remaining=100,secondary=80,boundary=True):
        now=datetime.now(timezone.utc)
        self.current=UsageSnapshotData(now,[UsageWindow('codex:primary',300,100-remaining,remaining,now+timedelta(hours=1) if boundary else None),UsageWindow('codex:secondary',10080,100-secondary,secondary,now+timedelta(days=3))],True,True,{},'acct')
    def fresh(self):return True
class Executor:
    def __init__(self,db):self.db=db;self.calls=[]
    async def execute_task(self,task_id):
        self.calls.append(task_id)
        with self.db() as s:
            task=s.get(Task,task_id);task.status='COMPLETED';s.commit()
        return {'status':'COMPLETED','task_id':task_id}

def setup(db,tmp_path):
    root=tmp_path/'repo';root.mkdir();(root/'.git').mkdir()
    with db() as s:s.add(Project(id='p',name='P',path=str(root)));s.commit()
    return TaskQueue(db)

def test_99_percent_does_not_trigger(db,tmp_path):
    q=setup(db,tmp_path);task=q.create('p','t','prompt')
    exe=Executor(db);scheduler=Scheduler(db,Monitor(99),exe)
    assert asyncio.run(scheduler.check_once()) is None
    assert not exe.calls
    assert q.get(task.id).status=='PENDING'

def test_full_reset_runs_once_and_priority_wins(db,tmp_path):
    q=setup(db,tmp_path);normal=q.create('p','normal','prompt');high=q.create('p','high','prompt',priority='high')
    monitor=Monitor(100);exe=Executor(db);scheduler=Scheduler(db,monitor,exe)
    result=asyncio.run(scheduler.check_once())
    assert result['task_id']==high.id
    assert exe.calls==[high.id]
    assert asyncio.run(scheduler.check_once()) is None
    assert exe.calls==[high.id]
    assert q.get(normal.id).status=='PENDING'

def test_exhausted_secondary_blocks(db,tmp_path):
    setup(db,tmp_path).create('p','t','prompt')
    exe=Executor(db);scheduler=Scheduler(db,Monitor(100,0),exe)
    assert asyncio.run(scheduler.check_once()) is None
    assert not exe.calls

def test_missing_reset_identity_blocks_automatic_run(db,tmp_path):
    setup(db,tmp_path).create('p','t','prompt')
    exe=Executor(db);scheduler=Scheduler(db,Monitor(100,boundary=False),exe)
    assert asyncio.run(scheduler.check_once()) is None
    assert not exe.calls
