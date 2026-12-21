from __future__ import annotations
import re, shlex, subprocess
from pathlib import Path
from core.exceptions import WorkflowError

SENSITIVE = re.compile(r"(^|/)(\.env(?:\..*)?|\.npmrc|\.pypirc|\.netrc|\.aws/credentials|.*\.(pem|key|p12|pfx|secret)|id_(rsa|ed25519|ecdsa|dsa)|credentials(?:\..*)?|secrets?\.(ya?ml|json))$", re.I)

class GitManager:
    def __init__(self, worktree_root="data/worktrees", branch_prefix="codex/"):
        self.worktree_root=Path(worktree_root).resolve(); self.branch_prefix=branch_prefix
        self._disabled_hooks=self.worktree_root/".empty-hooks"

    def _git(self, repo, *args, check=True):
        result=subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
        if check and result.returncode:
            raise WorkflowError(result.stderr.strip() or "Git command failed")
        return result

    def inspect(self, path):
        root=Path(path).expanduser().resolve()
        if not root.is_dir() or self._git(root,"rev-parse","--show-toplevel",check=False).returncode: raise WorkflowError("Not a Git repository")
        branch=self._git(root,"branch","--show-current").stdout.strip()
        status=self._git(root,"status","--short").stdout.splitlines()
        return {"branch":branch,"dirty":bool(status),"status":status,"root":str(root)}

    def create_worktree(self, project, task):
        root=Path(project.path).resolve()
        self.inspect(root)
        base=project.base_branch or "main"
        self._git(root,"rev-parse","--verify",f"refs/heads/{base}")
        identity=self._git(root,"var","GIT_AUTHOR_IDENT",check=False)
        if identity.returncode: raise WorkflowError("Configure Git user.name and user.email before running tasks")
        slug=re.sub(r"[^a-z0-9]+","-",task.name.lower()).strip("-")[:40] or "task"
        branch=f"{self.branch_prefix}{task.id[:8]}-{slug}"
        worktree=self.worktree_root/project.id/task.id
        worktree.parent.mkdir(parents=True,exist_ok=True)
        if worktree.exists(): raise WorkflowError("Task worktree already exists; explicit recovery is required")
        result=self._git(root,"worktree","add","-b",branch,str(worktree),base,check=False)
        if result.returncode: raise WorkflowError(result.stderr.strip())
        return worktree,branch

    def validate_and_commit(self, worktree, commands, task_id, project_name, auto_commit=True):
        worktree=Path(worktree)
        for command in commands or []:
            if not isinstance(command,str) or not command.strip(): continue
            argv=shlex.split(command, posix=True)
            # No shell expansion. User-specified commands execute only in the isolated worktree.
            result=subprocess.run(argv,cwd=worktree,capture_output=True,text=True,timeout=3600)
            if result.returncode:
                output=(result.stdout + "\n" + result.stderr)[-6000:]
                raise WorkflowError(f"Validation failed ({command}):\n{output}")
        self._git(worktree,"diff","--check")
        head=self._git(worktree,"rev-parse","--verify","HEAD",check=False)
        tracked=self._git(worktree,"diff","HEAD","--name-only").stdout if head.returncode==0 else ""
        untracked=self._git(worktree,"ls-files","--others","--exclude-standard").stdout
        changed=list(dict.fromkeys(p for p in (tracked+untracked).splitlines() if p))
        staged_initial=self._git(worktree,"diff","--cached","--name-only").stdout.splitlines()
        sensitive_staged=[p for p in staged_initial if SENSITIVE.search(p.replace("\\","/"))]
        if sensitive_staged:
            self._git(worktree,"reset","--",*sensitive_staged)
            raise WorkflowError("Sensitive files cannot be included in automated commits")
        changed=[p for p in changed if not SENSITIVE.search(p.replace("\\","/"))]
        if not changed and not staged_initial: return None
        if not auto_commit:return None
        if self._git(worktree,"ls-files","-u").stdout.strip():
            raise WorkflowError("Unresolved Git conflicts prevent automatic commit")
        self._git(worktree,"add","--",*changed)
        self._git(worktree,"diff","--cached","--check")
        staged=self._git(worktree,"diff","--cached","--name-only").stdout.splitlines()
        if any(SENSITIVE.search(p.replace("\\","/")) for p in staged):
            self._git(worktree,"reset","--",*staged)
            raise WorkflowError("Sensitive files cannot be included in automated commits")
        if not staged:return None
        message=f"Automated task {task_id[:8]}\n\nAutomated by Codex Workflow Manager\nTask-ID: {task_id}\nProject: {project_name}"
        self._disabled_hooks.mkdir(parents=True,exist_ok=True)
        self._git(worktree,"-c",f"core.hooksPath={self._disabled_hooks}","commit","-m",message)
        return self._git(worktree,"rev-parse","HEAD").stdout.strip()

    def diff(self, worktree, commit_hash=None):
        if commit_hash:
            result=self._git(worktree,"show","--format=","--no-ext-diff",commit_hash,check=False)
        else:
            result=self._git(worktree,"diff","HEAD",check=False)
        return result.stdout
