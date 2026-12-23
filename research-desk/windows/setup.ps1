# Sets up the research desk on Windows and schedules two daily tasks:
#   NiftyDesk Collect   weekdays 09:10, stores NIFTY option quotes until the close
#   NiftyDesk Ingest    daily 21:15, downloads NSE's end-of-day files
# Both only read market data. Neither can place an order.
# Assumes the computer's clock is set to India time.

$ErrorActionPreference = "Stop"
$desk = Split-Path -Parent $PSScriptRoot
Set-Location $desk

if ((Get-TimeZone).Id -ne "India Standard Time") {
    Write-Warning "This computer is not on India time. Change the two start times in Task Scheduler."
}

$python = Join-Path $desk ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    py -3 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Python 3.11 or newer is needed: https://www.python.org/downloads/" }
}
& $python -m pip install --quiet -e ".[crypto]"
if ($LASTEXITCODE -ne 0) { throw "Installing the Python packages failed" }

if (-not (Test-Path ".env")) { Copy-Item ".env.example" ".env" }
if (-not (Select-String -Path ".env" -Pattern "^UPSTOX_ANALYTICS_TOKEN=\S+" -Quiet)) {
    Write-Host "Paste your token after UPSTOX_ANALYTICS_TOKEN= in the window that opens, save, and close it."
    Start-Process notepad.exe -ArgumentList "`"$desk\.env`"" -Wait
}

New-Item -ItemType Directory -Force "data\logs" | Out-Null
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 8)

function Add-DeskTask($name, $command, $trigger) {
    $line = "/c `"`"$python`" -m niftydesk $command >> `"$desk\data\logs\$command.log`" 2>&1`""
    $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument $line -WorkingDirectory $desk
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger `
        -Settings $settings -Force | Out-Null
    Write-Host "Scheduled: $name"
}

$weekdays = "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"
Add-DeskTask "NiftyDesk Collect" "collect" (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $weekdays -At "09:10")
Add-DeskTask "NiftyDesk Ingest" "ingest" (New-ScheduledTaskTrigger -Daily -At "21:15")

Write-Host "`nChecking the connection:"
& $python -m niftydesk live
Write-Host "`nDone. Keep the computer on, awake and signed in from 09:10 to 15:40."
