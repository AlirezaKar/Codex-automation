# Codex Workflow Manager — Implementation Specification

## 1. Overview

A lightweight, self-hosted Windows automation platform that monitors Codex subscription usage and executes user-defined coding tasks against registered local repositories when the short-term allowance is fully replenished. Provide a local web interface for projects, prompts, workflows, configuration, usage and execution history. Use existing ChatGPT authentication, not separately billed API credentials.

| Requirement | Specification |
|---|---|
| Polling | Every 300 seconds, including during execution |
| Automatic trigger | 100% short-term allowance remaining (0% consumed) |
| Other limits | Must permit execution |
| Automatic jobs | One per reset cycle |
| Concurrency | One active job globally |
| Automatic resume/retry | Disabled; explicit user action required |
| Git commit | Automatic after successful validation |
| Git push/merge | Disabled |
| Projects | Multiple local Git repositories |
| UI | Local web dashboard |
| Deployment | Windows Task Scheduler or Windows Service |
| Persistence | SQLite |
| Configuration | YAML defaults and web-editable settings |

Do not assume a daily or midnight reset: discover the actual short-term window from Codex. The PC must be powered on, awake and connected; it may be locked.

## 2. Architecture and stack

Use a modular monolith with a single Python process and one scheduler. FastAPI serves the UI and API; the scheduler and usage monitor run as independent background tasks. The executor manages Codex subprocesses, the Git manager isolates and validates changes, and SQLite persists state.

```mermaid
flowchart TD
 UI[Web UI] --> API[FastAPI]
 API --> Q[Task queue]
 API --> C[Configuration and projects]
 M[Usage monitor] --> S[Scheduler]
 Q --> S
 S --> E[Codex executor]
 E --> G[Git manager]
 M --> A[Codex App Server]
 E --> CLI[Codex CLI]
 G --> R[Local repositories]
 Q --> DB[(SQLite)]
 M --> DB
 E --> DB
 C --> DB
```

| Component | Technology |
|---|---|
| Language | Python 3.11+ |
| Backend | FastAPI / Uvicorn |
| Frontend | Jinja2, HTMX, Tailwind CSS |
| Usage | Codex App Server, JSON-RPC over stdio |
| Execution | Codex CLI, asyncio subprocess |
| Scheduling | APScheduler |
| Storage | SQLite, SQLAlchemy 2.0, Alembic |
| Configuration | YAML, Pydantic |
| Git | Git CLI |
| Live logs | Server-Sent Events (SSE) |
| Testing | Pytest |
| Deployment | Task Scheduler / WinSW |

No React, Redis, Celery, Docker or microservices required for MVP.

## 3. Directory structure

```text
codex-workflow-manager/
├── main.py
├── config.yaml
├── requirements.txt
├── README.md
├── SPEC.md
├── .gitignore
├── core/
│   ├── __init__.py
│   ├── app_server.py
│   ├── usage_monitor.py
│   ├── scheduler.py
│   ├── executor.py
│   ├── task_queue.py
│   ├── git_manager.py
│   ├── project_manager.py
│   ├── config_manager.py
│   ├── notifications.py
│   └── exceptions.py
├── database/
│   ├── connection.py
│   ├── models.py
│   ├── repositories.py
│   └── migrations/
├── web/
│   ├── app.py
│   ├── dependencies.py
│   ├── routes/
│   │   ├── dashboard.py
│   │   ├── projects.py
│   │   ├── tasks.py
│   │   ├── workflows.py
│   │   ├── usage.py
│   │   ├── settings.py
│   │   └── logs.py
│   ├── templates/
│   │   ├── base.html
│   │   ├── dashboard.html
│   │   ├── projects.html
│   │   ├── tasks.html
│   │   ├── workflows.html
│   │   ├── history.html
│   │   ├── settings.html
│   │   └── components/
│   └── static/
│       ├── css/
│       └── js/
├── workflows/
│   ├── backend.yaml
│   └── frontend.yaml
├── prompts/
│   ├── implement.md
│   ├── review.md
│   └── testing.md
├── data/
│   └── state.db
├── logs/
│   ├── application.log
│   └── executions/
├── tests/
│   ├── test_app_server.py
│   ├── test_usage_monitor.py
│   ├── test_scheduler.py
│   ├── test_executor.py
│   ├── test_task_queue.py
│   ├── test_git_manager.py
│   └── test_api.py
└── scripts/
    ├── setup.bat
    ├── start.bat
    ├── stop.bat
    ├── install_scheduler.ps1
    └── uninstall_scheduler.ps1
```

