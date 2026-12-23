# Connects the research desk to your own Telegram bot. The bot's key stays in .env on this
# computer. The desk only sends messages; it never takes commands.

$ErrorActionPreference = "Stop"
$desk = Split-Path -Parent $PSScriptRoot
Set-Location $desk

$python = Join-Path $desk ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "Run windows\setup.ps1 first" }
if (-not (Select-String -Path ".env" -Pattern "^TELEGRAM_BOT_TOKEN=" -Quiet)) {
    Add-Content ".env" "`r`nTELEGRAM_BOT_TOKEN="
}
if (-not (Select-String -Path ".env" -Pattern "^TELEGRAM_BOT_TOKEN=\S+" -Quiet)) {
    Write-Host "Paste the bot key after TELEGRAM_BOT_TOKEN= in the window that opens, save, and close it."
    Start-Process notepad.exe -ArgumentList "`"$desk\.env`"" -Wait
}
& $python -m niftydesk telegram --setup
if ($LASTEXITCODE -ne 0) { Write-Host "Not connected yet. Fix the problem above and run this again." }
