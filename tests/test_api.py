from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from database.connection import Base
from database.models import Execution, Task
from web.app import Services, create_app

def test_dashboard_and_project_task_api(db,tmp_path):
    # Services accepts its own test SQLite session factory; no Codex binary is required to render UI.
    config=tmp_path/'config.yaml'
    config.write_text('codex:\n  executable: codex-not-installed\nusage:\n  polling_interval_seconds: 3600\n  max_snapshot_age_seconds: 3600\nscheduler:\n  enabled: false\n')
    services=Services(str(config),db)
    app=create_app(services)
    with TestClient(app) as client:
        home=client.get('/')
        assert home.status_code==200 and 'Codex usage' in home.text
        assert client.get('/workflows').status_code==200
        assert client.get('/settings').status_code==200
        assert client.get('/history').status_code==200
        token_response=client.get('/api/v1/csrf')
        assert token_response.status_code==200 and token_response.json()['token']==client.cookies.get('cwm_csrf')
        csrf=client.cookies.get('cwm_csrf')
        root=tmp_path/'repo';root.mkdir();(root/'.git').mkdir()
        headers={'X-CSRF-Token':csrf}
        project=client.post('/api/v1/projects',json={'id':'demo','name':'Demo','path':str(root),'base_branch':'main'},headers=headers)
        assert project.status_code==201,project.text
        task=client.post('/api/v1/tasks',json={'name':'Demo task','project_id':'demo','prompt':'Implement a thing','priority':'high'},headers=headers)
        assert task.status_code==201,task.text
        assert task.json()['status']=='PENDING'
        assert client.get('/api/v1/tasks').json()[0]['id']==task.json()['id']
        assert 'Demo' in client.get('/projects').text
        assert 'Demo task' in client.get('/tasks').text
        with db() as session:
            session.add(Execution(id='exec-demo',task_id=task.json()['id'],status='COMPLETED'));session.commit()
        assert 'Demo task' in client.get('/history').text
        detail=client.get('/executions/exec-demo')
        assert detail.status_code==200 and 'Demo task' in detail.text

def test_mutation_requires_csrf(db,tmp_path):
    config=tmp_path/'config.yaml';config.write_text('scheduler:\n  enabled: false\n')
    with TestClient(create_app(Services(str(config),db))) as client:
        response=client.post('/api/v1/scheduler/pause')
        assert response.status_code==403

def test_tailscale_origin_allows_csrf_protected_mutations(db,tmp_path):
    origin='https://cwm.example-tailnet.ts.net'
    config=tmp_path/'config.yaml'
    config.write_text('security:\n  allowed_origins:\n    - '+origin+'\nscheduler:\n  enabled: false\n')
    with TestClient(create_app(Services(str(config),db)),base_url=origin) as client:
        csrf=client.get('/api/v1/csrf').json()['token']
        allowed=client.post('/api/v1/scheduler/pause',headers={'Origin':origin,'X-CSRF-Token':csrf})
        assert allowed.status_code==200,allowed.text
        denied=client.post('/api/v1/scheduler/start',headers={'Origin':'https://attacker.example','X-CSRF-Token':csrf})
        assert denied.status_code==403
        # A reverse proxy may send the request to the loopback backend Host.
        proxied=client.post('/api/v1/scheduler/start',headers={'Host':'127.0.0.1:8765','Origin':origin,'X-CSRF-Token':csrf})
        assert proxied.status_code==200,proxied.text
        mismatched_host=client.post('/api/v1/scheduler/pause',headers={'Host':'cwm.example-tailnet.ts.net:8443','Origin':origin,'X-CSRF-Token':csrf})
        assert mismatched_host.status_code==403

def test_remote_allowed_origins_require_https(db,tmp_path):
    config=tmp_path/'config.yaml'
    config.write_text('security:\n  allowed_origins:\n    - http://cwm.example-tailnet.ts.net\n')
    try:create_app(Services(str(config),db))
    except ValueError as exc:assert 'HTTPS' in str(exc)
    else:raise AssertionError('Insecure remote origin should be rejected')

def test_workflow_enqueue_persists_sequential_steps(db,tmp_path):
    config=tmp_path/'config.yaml';config.write_text('codex:\n  executable: codex-missing\nusage:\n  polling_interval_seconds: 3600\nscheduler:\n  enabled: false\n')
    with TestClient(create_app(Services(str(config),db))) as client:
        cookie=client.get('/workflows').cookies.get('cwm_csrf') or client.cookies.get('cwm_csrf')
        root=tmp_path/'repo';root.mkdir();(root/'.git').mkdir()
        csrf={'X-CSRF-Token':cookie}
        r=client.post('/api/v1/projects',headers=csrf,json={'id':'demo','name':'Demo','path':str(root)})
        assert r.status_code==201
        wf=client.post('/api/v1/workflows',headers=csrf,json={'name':'Backend flow','project_id':'demo','steps':[{'name':'Build','prompt':'Implement feature'},{'name':'Test','prompt':'Run tests'}]})
        assert wf.status_code==201,wf.text
        queued=client.post(f"/api/v1/workflows/{wf.json()['id']}/enqueue",headers=csrf)
        assert queued.status_code==201,queued.text
        task=queued.json()['task']
        assert task['execution_mode']=='on_reset'
        assert [s['name'] for s in task['options']['workflow_steps']]==['Build','Test']
