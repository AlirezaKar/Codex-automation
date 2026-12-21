# Codex Workflow Manager

A local-first automation dashboard for registered Git repositories. It reads Codex subscription usage through the Codex App Server, stores tasks and history in SQLite, and can run queued prompts when a verified short-term allowance has fully replenished. It uses the existing Codex/ChatGPT sign-in; it does not accept API keys or fall back to separately billed API usage.

> **Compatibility and safety note:** Codex App Server schemas and CLI flags evolve. The integration deliberately fails closed: unattended execution requires an explicit ChatGPT auth mode, fresh complete usage, a reset boundary from the server, available other limits, and an unused per-account reset cycle. Verify against your installed Codex release before enabling unattended runs. This project has not been validated against every live Codex account or Windows installation.

## Features

- FastAPI/Jinja dashboard at `http://127.0.0.1:8765`, REST API at `/api/v1`, and OpenAPI docs at `/docs`.
- SQLite persistence for projects, tasks, attempts, JSONL-derived events, usage history, workflows, prompts, settings, and claimed reset cycles.
- Five-minute usage polling and one global scheduler/execution slot.
- Priority-ordered allowance-reset queue, one automatic task per identified cycle, explicit manual run/retry, cancellation, and interrupted-state recovery.
- Sequential reusable workflow steps in a shared isolated Git worktree; validation and a local commit happen only after all steps succeed.
- Codex CLI JSON output, persisted live events, SSE at `/api/v1/executions/{id}/events`, execution detail and diff APIs.
- Git worktrees and local automation branches; original checkout remains untouched. No push, merge, reset, empty commit, or automatic retry/resume.
- CSRF protection, loopback default, one-instance OS lock, shell-free subprocess invocation, and credential filename filtering during staging.
- In-app notifications plus optional Telegram and ntfy phone alerts for allowance resets, auth expiry, and task lifecycle events.
- A separate password-protected, Vercel-ready remote dashboard in `remote-ui/`; it proxies API requests server-side through Cloudflare Access so worker credentials are not exposed in browser JavaScript.

## Requirements

- Python 3.11+
- Git
- Codex CLI installed and signed in to a ChatGPT subscription for the same OS user that runs this application
- Windows for the supplied Task Scheduler scripts (development also works on Linux/macOS)

## Run locally

### Windows

```bat
scripts\setup.bat
scripts\start.bat
```

Open `http://127.0.0.1:8765`. The process continues after closing the browser. `scripts\stop.bat` stops the process started by `start.bat`.

### macOS/Linux development

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python main.py
```

The database is created at `data/state.db`; logs are written to standard output. Keep the server bound to loopback unless you deliberately add authenticated remote access and appropriate CSRF/network protections.

## First-use setup

1. Verify `codex --version` and `codex login` from the same user account that will run the service.
2. In **Projects**, register each local Git checkout with a stable ID and existing base branch. Configure Git `user.name` and `user.email` for automatic commits. Project directories must be local Git repositories.
3. In **Task queue**, write a prompt, set priority, and choose **On allowance reset**, **Save for manual run**, or **Run now**. You can also define ordered workflows.
4. Confirm the Dashboard reports ChatGPT authentication and fresh usage before relying on automatic scheduling. A blocked scheduler reason is shown in the UI.
5. Review generated branches and commits yourself. Nothing is pushed or merged.

Task options can select a Codex model/reasoning effort and timeout. Project JSON configuration (editable through `PATCH /api/v1/projects/{id}`) can set `validation.commands`, `sandbox`, and `timeout_minutes`; validation commands execute as argument arrays without a shell in the isolated worktree. Only use commands you trust.

## API examples

Mutating API calls require the `cwm_csrf` cookie returned by a GET request and the same value in `X-CSRF-Token`. Example:

```sh
curl -c cookies.txt http://127.0.0.1:8765/api/v1/health
TOKEN=$(awk '$6=="cwm_csrf" {print $7}' cookies.txt)
curl -b cookies.txt -H "X-CSRF-Token: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"id":"sample","name":"Sample","path":"C:\\Projects\\sample","base_branch":"main"}' \
  http://127.0.0.1:8765/api/v1/projects