## 4. Core modules

### 4.1 App Server client

`core/app_server.py` owns the subprocess, initialization handshake, newline-delimited JSON-RPC, request correlation, asynchronous notifications, timeouts, reconnection and account authentication. No business logic. Use the installed protocol schema, especially `account/rateLimits/read`.

```python
class CodexAppServer:
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def reconnect(self) -> None: ...
    async def request(self, method: str, params: dict | None = None) -> dict: ...
    async def get_account(self) -> dict: ...
    async def get_rate_limits(self) -> dict: ...
    async def is_authenticated(self) -> bool: ...
```

### 4.2 Usage monitor

`core/usage_monitor.py` polls every 300 seconds, normalizes windows, calculates remaining percentages and reset countdowns, stores snapshots, detects confirmed replenishment, rejects stale/incomplete data and emits events. It must not submit inference prompts.

```python
class UsageWindow:
    limit_id: str
    window_duration_minutes: int
    used_percent: float
    remaining_percent: float
    resets_at: datetime | None

class UsageSnapshot:
    timestamp: datetime
    windows: list[UsageWindow]
    authenticated: bool
```

Events: `usage.updated`, `usage.reset`, `usage.exhausted`, `usage.available`, `usage.unavailable`, `auth.expired`. Confirm resets with fresh server data rather than assuming timestamps guarantee replenishment.

### 4.3 Scheduler

`core/scheduler.py` selects eligible pending jobs by priority then creation time. Automatic execution requires enabled scheduler, ChatGPT authentication, fresh valid usage, exactly 100% remaining in the short-term window, capacity in other applicable windows, no active job, available project and an unclaimed reset cycle.

Claim the job and cycle atomically in SQLite; enforce a unique cycle key scoped to account and applicable window. Verify cycle identity against actual protocol behavior. If identity cannot be established reliably, block automatic execution rather than duplicate jobs. Persist decisions across restarts. On startup, an unused fully replenished cycle may run a pending job. If no task is pending, continue polling. Never buy credits or fall back to API billing. Manual execution may bypass the 100% threshold but not applicable limits or concurrency restrictions.

```mermaid
flowchart TD
 A[Poll every five minutes] --> B{Fresh valid usage?}
 B -->|No| W[Wait]
 B -->|Yes| C{100% short-term remaining?}
 C -->|No| W
 C -->|Yes| D{Other limits available?}
 D -->|No| W
 D -->|Yes| E{Eligible task and unused cycle and idle?}
 E -->|No| W
 E -->|Yes| F[Atomically claim task and cycle]
 F --> G[Execute]
 G --> H{Success?}
 H -->|No| X[Preserve state; require manual action]
 H -->|Yes| I[Validate]
 I --> J{Passed?}
 J -->|No| X
 J -->|Yes| K[Commit changes]
 K --> L[Record result]
 X --> W
 L --> W
 W --> A
```

### 4.4 Task queue

`core/task_queue.py` owns creation, prioritization, persistence and state transitions. Tasks contain project, prompt, priority, execution mode, model, reasoning effort, timeout and validation configuration.

States: `PENDING`, `QUEUED`, `RUNNING`, `VALIDATING`, `COMMITTING`, `COMPLETED`, `FAILED`, `INTERRUPTED`, `CANCELLED`.

