# ============================================================
# Office Proxy Stage 1 Muse-driven OTA - runs on Prometheus
# over SSH (Windows PowerShell 5.1). Pete does not run this.
#
# Stock ESPHome OTA writes the INACTIVE app partition, so the
# pair update is slot-aware by sequence, not by custom OTA:
#   Prepare: compile + stage + hash BOTH images, write manifest.
#   Proxy:   OTA proxy image from proxy mode. It lands in the
#            capture slot and boots as the new proxy. Capture
#            is temporarily absent after this phase.
#   Capture: OTA capture image from the new proxy. It lands in
#            the old proxy slot; its flagless install boot
#            returns to the new proxy. Pair intact, roles have
#            swapped slots.
# Muse verifies HA state between phases (mode, build id,
# BSSID, heap, Bermuda). Never run Capture before Proxy, and
# never OTA a single image outside this sequence.
# See docs/stage1-ota.md.
# ============================================================
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Prepare', 'Proxy', 'Capture')]
    [string]$Phase,
    [string]$RepoRoot = (Join-Path $env:USERPROFILE 'Source\ha-irk-enrollment'),
    [string]$ArtifactDir = (Join-Path $env:USERPROFILE 'Source\.muse-artifacts\office-proxy-ota'),
    [string]$DeviceHost = 'irk-capture.local',
    [string]$BuildId = '',
    [string]$SecretsPath = '',
    [string]$EspHomeExe = 'esphome.exe',
    [int]$WaitTimeoutSeconds = 240,
    # Preflight sanity gates (shared Stage 1 / Stage 2 protocol, see
    # docs/stage1-ota.md). Proxy/Capture refuse to upload without a
    # fresh HA state document the orchestrator collected, and without
    # ota_preflight.py passing every check, including the API Noise
    # handshake proving the staged secrets match the running image.
    [string]$HaStateJson = '',
    [string[]]$ExpectedBssid = @(),
    [string]$ExpectedMac = '',
    [string]$RollbackManifest = '',
    [switch]$AllowDegradedBermuda,
    [switch]$AllowNoRollback
)
$ErrorActionPreference = 'Stop'

function Emit($event, $data) {
    $payload = [ordered]@{ event = $event; phase = $Phase; utc = [DateTime]::UtcNow.ToString('o') }
    foreach ($k in $data.Keys) { $payload[$k] = $data[$k] }
    Write-Host ('OTA_EVENT ' + ($payload | ConvertTo-Json -Compress))
}
function Require-File($path, $label) {
    if (-not (Test-Path -LiteralPath $path)) { throw "$label not found: $path" }
}
function Test-TcpPort($hostName, $port, $timeoutMs) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect($hostName, $port, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne($timeoutMs)) { return $false }
        $client.EndConnect($async)
        return $client.Connected
    } catch { return $false } finally { $client.Close() }
}
function Wait-DevicePort($label) {
    $deadline = (Get-Date).AddSeconds($WaitTimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-TcpPort $DeviceHost 6053 2000) {
            Emit 'device_api_port_reachable' @{ label = $label; device = $DeviceHost }
            return
        }
        Start-Sleep -Seconds 3
    }
    throw "Device API port 6053 not reachable after $label within $WaitTimeoutSeconds s. Stop; Muse verifies HA before any retry."
}
function Assert-Size($label, $size, $min, $max) {
    if ($size -lt $min -or $size -gt $max) {
        throw "$label size $size outside expected $min-$max - wrong image suspected, nothing uploaded."
    }
}

$espDir = Join-Path $RepoRoot 'esphome'
$buildDir = Join-Path $espDir '.esphome\build\irk-capture\build'
$manifestPath = Join-Path $ArtifactDir 'manifest.json'
Require-File (Join-Path $RepoRoot '.git') 'Repo'
Require-File $espDir 'ESPHome dir'
if (-not (Get-Command $EspHomeExe -ErrorAction SilentlyContinue)) { throw "$EspHomeExe not found in PATH." }
if ($SecretsPath) {
    Require-File $SecretsPath 'Secrets file'
    Copy-Item -LiteralPath $SecretsPath -Destination (Join-Path $espDir 'secrets.yaml') -Force
}
Require-File (Join-Path $espDir 'secrets.yaml') 'esphome\secrets.yaml (pass -SecretsPath; values are never printed)'

