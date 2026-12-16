# ============================================================
# ATOM Lite dual-mode firmware: install both images by OTA
# Run in Windows PowerShell 5.1 on Prometheus or laptop.
# Order matters: proxy image first, capture second.
# Capture's flagless OTA boot returns to proxy at once,
# leaving the pair intact. Capture-first would leave two
# proxy images. Each compile can take several
# minutes with long quiet stretches - wait, do not interrupt.
# Expected end state: green LED, Firmware Mode proxy in HA.
# Button press then opens the 5-minute capture window.
# ============================================================
$ErrorActionPreference = 'Stop'
Write-Host '[1/6] Checking tools...'
if (-not (Get-Command git.exe -ErrorAction SilentlyContinue)) { throw 'git.exe not found.' }
if (-not (Get-Command esphome.exe -ErrorAction SilentlyContinue)) { throw 'esphome.exe not found in PATH.' }

$root = Join-Path $env:USERPROFILE 'Source\ha-irk-enrollment-dual'
Write-Host '[2/6] Cloning or updating atom-dual-mode-custom-proxy branch...'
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
Write-Host '[3/6] Copying local secrets next to ESPHome configs. Values are not printed.'
Copy-Item -LiteralPath $secretsSource -Destination (Join-Path $root 'esphome\secrets.yaml') -Force

Set-Location (Join-Path $root 'esphome')
Write-Host '[4/6] Compiling PROXY image and OTA to irk-capture.local (lands).'
Write-Host 'Long quiet stretches during compile are normal. Do not interrupt.'
esphome.exe run atom-lite-dual-proxy.yaml --device irk-capture.local
if ($LASTEXITCODE -ne 0) { throw "Proxy image OTA failed with exit code $LASTEXITCODE" }

Write-Host '[5/6] Compiling CAPTURE image and OTA to irk-capture.local (lands).'
Write-Host 'Capture install boot returns to proxy at once; that is expected.'
esphome.exe run atom-lite-dual-capture.yaml --device irk-capture.local
if ($LASTEXITCODE -ne 0) { throw "Capture image OTA failed with exit code $LASTEXITCODE. Device is proxy-only; rerun this script." }

Write-Host '[6/6] Done. ATOM should reboot green (proxy mode).'
Write-Host 'Press button: red LED, 5-minute capture window. Press again: back to proxy.'
Write-Host 'Rollback: esphome.exe run atom-lite-irk-capture.yaml --device irk-capture.local'
