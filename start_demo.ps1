# Starts the web app and a Cloudflare quick tunnel, then prints the public link.
# Double-click start_demo.bat, or run:  powershell -ExecutionPolicy Bypass -File start_demo.ps1
# Close this window (or press Ctrl+C) to take the link offline.

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not $env:AXIOM_PASSWORD) {
    $env:AXIOM_PASSWORD = Read-Host "Choose a password for the site"
}
$env:PYTHONIOENCODING = "utf-8"
$port = if ($env:AXIOM_PORT) { $env:AXIOM_PORT } else { "8765" }
$env:AXIOM_PORT = $port

$python = Join-Path $PSScriptRoot "venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "venv not found. Set up the project first (see README)." }
if (-not (Get-Command cloudflared -ErrorAction SilentlyContinue)) {
    throw "cloudflared not found. Install it with:  winget install Cloudflare.cloudflared"
}

$logDir = Join-Path $env:TEMP "axiom-demo"
New-Item -ItemType Directory -Force $logDir | Out-Null
$appLog = Join-Path $logDir "app.log"
$tunnelLog = Join-Path $logDir "tunnel.log"

Write-Host "Starting the app (loading the model takes about a minute)..."
$app = Start-Process $python -ArgumentList "-u", "web_app.py" -NoNewWindow -PassThru `
    -RedirectStandardOutput $appLog -RedirectStandardError "$appLog.err"

$ready = $false
for ($i = 0; $i -lt 300 -and -not $app.HasExited; $i++) {
    try { Invoke-WebRequest "http://127.0.0.1:$port/" -UseBasicParsing -TimeoutSec 2 | Out-Null; $ready = $true }
    catch { if ($_.Exception.Response) { $ready = $true } }   # 401 means it is up
    if ($ready) { break }
    Start-Sleep 1
}
if (-not $ready) { Get-Content "$appLog.err" -Tail 20; throw "The app did not start." }

Write-Host "Opening the public tunnel..."
$tunnel = Start-Process cloudflared -NoNewWindow -PassThru -RedirectStandardError $tunnelLog `
    -ArgumentList "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", "http://127.0.0.1:$port"

$url = $null
for ($i = 0; $i -lt 60 -and -not $url; $i++) {
    Start-Sleep 1
    if (Test-Path $tunnelLog) {
        $m = Select-String -Path $tunnelLog -Pattern "https://[a-z0-9-]+\.trycloudflare\.com" | Select-Object -First 1
        if ($m) { $url = $m.Matches[0].Value }
    }
}
if (-not $url) { Get-Content $tunnelLog -Tail 20; throw "Could not get a tunnel link." }

Set-Clipboard $url
Write-Host ""
Write-Host "  Public link: $url   (copied to clipboard)" -ForegroundColor Green
Write-Host "  Username: anything    Password: $env:AXIOM_PASSWORD"
Write-Host ""
Write-Host "Keep this window open. Close it to take the site offline."

try { Wait-Process -Id $app.Id }
finally {
    foreach ($p in $app, $tunnel) { if ($p -and -not $p.HasExited) { Stop-Process -Id $p.Id -Force } }
}
