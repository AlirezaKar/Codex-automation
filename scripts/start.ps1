$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { throw 'Run scripts\setup.bat first.' }
$Proc = Start-Process -FilePath $Python -ArgumentList 'main.py' -WorkingDirectory $Root -WindowStyle Hidden -PassThru
$Data = Join-Path $Root 'data'
New-Item -ItemType Directory -Path $Data -Force | Out-Null
Set-Content -Path (Join-Path $Data 'application.pid') -Value $Proc.Id -NoNewline
Write-Host "Codex Workflow Manager started (PID $($Proc.Id)). Open http://127.0.0.1:8765"
