$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$PidFile = Join-Path $Root 'data\application.pid'
if (-not (Test-Path $PidFile)) { Write-Host 'No start-script PID file found. Scheduled instances should be stopped in Task Scheduler.'; exit 0 }
$ProcessId = [int](Get-Content $PidFile -Raw)
$Process = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
if ($Process -and $Process.CommandLine -like "*$Root*") { Stop-Process -Id $ProcessId -Force; Write-Host 'Codex Workflow Manager stopped.' } else { Write-Host 'Process is not running.' }
Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
