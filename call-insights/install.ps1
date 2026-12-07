# Call Insights installer (Windows). Run once:
#   powershell -ExecutionPolicy Bypass -File install.ps1
# This file is ASCII-only on purpose: Windows PowerShell 5.1 misreads non-ASCII in BOM-less scripts.

$ErrorActionPreference = "Stop"
$here = $PSScriptRoot

$py = $null
$cmd = Get-Command python -ErrorAction SilentlyContinue
if ($cmd -and $cmd.Source -notlike "*WindowsApps*") { $py = $cmd.Source }
if (-not $py) {
    Write-Host "[!] Python not found. Install Python 3.11-3.13 from https://www.python.org/downloads/windows/"
    Write-Host "    and tick 'Add python.exe to PATH' in the installer, then run this script again."
    exit 1
}
Write-Host "[1/4] Python: $py"

Write-Host "[2/4] Installing faster-whisper ..."
& $py -m pip install --upgrade pip
& $py -m pip install -r "$here\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

Write-Host "[3/4] Downloading the speech model (about 1.6 GB, once) ..."
& $py "$here\call_insights.py" --download-model
if ($LASTEXITCODE -ne 0) { throw "model download failed" }

Write-Host "[4/4] Registering the hourly task 'CallInsights' ..."
$pyw = Join-Path (Split-Path $py) "pythonw.exe"
if (-not (Test-Path $pyw)) { $pyw = $py }
$action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$here\call_insights.py`"" -WorkingDirectory $here
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Hours 1)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 3) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "CallInsights" -Action $action -Trigger $trigger -Settings $settings `
    -Description "Transcribe call recordings and analyze them with Claude every hour" -Force | Out-Null

Write-Host ""
Write-Host "Done. The first run starts in about 2 minutes, then every hour."
Write-Host "Log file: $here\logs\call_insights.log"
