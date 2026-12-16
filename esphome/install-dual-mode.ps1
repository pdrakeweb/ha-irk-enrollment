# ============================================================
# ATOM Lite dual-mode firmware: install the one-image build
# Run in Windows PowerShell 5.1 on Prometheus or laptop.
# One image, NVS-persisted mode: green LED = proxy (default),
# red LED = capture. Long-press button (2 s) toggles + reboots.
# Short press only blinks the LED.
# Compile can take several minutes with long quiet stretches -
# wait, do not interrupt.
# Expected end state: green LED, Firmware Mode = proxy in HA,
# Bermuda sees the scanner.
# Rollback:  .\install-dual-mode.ps1 -Rollback
#   installs the two-image partition pair instead (capture
#   first into ota_0, proxy second into ota_1).
# USB recovery: .\install-dual-mode.ps1 -Device COM5
# ============================================================
param(
    [string]$Device = 'irk-capture.local',
    [switch]$Rollback
)
$ErrorActionPreference = 'Stop'
Write-Host '[1/5] Checking tools...'
if (-not (Get-Command git.exe -ErrorAction SilentlyContinue)) { throw 'git.exe not found.' }
if (-not (Get-Command esphome.exe -ErrorAction SilentlyContinue)) { throw 'esphome.exe not found in PATH.' }
esphome.exe version

$root = Join-Path $env:USERPROFILE 'Source\ha-irk-enrollment-dual'
Write-Host '[2/5] Cloning or updating atom-dual-mode-custom-proxy branch...'
if (Test-Path (Join-Path $root '.git')) {
    git.exe -C $root fetch origin atom-dual-mode-custom-proxy
    git.exe -C $root checkout atom-dual-mode-custom-proxy
    git.exe -C $root pull --ff-only
} else {
    git.exe clone --branch atom-dual-mode-custom-proxy https://github.com/pdrakeweb/ha-irk-enrollment.git $root
}

$secretsSource = Join-Path $env:USERPROFILE 'Source\private-config\s-10\secrets.yaml'
if (-not (Test-Path $secretsSource)) {
    $secretsSource = Read-Host 'Path to secrets.yaml containing wifi_ssid, wifi_password, irk_capture_api_key, irk_capture_ap_password'
}
Write-Host '[3/5] Copying local secrets next to ESPHome configs. Values are not printed.'
Copy-Item -LiteralPath $secretsSource -Destination (Join-Path $root 'esphome\secrets.yaml') -Force

Set-Location (Join-Path $root 'esphome')
if ($Rollback) {
    Write-Host '[4/5] ROLLBACK: compiling CAPTURE image, flashing to ota_0 via' $Device
    Write-Host 'Long quiet stretches during compile are normal. Do not interrupt.'
    esphome.exe run atom-lite-dual-capture.yaml --device $Device
    if ($LASTEXITCODE -ne 0) { throw "Capture image flash failed with exit code $LASTEXITCODE" }
    Write-Host '[5/5] ROLLBACK: compiling PROXY image, flashing to ota_1 via' $Device
    Write-Host 'Device is in capture mode until this lands; that is expected.'
    esphome.exe run atom-lite-dual-proxy.yaml --device $Device
    if ($LASTEXITCODE -ne 0) { throw "Proxy image flash failed with exit code $LASTEXITCODE. Device remains in capture mode; rerun with -Rollback." }
    Write-Host 'Done. ATOM should reboot green (proxy). Short button press opens the capture window.'
} else {
    Write-Host '[4/5] Compiling ONE-IMAGE dual-mode firmware and flashing via' $Device
    Write-Host 'First build downloads ESP-IDF and the irk-capture fork; several quiet minutes are normal. Do not interrupt.'
    esphome.exe run atom-lite-dual-mode.yaml --device $Device
    if ($LASTEXITCODE -ne 0) { throw "Dual-mode flash failed with exit code $LASTEXITCODE" }
    Write-Host '[5/5] Done. ATOM should reboot green (proxy mode).'
    Write-Host 'Long-press button 2 s: red LED, capture mode, advertising stays OFF until the ceremony.'
    Write-Host 'Long-press again: back to proxy. Short press only blinks.'
    Write-Host 'Rollback: .\install-dual-mode.ps1 -Rollback'
}
