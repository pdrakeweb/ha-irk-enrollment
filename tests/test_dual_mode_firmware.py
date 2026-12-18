"""Static guards for the dual-mode ATOM firmware.

These pin the security-relevant wiring that a YAML or component edit
could silently break: capture advertising off until ceremony, mode
gate present, proxy slots, button long-press guard, no secrets in
the shipped configs, and the proxy override never claiming remote
caching. They read files only; firmware compile is separate.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ESPHOME = ROOT / "esphome"
DUAL_YAML = (ESPHOME / "atom-lite-dual-mode.yaml").read_text()
PROXY_PY = (ESPHOME / "components/bluetooth_proxy/__init__.py").read_text()
PROXY_CPP = (ESPHOME / "components/bluetooth_proxy/bluetooth_proxy.cpp").read_text()
PROXY_H = (ESPHOME / "components/bluetooth_proxy/bluetooth_proxy.h").read_text()
DUAL_CPP = (ESPHOME / "components/dual_mode/dual_mode.cpp").read_text()


def test_capture_advertising_off_until_ceremony():
    assert "start_on_boot: false" in DUAL_YAML
    assert "dual_mode_gate: true" in DUAL_YAML


def test_persisted_mode_and_proxy_slots():
    assert "persisted_mode: true" in DUAL_YAML
    assert "connection_slots: 3" in DUAL_YAML
    assert "active: true" in DUAL_YAML


def test_button_long_press_guard():
    # Short press blinks only; toggle requires the 2 s long press.
    assert "max_length: 1999ms" in DUAL_YAML
    assert "min_length: 2000ms" in DUAL_YAML
    assert DUAL_YAML.count("toggle_mode_and_reboot") >= 3  # button + HA switch/button


def test_led_colors_by_mode():
    assert "green: 100%" in DUAL_YAML
    assert "red: 100%" in DUAL_YAML


def test_secrets_via_secrets_yaml_only():
    for name in (
        "atom-lite-dual-mode.yaml",
        "atom-lite-dual-capture.yaml",
        "atom-lite-dual-proxy.yaml",
    ):
        text = (ESPHOME / name).read_text()
        assert "!secret irk_capture_api_key" in text
        assert "!secret wifi_password" in text


def test_proxy_capture_mode_inert():
    # Feature flags 0 in capture mode, and setup returns before NimBLE.
    assert "return 0;  // capture boot" in PROXY_H
    assert "Capture mode: proxy inert" in PROXY_CPP
    assert "FEATURE_REMOTE_CACHING" not in PROXY_H.split("get_feature_flags")[1].split("}")[0]


def test_bonds_ram_only():
    assert '"CONFIG_BT_NIMBLE_NVS_PERSIST", False' in PROXY_PY
    assert "ble_store_clear()" in PROXY_CPP


def test_mode_contract_consistent():
    # NVS namespace/key agree across dual_mode and the proxy override.
    assert "MODE_NVS_NAMESPACE" in DUAL_CPP
    assert '"irk_dual"' in PROXY_CPP
    assert '"irk_dual"' in (ESPHOME / "components/dual_mode/dual_mode.h").read_text()
    assert "MODE_CAPTURE = 1" in (ESPHOME / "components/dual_mode/dual_mode.h").read_text()


PROXY_YAML = (ESPHOME / "atom-lite-dual-proxy.yaml").read_text()
CAPTURE_YAML = (ESPHOME / "atom-lite-dual-capture.yaml").read_text()
OTA_PS1 = (ESPHOME / "update-dual-mode-ota.ps1").read_text()
STAGE1_DOC = (ROOT / "docs" / "stage1-ota.md").read_text()


def test_ota_protocol_identity_entities_both_images():
    for text in (PROXY_YAML, CAPTURE_YAML):
        assert "firmware_build_id: dev" in text
        assert "build_id: ${firmware_build_id}" in text
        for name in ("Firmware Build", "Running Partition", "Other Partition", "OTA Target Role"):
            assert f'name: "{name}"' in text
        assert "fast_connect: false" in text
        assert "max_connections: 8" in text


def test_stage1_ota_script_sequence_and_guards():
    # Prepare compiles/stages both before any upload; proxy uploads
    # before capture in the documented sequence; hashes gate uploads.
    assert "ValidateSet('Prepare', 'Proxy', 'Capture')" in OTA_PS1
    assert "foreach ($role in @('capture', 'proxy'))" in OTA_PS1
    assert "sequence = @('proxy', 'capture')" in OTA_PS1
    assert "hash mismatch" in OTA_PS1
    assert "--file $image.file" in OTA_PS1
    assert "Do not retry unchanged" in OTA_PS1


def test_stage1_doc_protocol():
    assert "proxy first, then capture" in STAGE1_DOC
    assert "Roles swap slots" in STAGE1_DOC
    assert "Prometheus" in STAGE1_DOC
    assert "USB recovery" in STAGE1_DOC


PREFLIGHT_PY = (ESPHOME / "ota_preflight.py").read_text()


def test_stage1_preflight_enforced_before_upload():
    # Upload phases refuse without fresh HA state and a passing
    # preflight run; preflight invocation precedes the OTA upload.
    assert "HaStateJson is required" in OTA_PS1
    assert "ota_preflight.py" in OTA_PS1
    assert OTA_PS1.index("preflight_start") < OTA_PS1.index("ota_start")
    assert "Preflight sanity checks failed" in OTA_PS1
    for flag in ("AllowDegradedBermuda", "AllowNoRollback", "RollbackManifest",
                 "ExpectedBssid", "ExpectedMac"):
        assert flag in OTA_PS1


def test_preflight_shared_check_list_and_schemas():
    # One shared Stage 1 / Stage 2 definition: HA-state schema,
    # result schema, and every named gate.
    assert "shared Stage 1 / Stage 2" in PREFLIGHT_PY
    assert "shared Stage 1 / Stage 2" in STAGE1_DOC
    for check_name in (
        "ha_reachable", "ha_state_fresh", "no_ha_restart", "ceremony_idle",
        "proxy_mode", "advertising_off", "capture_window_off",
        "bermuda_all_active", "wifi_bssid_expected", "wifi_signal_sane",
        "heap_largest_block_healthy", "heap_free_healthy",
        "heap_min_free_healthy", "boot_count_sane", "reset_reason_sane",
        "rollback_manifest_available", "ota_port_reachable",
        "api_key_matches_device", "device_identity",
        "running_build_is_manifest",
    ):
        assert check_name in PREFLIGHT_PY, check_name
    assert "preflight_summary" in PREFLIGHT_PY
    assert "MIN_HEAP_LARGEST_BLOCK = 32768" in PREFLIGHT_PY
