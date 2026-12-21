$ErrorActionPreference = 'Stop'
Unregister-ScheduledTask -TaskName 'CodexWorkflowManager' -Confirm:$false -ErrorAction SilentlyContinue
Write-Host 'Scheduled task removed.'
