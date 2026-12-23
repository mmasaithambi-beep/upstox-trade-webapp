# Gets the newest research desk code and runs setup again.
# Your token (.env) and collected data (data\) are not part of the download and are kept.

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$desk = Split-Path -Parent $PSScriptRoot
$zip = "https://github.com/mmasaithambi-beep/upstox-trade-webapp/archive/refs/heads/claude/friendly-faraday-9xf64t.zip"

$temp = Join-Path $env:TEMP ("niftydesk-" + [guid]::NewGuid())
New-Item -ItemType Directory $temp | Out-Null
try {
    Invoke-WebRequest $zip -OutFile "$temp\desk.zip" -UseBasicParsing
    Expand-Archive "$temp\desk.zip" $temp
    $new = Get-ChildItem $temp -Directory | ForEach-Object { Join-Path $_.FullName "research-desk" } |
        Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $new) { throw "The download did not contain the research desk" }
    Copy-Item "$new\*" $desk -Recurse -Force
} finally {
    Remove-Item $temp -Recurse -Force
}
Write-Host "Code updated."
& (Join-Path $desk "windows\setup.ps1")
