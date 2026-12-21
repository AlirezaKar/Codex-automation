from core.task_queue import TaskQueue
from database.models import Project, Task
from datetime import datetime, timezone, timedelta

def test_queue_priorities_and_manual_mode(db,tmp_path):
    from pathlib import Path
    root=tmp_path/'repo';root.mkdir();(root/'.git').mkdir()
    with db() as s:s.add(Project(id='p',name='P',path=str(root),base_branch='main'));s.commit()
    q=TaskQueue(db)
    normal=q.create('p','normal','do normal',priority='normal')
    critical=q.create('p','critical','do critical',priority='critical')
    manual=q.create('p','manual','wait for me',execution_mode='manual')
    with db() as s:
        chosen=q.next_pending(s)
        assert chosen.id==critical.id
        assert manual.id not in [t.id for t in s.query(Task).filter(Task.execution_mode=='on_reset')]

def test_explicit_retry_only(db,tmp_path):
    from database.models import Project
    root=tmp_path/'repo';root.mkdir();(root/'.git').mkdir()
    with db() as s:s.add(Project(id='p',name='P',path=str(root)));s.commit()
    q=TaskQueue(db);task=q.create('p','task','prompt')
    with db() as s:s.get(Task,task.id).status='FAILED';s.commit()
    assert q.explicit_retry(task.id).status=='PENDING'
