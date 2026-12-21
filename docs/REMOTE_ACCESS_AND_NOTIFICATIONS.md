# Private remote access and phone notifications

This guide configures the Codex Workflow Manager on a Windows PC, makes its local dashboard reachable privately over Tailscale, and optionally sends alerts to Telegram and/or ntfy. The Windows PC remains the worker: Codex CLI, repositories, SQLite, polling, scheduling, and notifications all run there.

The existing Vercel project/deployment is not changed or needed for this setup. Do not configure the Vercel variables or Cloudflare Tunnel for the Tailscale route.

## 1. Prepare the Windows worker

Install Git, Python 3.11 or newer, Node.js, and Codex CLI. In PowerShell, verify Codex CLI is installed and authenticate it as the same Windows user that will run the worker:

```powershell
npm install -g @openai/codex
codex --version
codex login
```

From the repository root, install Python dependencies and start the app:

```powershell
scripts\setup.bat
scripts\start.bat
```

Open `http://127.0.0.1:8765` on the PC. Confirm the dashboard shows Codex authentication and fresh usage. The app is designed to keep its HTTP listener bound to loopback. Do not change `server.host` from `127.0.0.1`, open port 8765 on your router, or bind the app to `0.0.0.0`.

Keep the scheduler paused/disabled while validating the setup and before adding automatic tasks. Once verified, configure its behavior from the dashboard and test with a harmless project/task first.

## 2. Configure Tailscale DNS and Serve

1. Install Tailscale on the Windows PC and iPhone (and any other device that needs access). Sign each device into the same tailnet.
2. In the Tailscale admin console, open **DNS** and enable **MagicDNS**. Enable HTTPS certificates if Tailscale prompts you or the setting is available in your tailnet. Use the device's full MagicDNS name from its machine details; it typically ends in `.ts.net`.
3. Restrict tailnet access to accounts/devices you trust. This app has no separate username/password login: tailnet access is the security boundary. Review the tailnet access policy rather than assuming every tailnet member should have access.
4. Edit the existing `security:` section in the repository's `config.yaml`. Add one exact HTTPS origin for this PC. Do not add a path or trailing slash, and do not create a second `security:` key. For example:

   ```yaml
   security:
     local_access_only: true
     allowed_origins:
       - "https://my-pc.my-tailnet.ts.net"
     redact_credentials: true
   ```

   Replace the example hostname with the full MagicDNS hostname shown by Tailscale. Keep `server.host: 127.0.0.1` and `server.port: 8765` unchanged. Restart the worker after changing `config.yaml`.
5. In PowerShell, configure Tailscale Serve to proxy its private HTTPS endpoint to the loopback worker:

   ```powershell
   tailscale serve --bg http://127.0.0.1:8765
   tailscale serve status
   ```

   Use the HTTPS URL shown by `tailscale serve status` from the iPhone with its Tailscale connection enabled. Do not enable **Funnel**; Funnel makes services public. Tailscale Serve is the private option.
6. Test both reading the dashboard and one harmless change (for example, pausing and restarting the scheduler). If a state-changing action returns 403, confirm `allowed_origins` exactly matches the HTTPS origin in the browser address bar, then restart the worker. The origin is checked exactly to preserve CSRF protection.

No Vercel environment variables are needed for Tailscale. The PC must be powered on, awake, connected to the internet, and running the worker. Tailscale supplies private network access; it does not run Codex or keep the worker alive when the PC is off.

### Start the worker automatically (optional)

