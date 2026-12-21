from __future__ import annotations
import yaml
from pathlib import Path
from typing import Any
from sqlalchemy import select
from database.models import Setting

DEFAULTS = {
    "application": {"name": "Codex Workflow Manager", "environment": "production"},
    "server": {"host": "127.0.0.1", "port": 8765},
    "codex": {"executable": "codex", "request_timeout_seconds": 30},
    "usage": {"polling_interval_seconds": 300, "max_snapshot_age_seconds": 360},
    "scheduler": {"enabled": True, "trigger_remaining_percent": 100, "minimum_secondary_remaining_percent": 1, "run_on_start_if_eligible": True},
    "execution": {"sandbox": "workspace-write", "approval_policy": "never", "timeout_minutes": 120},
    "git": {"auto_commit": True, "auto_push": False, "use_worktrees": True, "worktree_directory": "data/worktrees", "branch_prefix": "codex/"},
    "security": {"local_access_only": True, "allowed_origins": [], "redact_credentials": True},
    "database": {"path": "data/state.db"},
}

class ConfigManager:
    def __init__(self, path="config.yaml"):
        self.path = Path(path)
        self.defaults = self._load()

    def _load(self):
        if not self.path.exists():
            return DEFAULTS.copy()
        loaded = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        return _deep_merge(DEFAULTS, loaded)

    def get(self, dotted: str, fallback=None):
        value: Any = self.defaults
        for key in dotted.split("."):
            if not isinstance(value, dict) or key not in value:
                return fallback
            value = value[key]
        return value

    def all(self, session=None):
        data = _deep_merge({}, self.defaults)
        if session:
            for row in session.scalars(select(Setting)).all():
                try:
                    _set_dotted(data, row.key, yaml.safe_load(row.value))
                except yaml.YAMLError:
                    continue
        return data

    def update(self, session, values: dict):
        # Runtime overrides are flat dotted keys; secrets are never accepted here.
        forbidden = ("token", "password", "secret", "api_key", "credential")
        for key, value in values.items():
            if any(part in key.lower() for part in forbidden):
                raise ValueError("Credentials cannot be stored in settings")
            row = session.get(Setting, key)
            serialized = yaml.safe_dump(value, default_flow_style=True).strip()
            if row:
                row.value = serialized
            else:
                session.add(Setting(key=key, value=serialized))
        session.commit()
        return self.all(session)

def _deep_merge(base, override):
    result = dict(base)
    for key, value in (override or {}).items():
        result[key] = _deep_merge(result[key], value) if isinstance(value, dict) and isinstance(result.get(key), dict) else value
    return result

def _set_dotted(target, dotted, value):
    parts = dotted.split(".")
    for part in parts[:-1]:
        target = target.setdefault(part, {})
    target[parts[-1]] = value
