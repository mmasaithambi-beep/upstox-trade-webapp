# Sets up the research desk on Windows and schedules three tasks:
#   NiftyDesk Collect   weekdays 09:10, fetches late NSE files, writes the daily
#                       report (data\reports), then stores NIFTY option quotes until the close,
#                       and follows paper trades (pretend money) with them
#   NiftyDesk Ingest    daily 21:15, downloads NSE's end-of-day files
#   NiftyDesk News      every hour at 5 past, stores new headlines
# They only read public data and cannot place an order. They run without a window; see
# data\logs for what they did.
# Assumes the computer's clock is set to India time.

$ErrorActionPreference = "Stop"
$desk = Split-Path -Parent $PSScriptRoot
Set-Location $desk

if ((Get-TimeZone).Id -ne "India Standard Time") {
    Write-Warning "This computer is not on India time. Change the start times in Task Scheduler."
}

Remove-Item "niftydesk\anomaly\crypto_context.py" -ErrorAction SilentlyContinue  # no longer used

$python = Join-Path $desk ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    py -3 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Python 3.11 or newer is needed: https://www.python.org/downloads/" }
}
& $python -m pip install --quiet -e "."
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
    $action = New-ScheduledTaskAction -Execute (Join-Path $desk ".venv\Scripts\pythonw.exe") `
        -Argument "-m niftydesk --log `"data\logs\$command.log`" $command" -WorkingDirectory $desk
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger `
        -Settings $settings -Force | Out-Null
    Write-Host "Scheduled: $name"
}

$weekdays = "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"
Add-DeskTask "NiftyDesk Collect" "collect" (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $weekdays -At "09:10")
Add-DeskTask "NiftyDesk Ingest" "ingest" (New-ScheduledTaskTrigger -Daily -At "21:15")
Add-DeskTask "NiftyDesk News" "news" (New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddMinutes(5) `
    -RepetitionInterval (New-TimeSpan -Hours 1))

Write-Host "`nChecking the connection:"
& $python -m niftydesk live
Write-Host "`nDone. Keep the computer on, awake and signed in from 09:10 to 15:40."