```mermaid
stateDiagram-v2
 [*] --> PENDING
 PENDING --> QUEUED
 QUEUED --> RUNNING
 RUNNING --> VALIDATING
 VALIDATING --> COMMITTING
 COMMITTING --> COMPLETED
 RUNNING --> INTERRUPTED
 RUNNING --> FAILED
 VALIDATING --> FAILED
 COMMITTING --> FAILED
 PENDING --> CANCELLED
 RUNNING --> CANCELLED
 INTERRUPTED --> PENDING: Explicit manual resume
 FAILED --> PENDING: Explicit manual retry
```

Every attempt has a separate execution record. Never automatically retry or resume interrupted work.

### 4.5 Executor

`core/executor.py` starts non-interactive Codex sessions, captures JSONL events and session IDs, streams logs, enforces timeouts, terminates process trees, records exit codes/errors and available token statistics, and detects rate limits. Use project worktree as cwd and send prompt through stdin.

```powershell
codex -a never exec --json --sandbox workspace-write -
```

```python
class CodexExecutor:
    async def execute(self, task: Task, project: Project) -> ExecutionResult: ...
    async def resume(self, execution_id: str, prompt: str) -> ExecutionResult: ...
    async def cancel(self, execution_id: str) -> None: ...
    async def get_status(self, execution_id: str) -> ExecutionStatus: ...
```

Resume only on explicit user action, using the saved session and workspace if supported. Verify CLI flags against installed version.

### 4.6 Git manager

`core/git_manager.py` verifies repository, base branch, Git identity and conflicting operations. Create isolated worktree and automation branch per task, e.g. `D:/CodexWorktrees/backend/task-0042/`, branch `codex/task-0042-implement-authentication`. Preserve original uncommitted changes.

Success requires successful Codex completion, configured validation commands passing, no unresolved conflicts, allowed file changes and successful commit if changes exist. No empty commits. Failed worktrees are retained. Never automatically push, merge, force push or reset user changes.

Example commit:

```text
feat(auth): implement refresh token rotation

Automated by Codex Workflow Manager
Task-ID: 0042
Project: backend
```

### 4.7 Project manager

`core/project_manager.py` registers and validates projects; displays current branch, repository status and last execution. Example configuration:

```yaml
id: backend
name: Django Backend
path: D:/Projects/backend
git:
  base_branch: main
  auto_commit: true
  auto_push: false
  use_worktree: true
codex:
  model: null
  reasoning_effort: null
  sandbox: workspace-write
  approval_policy: never
  timeout_minutes: 120
validation:
  commands:
    - python manage.py check
    - python manage.py test
enabled: true
```

Null model/effort uses installed Codex defaults. Validation commands must be user-approved.

### 4.8 Notifications

`core/notifications.py` provides extensible in-app notifications, application logs and optional Windows desktop notifications. Emit on reset, execution start/completion, validation failure, expired authentication and manual intervention. Email, Telegram, Discord and webhooks are future providers.

## 5. Web UI

Serve at `http://127.0.0.1:8765`. Responsive sidebar layout, minimal JavaScript.

| Page | Functionality |
|---|---|
| Dashboard | Usage bars, reset countdowns, scheduler state, running/pending/completed counts, recent jobs and quick actions |
| Projects | Register, edit, disable, remove registrations |
| Tasks | Create, prioritize, execute, cancel and manage tasks |
| Workflows | Reusable multi-step workflows |
| Prompt library | Save, edit, reuse templates |
| Execution details | Live logs, output, errors, diffs, commit information |
| History | Search and filter previous executions |
| Usage history | Historical allowance charts and reset events |
| Settings | Scheduler, Git, authentication, application configuration |

### Prompt composer

Fields: project selector and path, task name, multiline prompt, template loader, priority (low/normal/high/critical), model, reasoning effort, timeout, auto-commit, isolated worktree and validation options. Model and effort options must reflect installed capabilities. Automatic resume and push remain disabled.

Execution modes: run when allowance reaches 100%, run immediately, or save for manual execution. Provide a real submit/queue action and validation feedback. Dashboard updates via polling or SSE; execution logs via SSE.

### Execution details

Show original prompt, model configuration, start/end timestamps, session ID, live terminal output, test results, modified files, diff, commit hash and errors.

