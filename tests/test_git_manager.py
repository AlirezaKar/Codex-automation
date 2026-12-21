import subprocess
import pytest
from types import SimpleNamespace
from core.exceptions import WorkflowError
from core.git_manager import GitManager

def git(path,*args):return subprocess.run(['git','-C',str(path),*args],check=True,capture_output=True,text=True)
def test_worktree_preserves_checkout_and_commits_success(tmp_path):
    repo=tmp_path/'repo';repo.mkdir()
    git(repo,'init','-b','main');git(repo,'config','user.name','Test');git(repo,'config','user.email','test@example.invalid')
    (repo/'tracked.txt').write_text('base\n');git(repo,'add','tracked.txt');git(repo,'commit','-m','initial')
    (repo/'local-uncommitted.txt').write_text('keep me')
    project=SimpleNamespace(id='project',path=str(repo),base_branch='main')
    task=SimpleNamespace(id='12345678-1234',name='Add feature')
    manager=GitManager(tmp_path/'worktrees','codex/')
    tree,branch=manager.create_worktree(project,task)
    (tree/'feature.txt').write_text('created by agent\n')
    git(tree,'add','feature.txt')  # Codex may stage its own edits.
    commit=manager.validate_and_commit(tree,[],task.id,'Project')
    assert commit and branch.startswith('codex/')
    assert not (repo/'feature.txt').exists()
    assert (repo/'local-uncommitted.txt').read_text()=='keep me'
    assert git(tree,'status','--porcelain').stdout==''
    assert 'created by agent' in manager.diff(tree,commit)

def test_sensitive_files_are_not_staged(tmp_path):
    worktree=tmp_path/'tree';worktree.mkdir()
    subprocess.run(['git','init',str(worktree)],check=True,capture_output=True)
    git(worktree,'config','user.name','Test');git(worktree,'config','user.email','test@example.invalid')
    (worktree/'.env').write_text('TOKEN=secret')
    manager=GitManager(tmp_path/'worktrees')
    assert manager.validate_and_commit(worktree,[],"task-id","Project") is None
    assert git(worktree,'status','--porcelain').stdout.strip().startswith('?? .env')
    git(worktree,'add','.env')
    with pytest.raises(WorkflowError,match='Sensitive files'):
        manager.validate_and_commit(worktree,[],"task-id","Project")
    assert not git(worktree,'diff','--cached','--name-only').stdout
