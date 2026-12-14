param([ValidateRange(1024, 65535)][int]$Port = 8001)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$env:ZIG_DATA_MODE = 'demo'
$env:DATABASE_URL = 'sqlite:///./zig_hackathon_demo.db'

function Invoke-DemoCommand {
    param([ScriptBlock]$Command)
    & $Command
    if ($LASTEXITCODE -ne 0) { throw 'Demo setup failed. See the command output above.' }
}

if (-not (Test-Path 'frontend/node_modules')) {
    Invoke-DemoCommand { npm.cmd --prefix frontend ci }
}
Invoke-DemoCommand { npm.cmd --prefix frontend run build }
Invoke-DemoCommand { python -m alembic upgrade head }
$today = Get-Date -Format 'yyyy-MM-dd'
Invoke-DemoCommand { python -m backend.seed --showcase --end-date $today }
Write-Host "Open http://127.0.0.1:$Port in your browser. Press Ctrl+C to stop."
Invoke-DemoCommand { python -m uvicorn backend.main:app --host 127.0.0.1 --port $Port }