| State | Actions |
|---|---|
| Pending | Edit, cancel, run now |
| Running | View logs, stop |
| Completed | View diff/commit, run again |
| Failed | View error, retry manually |
| Interrupted | Resume manually, discard |
| Cancelled | Duplicate task |

## 6. Workflow system

Reusable sequential steps share an isolated workspace. Claim the entire workflow as one job per reset cycle. Stop on failure or exhausted allowance; preserve state and require explicit manual resumption. Commit only after all steps and final validation succeed.

`workflows/backend.yaml`:

```yaml
id: backend-development
name: Backend Development
project_id: backend
description: Implement, test and review a backend feature.
trigger:
  type: allowance_reset
  remaining_percent: 100
execution:
  strategy: sequential
  stop_on_failure: true
  auto_resume: false
  auto_retry: false
git:
  auto_commit: true
  commit_strategy: on_workflow_success
  auto_push: false
steps:
  - id: implement
    name: Implement feature
    prompt_file: prompts/implement.md
  - id: testing
    name: Test implementation
    prompt_file: prompts/testing.md
  - id: review
    name: Review implementation
    prompt_file: prompts/review.md
validation:
  commands:
    - python manage.py check
    - python manage.py test
```

## 7. Database

SQLite is runtime source of truth. Enable WAL, foreign keys and transactional claiming. Store timestamps in UTC and display local time. Snapshot exact prompts and configuration per execution; retain previous attempts and workflow step progress.

| Table | Important fields |
|---|---|
| projects | id, name, path, branch, config, enabled |
| tasks | id, project_id, workflow_id, prompt, status, priority, execution_mode |
| executions | id, task_id, session_id, status, start_time, end_time, exit_code, error |
| execution_events | id, execution_id, timestamp, event_type, payload |
| workflows | id, project_id, name, configuration |
| workflow_steps | id, workflow_id, position, prompt, configuration |
| usage_snapshots | id, timestamp, raw_response |
| usage_windows | id, snapshot_id, limit_id, used_percent, resets_at |
| reset_cycles | id, account_scope, window_id, cycle_key, claimed_at |
| git_commits | id, execution_id, commit_hash, branch, message |
| prompt_templates | id, name, content, category |
| notifications | id, event_type, message, read_at |
| settings | key, value, updated_at |

```mermaid
erDiagram
 PROJECTS ||--o{ TASKS : contains
 PROJECTS ||--o{ WORKFLOWS : defines
 WORKFLOWS ||--o{ WORKFLOW_STEPS : contains
 WORKFLOWS o|--o{ TASKS : generates
 TASKS ||--o{ EXECUTIONS : attempts
 EXECUTIONS ||--o{ EXECUTION_EVENTS : records
 EXECUTIONS ||--o{ GIT_COMMITS : creates
 USAGE_SNAPSHOTS ||--o{ USAGE_WINDOWS : contains
 RESET_CYCLES o|--o| EXECUTIONS : triggers
```

## 8. REST API

Prefix all endpoints with `/api/v1`. FastAPI interactive documentation at `/docs`.

| Method | Endpoint | Purpose |
|---|---|---|
| GET | /health | Health |
| GET | /usage | Current usage |
| GET | /usage/history | Usage history |
| POST | /usage/refresh | Refresh |
| GET/POST | /projects | List/register |
| GET/PATCH/DELETE | /projects/{id} | Read/update/remove registration |
| GET/POST | /tasks | List/create |
| PATCH | /tasks/{id} | Update pending task |
| POST | /tasks/{id}/run | Manual execution |
| POST | /tasks/{id}/cancel | Cancel |
| POST | /tasks/{id}/resume | Explicit resume |
| POST | /tasks/{id}/retry | Explicit retry |
| GET | /executions | History |
| GET | /executions/{id} | Details |
| GET | /executions/{id}/events | SSE |
| GET | /executions/{id}/diff | Git diff |
| GET/POST | /workflows | List/create |
| POST | /workflows/{id}/enqueue | Queue workflow |
| GET/POST | /prompts | List/create templates |
| GET/PATCH | /settings | Read/update |
| GET | /scheduler/status | Scheduler state |
| POST | /scheduler/pause | Pause |
| POST | /scheduler/start | Enable |

