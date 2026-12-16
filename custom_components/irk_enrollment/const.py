"""Constants for IRK Enrollment."""

DOMAIN = "irk_enrollment"
EVENT_CAPTURED = "esphome.irk_captured"
PRIVATE_BLE_DOMAIN = "private_ble_device"
BERMUDA_DOMAIN = "bermuda"

CONF_DEVICE_ID = "device_id"
CONF_ADVERTISING_SWITCH = "advertising_switch"
CONF_PROFILE_SELECT = "profile_select"
CONF_KEY_ENTITIES = "key_entities"
CONF_AUTO_CREATE_PRIVATE_BLE = "auto_create_private_ble"
CONF_AUTO_DISABLE_KEY_ENTITIES = "auto_disable_key_entities"
CONF_PURGE_AFTER_CAPTURE = "purge_after_capture"
CONF_ADVERTISING_TIMEOUT_MINUTES = "advertising_timeout_minutes"

DEFAULT_ADVERTISING_SWITCH = "switch.irk_capture_ble_advertising"
DEFAULT_PROFILE_SELECT = "select.irk_capture_ble_profile"
DEFAULT_KEY_ENTITIES = [
    "sensor.irk_capture_irk",
    "sensor.irk_capture_device_ble_mac",
    "sensor.irk_capture_esp32_ble_mac",
    "sensor.irk_capture_irk_check",
]
DEFAULT_TIMEOUT_MINUTES = 10

SERVICE_START_CEREMONY = "start_ceremony"
SERVICE_STOP_CEREMONY = "stop_ceremony"

STORAGE_KEY = "irk_enrollment.records"
STORAGE_VERSION = 1
CALIBRATION_STORAGE_KEY = "irk_enrollment.calibration"
CALIBRATION_STORAGE_VERSION = 1

# Room classifier shadow mode (phase 2): Bermuda per-proxy debounced
# distances, classifier display only, Bermuda stays authoritative.
ROOM_TICK_SECONDS = 5
CALIBRATION_SAMPLE_SECONDS = 5
CALIBRATION_DEFAULT_SECONDS = 60

# Admin panel
PANEL_URL_PATH = "irk-enrollment"
PANEL_TITLE = "IRK Enrollment"
PANEL_ICON = "mdi:key-wireless"
PANEL_WEBCOMPONENT = "irk-enrollment-panel"
PANEL_JS_URL = "/irk_enrollment/irk-enrollment-panel.js"

WS_STATUS = "irk_enrollment/status"
WS_START = "irk_enrollment/start_ceremony"
WS_STOP = "irk_enrollment/stop_ceremony"
WS_ENROLLMENTS = "irk_enrollment/enrollments"
WS_LOCATIONS = "irk_enrollment/locations"
WS_CALIBRATION = "irk_enrollment/calibration"
WS_CALIBRATION_START = "irk_enrollment/calibration_start"
WS_CALIBRATION_CANCEL = "irk_enrollment/calibration_cancel"
WS_CALIBRATION_DELETE = "irk_enrollment/calibration_delete"
WS_CALIBRATION_EXPORT = "irk_enrollment/calibration_export"
WS_CALIBRATION_IMPORT = "irk_enrollment/calibration_import"

# Profile change reboots the station. Poll for the advertising switch to
# report a real state again, bounded, before turning advertising on.
STATION_WAIT_TIMEOUT_SECONDS = 90
STATION_WAIT_POLL_SECONDS = 2
