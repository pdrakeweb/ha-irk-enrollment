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


CAPTURE_YAML = (ESPHOME / "atom-lite-dual-capture.yaml").read_text()
PROXY_YAML = (ESPHOME / "atom-lite-dual-proxy.yaml").read_text()
DUAL_H = (ESPHOME / "components/dual_mode/dual_mode.h").read_text()


def test_capture_window_authorized_and_power_cycle_returns_proxy():
    # Authorization flag set before the partition switch, cleared on
    # every intentional exit, power-cycle capture boot returns proxy.
    assert '"capture_auth"' in DUAL_H
    assert "write_capture_auth_(true)" in DUAL_CPP
    assert "is_power_cycle(reason)" in DUAL_CPP
    assert "power cycle with no authorization flag" in DUAL_CPP
    assert "end_window_and_reboot_" in DUAL_CPP


def test_capture_boot_marks_app_valid_no_silent_rollback():
    # Rollback is enabled in the build; marking valid at authorized
    # capture boot (and in proxy) stops a reboot inside safe_mode's
    # 60 s window from silently rolling back and ending the window.
    assert "esp_ota_mark_app_valid_cancel_rollback" in DUAL_CPP
    assert "MAX_CAPTURE_BOOTS" in DUAL_H


def test_physical_button_guard_and_success_exit():
    # Opening press / held button / bounce cannot end the window:
    # physical + simulated presses go through button_pressed(), the
    # HA toggle bypasses the guard, success uses its own exit path.
    assert "BUTTON_ARM_AFTER_BOOT_MS = 3000" in DUAL_H
    assert "BUTTON_RELEASE_STABLE_MS = 500" in DUAL_H
    assert CAPTURE_YAML.count("button_pressed()") == 2
    assert PROXY_YAML.count("button_pressed()") == 2
    assert "capture_succeeded_and_reboot()" in CAPTURE_YAML
    assert "capture_window: 300s" in CAPTURE_YAML