if ($Phase -eq 'Prepare') {
    if (-not $BuildId) {
        $BuildId = (git.exe -C $RepoRoot rev-parse --short HEAD).Trim()
        if ($LASTEXITCODE -ne 0 -or -not $BuildId) { throw 'Could not derive BuildId from git HEAD; pass -BuildId.' }
    }
    New-Item -ItemType Directory -Force -Path $ArtifactDir | Out-Null
    Set-Location $espDir
    $staged = @{}
    # Capture first, proxy second: both configs share one ESPHome build
    # directory, so each image is staged out before the next compile.
    foreach ($role in @('capture', 'proxy')) {
        $yaml = "atom-lite-dual-$role.yaml"
        Emit 'compile_start' @{ role = $role; build_id = $BuildId }
        & $EspHomeExe -s firmware_build_id $BuildId compile $yaml
        if ($LASTEXITCODE -ne 0) { throw "$role compile failed with exit code $LASTEXITCODE - nothing uploaded." }
        $otaImage = Join-Path $buildDir 'firmware.ota.bin'
        Require-File $otaImage "$role OTA image"
        $size = (Get-Item -LiteralPath $otaImage).Length
        if ($role -eq 'capture') { Assert-Size 'Capture image' $size 900000 1100000 }
        else { Assert-Size 'Proxy image' $size 1100000 1400000 }
        $dest = Join-Path $ArtifactDir "$role-$BuildId.ota.bin"
        Copy-Item -LiteralPath $otaImage -Destination $dest -Force
        $hash = (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash
        $staged[$role] = [ordered]@{ file = $dest; size = $size; sha256 = $hash; yaml = $yaml }
        Emit 'image_staged' @{ role = $role; size = $size; sha256 = $hash }
    }
    if ($staged.capture.sha256 -eq $staged.proxy.sha256) { throw 'Capture and proxy hashes match - wrong image staged, nothing uploaded.' }
    $head = (git.exe -C $RepoRoot rev-parse HEAD).Trim()
    $manifest = [ordered]@{
        protocol = 1
        build_id = $BuildId
        git_head = $head
        device = $DeviceHost
        prepared_utc = [DateTime]::UtcNow.ToString('o')
        sequence = @('proxy', 'capture')
        images = $staged
    }
    $manifest | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $manifestPath -Encoding UTF8
    Emit 'prepare_complete' @{ build_id = $BuildId; manifest = $manifestPath }
    Write-Host 'Prepared. Muse verifies HA preflight, then runs -Phase Proxy.'
    return
}

Require-File $manifestPath 'Manifest (run -Phase Prepare first)'
$manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
if ($manifest.protocol -ne 1) { throw "Unsupported manifest protocol $($manifest.protocol)." }
if ($BuildId -and $BuildId -ne $manifest.build_id) { throw "BuildId $BuildId does not match manifest $($manifest.build_id)." }
$role = $Phase.ToLowerInvariant()
$image = $manifest.images.$role
Require-File $image.file "$role staged image"
$actualHash = (Get-FileHash -LiteralPath $image.file -Algorithm SHA256).Hash
if ($actualHash -ne $image.sha256) { throw "$role staged image hash mismatch - stop, rerun Prepare." }
if (-not (Test-TcpPort $DeviceHost 6053 3000)) { throw "Device $DeviceHost API port 6053 unreachable before $role OTA - stop, Muse verifies HA." }

# Enforced preflight sanity checks before any upload. The check list
# and HA-state/result schemas are the shared Stage 1 / Stage 2
# protocol (docs/stage1-ota.md); the HA extension must reuse them
# exactly, not a divergent copy.
if (-not $HaStateJson) { throw "HaStateJson is required for $Phase - orchestrator must collect fresh HA state first. Nothing uploaded." }
Require-File $HaStateJson 'HA state document'
$preflight = Join-Path $espDir 'ota_preflight.py'
Require-File $preflight 'Preflight helper'
$pythonExe = Join-Path (Split-Path $EspHomeExe -Parent) 'python.exe'
if (-not (Test-Path -LiteralPath $pythonExe)) { $pythonExe = 'python.exe' }
$preflightArgs = @($preflight, '--phase', $role, '--ha-state', $HaStateJson,
    '--manifest', $manifestPath, '--secrets', (Join-Path $espDir 'secrets.yaml'),
    '--device', $DeviceHost)
foreach ($b in $ExpectedBssid) { $preflightArgs += @('--expected-bssid', $b) }
if ($ExpectedMac) { $preflightArgs += @('--expected-mac', $ExpectedMac) }
if ($RollbackManifest) { $preflightArgs += @('--rollback-manifest', $RollbackManifest) }
if ($AllowDegradedBermuda) { $preflightArgs += '--allow-degraded-bermuda' }
if ($AllowNoRollback) { $preflightArgs += '--allow-no-rollback' }
Emit 'preflight_start' @{ role = $role }
& $pythonExe @preflightArgs
if ($LASTEXITCODE -ne 0) { throw "Preflight sanity checks failed for $role - nothing uploaded. Fix the failed checks; do not bypass." }
Emit 'preflight_passed' @{ role = $role }

Emit 'ota_start' @{ role = $role; build_id = $manifest.build_id; size = $image.size; sha256 = $image.sha256; device = $DeviceHost }
Set-Location $espDir
& $EspHomeExe -s firmware_build_id $manifest.build_id upload $image.yaml --device $DeviceHost --file $image.file
if ($LASTEXITCODE -ne 0) {
    Emit 'ota_failed' @{ role = $role; exit_code = $LASTEXITCODE }
    throw "$role OTA failed with exit code $LASTEXITCODE. Do not retry unchanged; Muse verifies HA state and slot contents first."
}
Emit 'ota_upload_complete' @{ role = $role; build_id = $manifest.build_id }
Wait-DevicePort "$role OTA"
if ($role -eq 'proxy') {
    Write-Host 'New proxy should be running; capture slot currently holds the new proxy. Muse verifies HA, then runs -Phase Capture.'
} else {
    Write-Host 'Capture install boot should return to proxy. Muse verifies HA pair state and Bermuda.'
}