```

Key endpoints are listed in the OpenAPI docs. `POST /api/v1/usage/refresh` makes a read-only App Server usage request; it does not submit an inference prompt.

## Configuration and persistence

`config.yaml` contains bootstrap defaults. Runtime overrides written through `/api/v1/settings` take precedence in settings reads and persisted overrides are stored in SQLite. The default poll interval is 300 seconds. Database timestamps are UTC; the dashboard formats them in local browser time. Do not store credentials in YAML or settings.

Useful controls:

- `scheduler.enabled`: default state; pause/start is available from the UI/API.
- `usage.max_snapshot_age_seconds`: maximum usage-data age allowed for automatic execution.
- `scheduler.minimum_secondary_remaining_percent`: minimum headroom required in other rate-limit windows.
- `git.worktree_directory` and `git.branch_prefix`: isolated workspace/branch placement.
- `execution.timeout_minutes`: task-level upper bound unless overridden by the task.

## Windows Task Scheduler

Run PowerShell as the intended Windows user:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
.\scripts\install_scheduler.ps1
```

The task starts at system startup with the current user, limited privileges, no parallel instance, and restart-on-failure. Confirm `codex login` and the user's Codex profile are accessible to non-interactive startup. Windows Task Scheduler's S4U/non-interactive mode can restrict network access depending on machine policy; test this before relying on unattended monitoring. Uninstall with `scripts\uninstall_scheduler.ps1`.

## Private remote access with Tailscale

For personal remote access, prefer keeping the worker on Windows and exposing it only through Tailscale Serve. The FastAPI server stays bound to `127.0.0.1:8765`; Tailscale Serve supplies HTTPS inside your tailnet. This avoids a public worker endpoint and does not require the Vercel UI or Cloudflare service-token settings. The existing Vercel project/deployment is left unchanged.

1. Install Tailscale on the Windows PC and your remote devices, sign them into your tailnet, and enable MagicDNS. Restrict tailnet access to your own account/devices: this app has no separate user-login screen, so tailnet membership is the access boundary.
2. Find the PC's full MagicDNS name in the Tailscale admin console or `tailscale status`. Add its exact HTTPS origin to `config.yaml` (no path or trailing slash), for example:

   ```yaml
   security:
     local_access_only: true
     allowed_origins:
       - https://my-pc.my-tailnet.ts.net
     redact_credentials: true
   ```

   Keep the service bound to loopback. Restart the worker after changing the config.
3. In PowerShell (elevated if Windows requests it), start the Tailscale Serve proxy and verify it:

   ```powershell
   tailscale serve --bg http://127.0.0.1:8765
   tailscale serve status
   ```

   Use the HTTPS MagicDNS URL reported by Tailscale from your iPhone or other tailnet device. Do **not** enable Tailscale Funnel or bind the FastAPI service to `0.0.0.0`.
4. Test dashboard reads and a harmless state-changing action from a remote device. The allowed-origin setting is exact and HTTPS-only for remote hosts; it keeps browser CSRF protection in place through Tailscale Serve.

The PC still needs to be powered on, awake, connected to the internet, and running the worker. Tailscale provides private connectivity; it does not run the Codex CLI or worker for you. See [the full remote access and notifications guide](docs/REMOTE_ACCESS_AND_NOTIFICATIONS.md) for DNS, Windows environment-variable, Telegram, and ntfy instructions.

## Remote UI on Vercel

`remote-ui/` is a separate, dependency-free static dashboard with Vercel serverless login/proxy functions. Vercel hosts only the UI and API gateway; the Windows PC remains the persistent worker for Codex, local repositories, SQLite, polling, and notifications. It is **not safe or complete to publish this UI until the secure worker tunnel and required secrets are configured**.

