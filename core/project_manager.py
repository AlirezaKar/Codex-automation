from __future__ import annotations
import json, re
from pathlib import Path
from sqlalchemy import select
from database.models import Project
from core.exceptions import WorkflowError

class ProjectManager:
    def __init__(self, session_factory): self.session_factory = session_factory

    def register(self, project_id, name, path, base_branch="main", config=None):
        if not name.strip():raise ValueError("Project name is required")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", project_id):
            raise ValueError("Project ID must use letters, digits, dot, underscore, or hyphen")
        root = Path(path).expanduser().resolve()
        if not root.is_dir() or not (root / ".git").exists():
            raise ValueError("Path must be an existing Git repository")
        with self.session_factory() as session:
            if session.get(Project, project_id): raise ValueError("Project ID is already registered")
            project = Project(id=project_id, name=name.strip(), path=str(root), base_branch=base_branch,
                              config=json.dumps(config or {}), enabled=True)
            session.add(project); session.commit(); session.refresh(project); return project

    def list(self):
        with self.session_factory() as session: return list(session.scalars(select(Project).order_by(Project.name)).all())
    def get(self, project_id):
        with self.session_factory() as session: return session.get(Project, project_id)
    def update(self, project_id, **values):
        with self.session_factory() as session:
            project=session.get(Project, project_id)
            if not project:return None
            if "path" in values and values["path"]:
                path=Path(values["path"]).expanduser().resolve()
                if not path.is_dir() or not (path/".git").exists(): raise ValueError("Path must be an existing Git repository")
                project.path=str(path)
            for key in ("name", "base_branch", "enabled"):
                if values.get(key) is not None:
                    if key in {"name","base_branch"} and not str(values[key]).strip():raise ValueError(f"{key.replace('_',' ').title()} is required")
                    setattr(project,key,values[key])
            if values.get("config") is not None: project.config=json.dumps(values["config"])
            session.commit();session.refresh(project);return project
    def remove(self, project_id):
        with self.session_factory() as session:
            project=session.get(Project,project_id)
            if not project:return False
            if project.tasks: raise WorkflowError("Cannot remove a project that has tasks")
            session.delete(project);session.commit();return True
