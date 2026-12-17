# ============================================================
# Office Proxy (ATOM Lite) - USB flash DEBUG dual-mode firmware
# Run on the LAPTOP with the ATOM plugged in on COM3.
# Windows PowerShell 5.1. Right-click > Run with PowerShell,
# or:  powershell -ExecutionPolicy Bypass -File .\flash-office-proxy-debug.ps1
#
# What it does, in order:
#   1. Checks esphome.exe and COM3
#   2. Copies your existing secrets.yaml next to the configs
#      (values are never printed; nothing is uploaded anywhere)
#   3. Compiles the DEBUG proxy image   (several minutes, quiet)
#   4. USB-flashes proxy to COM3        (about 1 minute)
#   5. Captures 60s of serial log to office-proxy-serial.log
#   6. Compiles the DEBUG capture image (several minutes, quiet)
#   7. OTA-flashes capture to irk-capture.local
#      Capture MUST go second and by OTA: it lands in the other
#      flash slot, then its flagless boot returns to proxy.
#      A second USB flash would overwrite the proxy image.
#
# Expected end state: LED blink yellow, then solid green once
# HA connects. HA shows Firmware Mode = proxy, plus new debug
# entities (Reset Reason, Boot Count, Heap Free, ...).
# If step 7 fails, device is proxy-only debug: still usable,
# tell Muse and send office-proxy-serial.log.
# ============================================================
param(
    [string]$Port = 'COM3',
    [string]$SecretsPath = ''
)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here
$total = 7

function Step($n, $msg) { Write-Host ""; Write-Host "[$n/$total] $msg" -ForegroundColor Cyan }

Step 1 "Checking esphome.exe and $Port ..."
if (-not (Get-Command esphome.exe -ErrorAction SilentlyContinue)) {
    throw 'esphome.exe not found in PATH. Install/activate ESPHome first, then rerun.'
}
$ports = [System.IO.Ports.SerialPort]::GetPortNames()
Write-Host "Serial ports seen: $($ports -join ', ')"
if ($ports -notcontains $Port) {
    throw "$Port not present. Reseat the ATOM USB cable, check Device Manager > Ports, rerun (or pass -Port COMx)."
}

Step 2 "Locating secrets.yaml (wifi_ssid, wifi_password, irk_capture_api_key, irk_capture_ap_password) ..."
if (-not $SecretsPath) {
    $candidates = @(
        (Join-Path $env:USERPROFILE 'Source\private-config\s-10\secrets.yaml'),
        (Join-Path $here 'secrets.yaml')
    )
    foreach ($c in $candidates) { if (Test-Path $c) { $SecretsPath = $c; break } }
}
if (-not $SecretsPath -or -not (Test-Path $SecretsPath)) {
    $SecretsPath = Read-Host 'Full path to your existing secrets.yaml'
}
if (-not (Test-Path $SecretsPath)) { throw "secrets.yaml not found at: $SecretsPath" }
Copy-Item -LiteralPath $SecretsPath -Destination (Join-Path $here 'secrets.yaml') -Force
Write-Host 'Copied local secrets next to configs. Values not printed.'

Step 3 "Compiling DEBUG proxy image ..."
Write-Host 'This takes several minutes. Long quiet stretches with no output are normal - do not interrupt.'
esphome.exe compile atom-lite-dual-proxy-debug.yaml
if ($LASTEXITCODE -ne 0) { throw "Proxy compile failed, exit $LASTEXITCODE" }

Step 4 "USB-flashing proxy image to $Port ..."
Write-Host 'About 1 minute. LED will go dark/blink during flash; that is normal.'
esphome.exe upload atom-lite-dual-proxy-debug.yaml --device $Port
if ($LASTEXITCODE -ne 0) { throw "Proxy USB flash failed, exit $LASTEXITCODE. Try holding the ATOM button while plugging in, then rerun." }

Step 5 "Capturing 60 seconds of serial log to office-proxy-serial.log ..."
Write-Host 'Watch for: reset reason, boot count, heap, Wi-Fi connect, API client connect.'
$logFile = Join-Path $here 'office-proxy-serial.log'
$job = Start-Job -ScriptBlock {
    param($dir, $port, $log)
    Set-Location $dir
    esphome.exe logs atom-lite-dual-proxy-debug.yaml --device $port *>&1 | Out-File -FilePath $log -Encoding utf8
} -ArgumentList $here, $Port, $logFile
for ($i = 60; $i -gt 0; $i -= 10) {
    Write-Host "  logging... $i s left"
    Start-Sleep -Seconds 10
}
Stop-Job $job -ErrorAction SilentlyContinue
Remove-Job $job -Force -ErrorAction SilentlyContinue
Write-Host "Serial log saved: $logFile"

Step 6 "Compiling DEBUG capture image ..."
Write-Host 'Several minutes again, quiet stretches normal - do not interrupt.'
esphome.exe compile atom-lite-dual-capture-debug.yaml
if ($LASTEXITCODE -ne 0) { throw "Capture compile failed, exit $LASTEXITCODE. Proxy debug is live; tell Muse." }

Step 7 "OTA-flashing capture image to irk-capture.local ..."
Write-Host 'Waiting for the ATOM back on Wi-Fi (up to 2 minutes, quiet is normal)...'
$deadline = (Get-Date).AddMinutes(2)
$up = $false
while ((Get-Date) -lt $deadline) {
    if (Test-Connection -ComputerName 'irk-capture.local' -Count 1 -Quiet -ErrorAction SilentlyContinue) { $up = $true; break }
    Start-Sleep -Seconds 5
}
if (-not $up) { throw 'irk-capture.local not answering ping. Proxy debug may still be booting; check LED/HA, then rerun only: esphome.exe upload atom-lite-dual-capture-debug.yaml --device irk-capture.local' }
esphome.exe upload atom-lite-dual-capture-debug.yaml --device irk-capture.local
if ($LASTEXITCODE -ne 0) { throw "Capture OTA failed, exit $LASTEXITCODE. Device is proxy-only debug; tell Muse, send office-proxy-serial.log." }

Write-Host ""
Write-Host 'DONE. Expected: LED solid green, HA Firmware Mode = proxy,' -ForegroundColor Green
Write-Host 'new debug entities Reset Reason / Boot Count / Heap Free visible.'
Write-Host 'Tell Muse it finished and the LED color. Keep office-proxy-serial.log.'
Write-Host 'Button test (later, when Muse says): press = red capture window 5 min, press again = back to proxy.'