After manual operation works, you can register the repository's Windows Task Scheduler task from PowerShell as the Windows user that owns the Codex login:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
.\scripts\install_scheduler.ps1
```

Reboot and verify that the worker, Codex authentication, network access, Tailscale Serve, and any phone notifications all work in this non-interactive startup context before relying on it. Windows Task Scheduler's S4U mode can limit access to user credentials or network resources. The PC still must remain awake and online.

## 3. Optional Telegram alerts

The worker sends selected high-value events to Telegram: confirmed usage reset, expired Codex authentication, execution start/completion/failure/interruption, and validation failure. Routine polling is not sent as a phone alert.

1. In Telegram, open **@BotFather**, send `/newbot`, follow its prompts, and save the bot token privately. Treat it like a password. If it is exposed, revoke/regenerate it with BotFather.
2. Open the new bot's private chat, press **Start**, and send it a message.
3. On the Windows PC, open **Edit environment variables for your account** from the Start menu. Under **User variables**, create `CWM_TELEGRAM_BOT_TOKEN` with the bot token. Open a new PowerShell window, then retrieve the chat ID without putting the token literally in shell history or a browser address bar:

   ```powershell
   $token = [Environment]::GetEnvironmentVariable('CWM_TELEGRAM_BOT_TOKEN', 'User')
   $updates = Invoke-RestMethod -Uri ("https://api.telegram.org/bot{0}/getUpdates" -f $token)
   $updates.result | ForEach-Object { $_.message.chat | Select-Object id, type, username }
   ```

   Use the `id` for your private chat. If there are no results, send another message to the bot and run the command again. Keep the token out of screenshots, support tickets, browser address bars, and chat.
4. Add the `CWM_TELEGRAM_CHAT_ID` user environment variable with that ID.

Both Telegram variables are required for Telegram delivery. If only one is set, Telegram is skipped.

## 4. Optional ntfy alerts

The worker can also publish the same selected event alerts to ntfy.

1. Install the ntfy app on the iPhone and choose the ntfy server/topic you want to use. In the app, subscribe to the topic.
2. In **Edit environment variables for your account** on Windows, add:
   - `CWM_NTFY_URL`: the HTTPS publish URL for the topic, such as `https://ntfy.sh/<your-topic>` or the equivalent URL on your ntfy server.
   - `CWM_NTFY_TOKEN`: optional bearer token if the server/topic requires authentication. If authentication is enabled, make sure the phone app can also read the topic.

   The worker rejects non-HTTPS `CWM_NTFY_URL` values. On public ntfy services, topic names may function as bearer secrets: choose a long, unguessable topic and do not include confidential information in alerts. Prefer authenticated/private ntfy hosting for sensitive use.

## 5. Apply settings and verify delivery

Environment variables are read by the worker process. After adding or changing them, fully stop and restart the worker (and restart the scheduled task if using Task Scheduler). `.env.sample` is a reference only; this Windows app does not automatically load that file. Keep actual tokens in the Windows user's environment, never in Git, `config.yaml`, SQLite, or Vercel.

You can test each provider directly from PowerShell using the values already saved in the Windows user environment:

```powershell
# Telegram test
$token = [Environment]::GetEnvironmentVariable('CWM_TELEGRAM_BOT_TOKEN', 'User')
$chat = [Environment]::GetEnvironmentVariable('CWM_TELEGRAM_CHAT_ID', 'User')
if ($token -and $chat) {
  $body = @{ chat_id = $chat; text = 'Codex Workflow Manager notification test' } | ConvertTo-Json
  Invoke-RestMethod -Method Post -Uri ("https://api.telegram.org/bot{0}/sendMessage" -f $token) -ContentType 'application/json' -Body $body
}

# ntfy test
$url = [Environment]::GetEnvironmentVariable('CWM_NTFY_URL', 'User')
$ntfyToken = [Environment]::GetEnvironmentVariable('CWM_NTFY_TOKEN', 'User')
if ($url) {
  $headers = @{}
  if ($ntfyToken) { $headers.Authorization = "Bearer $ntfyToken" }
  Invoke-RestMethod -Method Post -Uri $url -Headers $headers -ContentType 'text/plain; charset=utf-8' -Body 'Codex Workflow Manager notification test'
}
```

Provider delivery is optional and independent: Telegram works only when both Telegram variables are set; ntfy works when `CWM_NTFY_URL` is set. In-app notifications continue to be stored locally regardless of provider configuration. If direct provider tests succeed but worker alerts do not arrive, confirm the worker was restarted after setting the variables and that the scheduled-task context can access the network and user environment.