Example task request:

```json
{
  "name": "Implement authentication",
  "project_id": "backend",
  "prompt": "Implement JWT refresh token rotation.",
  "priority": "high",
  "execution_mode": "on_reset",
  "options": {
    "model": null,
    "reasoning_effort": "high",
    "auto_commit": true,
    "auto_push": false,
    "auto_resume": false,
    "use_worktree": true,
    "timeout_minutes": 120
  }
}
```

## 9. Global configuration

`config.yaml` supplies bootstrap defaults; explicit SQLite overrides take precedence for editable runtime settings.

```yaml
application:
  name: Codex Workflow Manager
  environment: production
  timezone: local
server:
  host: 127.0.0.1
  port: 8765
  workers: 1
codex:
  executable: codex
  authentication: chatgpt
  allow_api_billing: false
  request_timeout_seconds: 30
  reconnect_interval_seconds: 60
usage:
  polling_interval_seconds: 300
  max_snapshot_age_seconds: 360
  history_retention_days: 90
  trigger_window: shortest_applicable_window
scheduler:
  enabled: true
  trigger_remaining_percent: 100
  minimum_secondary_remaining_percent: 1
  max_concurrent_tasks: 1
  max_automatic_jobs_per_reset: 1
  auto_resume: false
  auto_retry: false
  run_on_start_if_eligible: true
execution:
  sandbox: workspace-write
  approval_policy: never
  timeout_minutes: 120
  capture_json_events: true
  stop_on_rate_limit: true
git:
  auto_commit: true
  auto_push: false
  auto_merge: false
  use_worktrees: true
  worktree_directory: D:/CodexWorktrees
  branch_prefix: codex/
  preserve_failed_worktrees: true
validation:
  enabled: true
  stop_on_failure: true
  require_successful_tests: true
database:
  path: data/state.db
  wal_mode: true
logging:
  level: INFO
  directory: logs/
  retention_days: 30
  max_file_size_mb: 20
notifications:
  in_app: true
  windows_desktop: false
security:
  local_access_only: true
  allow_remote_access: false
  csrf_protection: true
  redact_credentials: true
```

## 10. Error handling and recovery

| Failure | Behavior |
|---|---|
| Internet disconnected | Reconnect with backoff; continue monitoring |
| App Server crash | Restart infrastructure with backoff |
| Authentication expired | Pause execution; notify |
| Rate limit reached | Mark active job interrupted |
| Codex crash | Mark failed |
| Timeout | Terminate process tree |
| Validation failure | Preserve changes; no commit |
| Commit failure | Preserve worktree; report error |
| PC restart | Restore persistent state |
| Application crash | Reconcile orphaned execution state |
| Invalid usage | Block automatic execution |
| Missing project | Block affected task |
| Database unavailable | Pause scheduling |

On restart, mark previously active jobs interrupted if processes are no longer active; reconcile any already-created commits without rerunning work. No automatic task retries or resumes. Infrastructure recovery is independent of task recovery.

## 11. Security

Bind to localhost by default; CSRF protection for state-changing requests; restrict execution to registered directories and validate paths. Use workspace-restricted permissions, no unrestricted sandbox bypass, administrator execution or privilege escalation. Use subprocess argument arrays, not interpolated shell commands. Restrict validation to user-approved commands. Do not store authentication tokens in SQLite/YAML or expose them in logs/API. Escape rendered output. Prevent staging credentials and restricted files. Preserve user changes. Enforce one application instance. Disable automatic pushes/merges. Remote access requires explicit confirmation and authentication; prefer private networking such as Tailscale over public port exposure.

## 12. Windows deployment

### Task Scheduler (MVP)