Recommended deployment topology:

1. Keep the worker bound to `127.0.0.1:8765` on the Windows PC.
2. Create a Cloudflare Tunnel hostname that forwards to `http://127.0.0.1:8765`, then protect that hostname with a Cloudflare Access **Service Auth** policy. Do not expose the FastAPI port directly to the internet.
3. In Vercel, set **Root Directory** to `remote-ui`, framework to **Vite**, build command to `mkdir -p dist && cp -R public/. dist/`, and output directory to `dist`. Add the Vercel-only environment variables before using the UI:
   - `CWM_BACKEND_URL`: the HTTPS Cloudflare Tunnel origin for the worker (origin root, no API path).
   - `CWM_CF_ACCESS_CLIENT_ID` and `CWM_CF_ACCESS_CLIENT_SECRET`: a Cloudflare Access service token scoped to that application.
   - `CWM_UI_PASSWORD`: a long, unique password for the remote dashboard (at least 16 bytes).
   - `CWM_UI_SESSION_SECRET`: a separate random secret of at least 32 bytes for signed eight-hour sessions.

   The root `.env.sample` lists these and the optional worker notification variables; Vercel values must be set in the Vercel project, not copied into the Windows worker environment.
4. Keep the Vercel deployment private where your Vercel plan supports deployment protection. The remote UI also requires its own password. Never put credentials in source files or `remote-ui/public`; rotate them if exposed.
5. Deploy and verify phone-sized access, login/logout, API reads, task creation, and CSRF-protected writes. The remote page polls state; local detailed execution SSE remains available on the worker UI/API.

The existing Vercel project has a production UI deployment, but it is not configured to authenticate or connect to the worker. The Tailscale setup above is an alternative; it does not require changing the Vercel project. The app remains usable locally while remote access is configured.

## iPhone notifications (Telegram + ntfy)

The worker can deliver important alerts to both providers. Install the Telegram and/or ntfy app on the iPhone, create a Telegram bot/chat and a private ntfy topic, then set these variables in the Windows user environment used to run the worker:

- `CWM_TELEGRAM_BOT_TOKEN` and `CWM_TELEGRAM_CHAT_ID`
- `CWM_NTFY_URL` (an HTTPS topic publish URL) and optionally `CWM_NTFY_TOKEN` for an authenticated ntfy server/topic

For the full setup walkthrough (creating the bot/chat, ntfy topic, storing Windows user variables, and testing delivery), see [the remote access and notifications guide](docs/REMOTE_ACCESS_AND_NOTIFICATIONS.md). Restart the worker after setting them. Provider secrets stay on the Windows worker; they are never returned through settings or stored in SQLite/Vercel. The worker sends alerts on confirmed allowance reset, expired authentication, and execution start/completion/failure/interruption. In-app notifications remain available from the dashboard. Phone delivery requires the Windows PC and network connection to be active.

## Development and tests

```sh
python -m pip install -r requirements.txt pytest
python -m pytest -q
```

Tests mock usage and execution; they do not require live Codex inference. Run a live compatibility check and a harmless test repository before enabling unattended execution.

## Current MVP limitations

- App Server account/rate-limit protocol compatibility is based on the installed Codex protocol expectations and requires live verification. If auth mode, account identity, reset boundary, or usage shape is ambiguous, automatic execution remains blocked.
- Manual session resume is intentionally unsupported until the installed CLI/App Server resume contract is verified; explicit retry starts a new Codex session.
- Workflow definitions are managed through the dashboard/API; YAML workflow import, per-step progress recovery, custom model capability discovery, advanced file allowlists, and Alembic migrations are not included yet.
- A Vercel production deployment exists, but the remote UI is not connected to the worker; the Cloudflare Access route and Vercel environment variables are not configured, and end-to-end access is unverified.
- Login/authentication remains owned by Codex. The application never reads, stores, or returns auth tokens.
