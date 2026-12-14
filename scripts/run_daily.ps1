$ErrorActionPreference = 'Stop'
$workspace = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $workspace
$env:ZIG_ENV_FILE = '.env.live'
$logDirectory = Join-Path $workspace 'logs'
New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
$logPath = Join-Path $logDirectory ("daily-{0}.log" -f (Get-Date -Format 'yyyy-MM-dd'))
$errorLogPath = Join-Path $logDirectory ("daily-{0}.error.log" -f (Get-Date -Format 'yyyy-MM-dd'))
$job = Start-Process -FilePath 'C:\Python314\python.exe' -ArgumentList '-m', 'backend.daily_job' -WorkingDirectory $workspace -WindowStyle Hidden -Wait -PassThru -RedirectStandardOutput $logPath -RedirectStandardError $errorLogPath
if ($job.ExitCode -ne 0) {
    throw "ZigOS daily job failed. See $errorLogPath"
}