| Setting | Value |
|---|---|
| Name | CodexWorkflowManager |
| Trigger | System startup |
| Account | Same authenticated Windows user |
| Run without login | Enabled |
| Highest privileges | Disabled |
| Restart on failure | Enabled |
| Execution time limit | Unlimited |
| Multiple instances | Do not start another |
| Start on battery | Configurable |

Use absolute paths and the same user profile as Codex authentication. Verify non-interactive login and network access. Alternative: WinSW Windows Service with same entry point, automatic startup, service recovery and process management.

Startup: acquire application lock → load config → initialize/migrate DB → recover prior execution state → start App Server → check authentication → start usage monitor → start scheduler → start FastAPI. Closing browser must not stop background operation.

## 13. Testing and acceptance criteria

| Scenario | Expected result |
|---|---|
| Short-term remaining 99% | No automatic run |
| Remaining becomes 100% | Highest-priority eligible task executes |
| Remains 100% after execution | No duplicate in same cycle |
| Weekly remaining 0% | Block execution |
| No pending tasks at reset | Continue monitoring |
| New task during unused full cycle | Execute on next eligible check |
| Multiple pending tasks | Priority then creation time |
| Failed task | No automatic retry |
| Rate-limit interruption | No automatic resume |
| Explicit resume | Resume saved session if supported |
| Success and tests pass | Commit automatically |
| Tests fail | No commit |
| No changes | Complete without empty commit |
| Existing user changes | Preserve original changes |
| Restart during execution | Recover as interrupted |
| Duplicate application instance | Prevent second scheduler |
| Usage monitoring fails | Block automatic execution |
| API billing authentication | Block execution |
| Browser closes | Background work continues |

Use mocked App Server and simulated resets for unit tests; real inference is not required. Run live compatibility checks before enabling unattended execution.

## 14. Implementation roadmap

1. Codex integration: App Server client, authentication, rate limits, normalization and live compatibility.
2. Persistent scheduling: SQLite, queue, reset detection, atomic claiming and five-minute polling.
3. Execution engine: subprocesses, JSONL, session tracking, cancellation and manual resumption.
4. Git integration: project registration, worktrees, validation and commits.
5. Web dashboard: FastAPI, Jinja2, HTMX, composer and live logs.
6. Workflows: YAML definitions, prompt library, sequential steps and history.
7. Windows deployment: setup scripts, Task Scheduler, logging and recovery.
8. Testing and hardening: integration, security, crash recovery and unattended tests.

## 15. MVP completion checklist

- [ ] Retrieve real Codex subscription usage.
- [ ] Monitor every five minutes.
- [ ] Detect 100% remaining allowance.
- [ ] Register multiple local projects.
- [ ] Create and queue prompts through web UI.
- [ ] Execute automatically after replenishment.
- [ ] Stream execution logs.
- [ ] Validate and commit successful changes automatically.
- [ ] Support explicit manual resumption.
- [ ] Prevent duplicate execution after restart.
- [ ] Run unattended through Windows Task Scheduler.
- [ ] Persist configuration and execution history.

## 16. Scope decisions and uncertainties

Defaults selected where not explicitly specified: modular monolith, Jinja2/HTMX instead of React, one automatic job per reset, isolated Git worktrees and branches, commit to automation branch rather than main, no remote access, no automatic retry, Task Scheduler for MVP, new Codex session by default, commit after all workflow steps succeed.

The exact rate-limit schema, account-specific windows, cycle identifiers, model availability, reasoning-effort options and resume commands must be verified against the installed Codex version and subscription. This specification has not been tested against a live authenticated installation. Local repository execution is not equivalent to targeting arbitrary existing cloud conversations. No separate API billing is intended; verify authentication before running jobs. The sample paths and project configurations are illustrative.

### References

- [Codex App Server](https://github.com/openai/codex/tree/main/codex-rs/app-server)
- [Codex developer documentation](https://developers.openai.com/codex/)
- [Codex as a programmable agent platform](https://developers.openai.com/blog/codex-as-a-platform)

Begin implementation with the App Server client and usage monitor, verify actual account behavior, then implement the scheduler and remaining modules incrementally.
