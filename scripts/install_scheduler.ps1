$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { throw 'Run scripts\setup.bat before installing the scheduled task.' }
$Action = New-ScheduledTaskAction -Execute $Python -Argument 'main.py' -WorkingDirectory $Root
$Trigger = New-ScheduledTaskTrigger -AtStartup
$Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable
Register-ScheduledTask -TaskName 'CodexWorkflowManager' -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Description 'Local Codex Workflow Manager automation service' -Force | Out-Null
Write-Host 'Scheduled task installed. Verify Codex authentication and network access in this non-interactive context.'
