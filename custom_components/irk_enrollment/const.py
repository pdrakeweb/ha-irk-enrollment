"""Constants for IRK Enrollment."""

DOMAIN = "irk_enrollment"
EVENT_CAPTURED = "esphome.irk_captured"
PRIVATE_BLE_DOMAIN = "private_ble_device"
BERMUDA_DOMAIN = "bermuda"

CONF_DEVICE_ID = "device_id"
CONF_ADVERTISING_SWITCH = "advertising_switch"
CONF_PROFILE_SELECT = "profile_select"
CONF_FIRMWARE_MODE_SENSOR = "firmware_mode_sensor"
CONF_CAPTURE_TOGGLE_BUTTON = "capture_toggle_button"
CONF_KEY_ENTITIES = "key_entities"
CONF_AUTO_CREATE_PRIVATE_BLE = "auto_create_private_ble"
CONF_AUTO_DISABLE_KEY_ENTITIES = "auto_disable_key_entities"
CONF_PURGE_AFTER_CAPTURE = "purge_after_capture"
CONF_ADVERTISING_TIMEOUT_MINUTES = "advertising_timeout_minutes"
CONF_OTA_PAIR_DIR = "ota_pair_dir"
CONF_OTA_HOST = "ota_host"
CONF_OTA_EXPECTED_BSSIDS = "ota_expected_bssids"
CONF_OTA_GITHUB_REPO = "ota_github_repo"
CONF_OTA_GITHUB_TOKEN = "ota_github_token"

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
SERVICE_START_CALIBRATION = "start_calibration"
SERVICE_STOP_CALIBRATION = "stop_calibration"
SERVICE_DELETE_CALIBRATION_SESSION = "delete_calibration_session"
SERVICE_REFIT_CLASSIFIER = "refit_classifier"
SERVICE_IMPORT_MAP = "import_map"
SERVICE_EXPORT_MAP = "export_map"
SERVICE_SET_ADJACENCY = "set_adjacency"
SERVICE_GET_ADJACENCY = "get_adjacency"
SERVICE_GET_ROOM_STATE = "get_room_state"
SERVICE_EXPORT_OBSERVATIONS = "export_observations"
SERVICE_GROUND_TRUTH_LABEL = "ground_truth_label"
SERVICE_GROUND_TRUTH_REPORT = "ground_truth_report"
SERVICE_OTA_PREFLIGHT = "ota_preflight"
SERVICE_OTA_UPDATE = "ota_update"
SERVICE_OTA_FETCH_RELEASE = "ota_fetch_release"

STORAGE_KEY = "irk_enrollment.records"
STORAGE_VERSION = 1
CALIBRATION_STORAGE_KEY = "irk_enrollment.calibration"
CALIBRATION_STORAGE_VERSION = 1
LOCATING_STORAGE_KEY = "irk_enrollment.locating"
LOCATING_STORAGE_VERSION = 1
HOUSE_MAP_STORAGE_KEY = "irk_enrollment.house_map"
HOUSE_MAP_STORAGE_VERSION = 1
ROOM_STATE_STORAGE_KEY = "irk_enrollment.room_state"
ROOM_STATE_STORAGE_VERSION = 1
GUIDED_STORAGE_KEY = "irk_enrollment.guided"
GUIDED_STORAGE_VERSION = 1
SELF_CALIBRATION_STORAGE_KEY = "irk_enrollment.self_calibration"
SELF_CALIBRATION_STORAGE_VERSION = 1
GROUND_TRUTH_STORAGE_KEY = "irk_enrollment.ground_truth"
GROUND_TRUTH_STORAGE_VERSION = 1
COLLECTOR_STORAGE_KEY = "irk_enrollment.collector"
COLLECTOR_STORAGE_VERSION = 1
COLLECTOR_SAVE_EVERY_TICKS = 150  # 2 s tick -> save every 5 min

# Room triangulation shadow mode: Bermuda per-proxy debounced
# distances -> spot Bayes -> HMM belief/event layer. Bermuda stays
# authoritative; sensors/events are experimental shadow output.
ROOM_TICK_SECONDS = 2
CALIBRATION_SAMPLE_SECONDS = 5
CALIBRATION_DEFAULT_SECONDS = 60
# A proxy is "online" (absent evidence allowed) only while some
# tracked device was heard by it, or its Bermuda entity reported,
# within this window. Stale heartbeat gates the absent term off.
PROXY_ONLINE_SECONDS = 90
# Bump on classifier-model changes so observation-log replay can
# tell model generations apart (0.21.0: outlier weight 0.10,
# symmetric proxy-location log-odds, offline-proxy retention).
PARAMS_VERSION = (
    "0.21.0/hmm-2/debounce-log-2/spot-bayes-2/geometry-prior-1"
    "/proxy-location-2/retention-1/recency-1"
)
BUS_EVENT = "irk_enrollment_event"
PLATFORMS = ["sensor", "event"]

# Admin panel
PANEL_URL_PATH = "irk-enrollment"
PANEL_TITLE = "IRK Enrollment"
PANEL_ICON = "mdi:key-wireless"
PANEL_WEBCOMPONENT = "irk-enrollment-panel"
PANEL_JS_URL = "/irk_enrollment/irk-enrollment-panel.js"

WS_STATUS = "irk_enrollment/status"
WS_START = "irk_enrollment/start_ceremony"
WS_STOP = "irk_enrollment/stop_ceremony"
WS_RETRY_VALIDATION = "irk_enrollment/retry_validation"
WS_ENROLLMENTS = "irk_enrollment/enrollments"
WS_LOCATIONS = "irk_enrollment/locations"
WS_CALIBRATION = "irk_enrollment/calibration"
WS_CALIBRATION_START = "irk_enrollment/calibration_start"
WS_CALIBRATION_CANCEL = "irk_enrollment/calibration_cancel"
WS_CALIBRATION_DELETE = "irk_enrollment/calibration_delete"
WS_CALIBRATION_EXPORT = "irk_enrollment/calibration_export"
WS_CALIBRATION_IMPORT = "irk_enrollment/calibration_import"
WS_LOCATING = "irk_enrollment/locating"
WS_LOCATING_SAVE = "irk_enrollment/locating_save"
WS_MAP_EXPORT = "irk_enrollment/map_export"
WS_MAP_IMPORT = "irk_enrollment/map_import"
WS_ROOM_STATE = "irk_enrollment/room_state"
WS_PROXY_HEALTH = "irk_enrollment/proxy_health"
WS_FIND_DEVICES = "irk_enrollment/find_devices"
WS_NOTIFICATIONS = "irk_enrollment/notifications"
WS_NOTIFICATIONS_SAVE = "irk_enrollment/notifications_save"
NOTIFICATIONS_STORAGE_KEY = "irk_enrollment.notifications"
NOTIFICATIONS_STORAGE_VERSION = 1
WS_GUIDED = "irk_enrollment/guided"
WS_GUIDED_START = "irk_enrollment/guided_start"
WS_GUIDED_ACTION = "irk_enrollment/guided_action"
WS_GUIDED_THRESHOLDS = "irk_enrollment/guided_thresholds"
WS_GUIDED_EXPORT = "irk_enrollment/guided_export"
WS_SELF_CALIBRATION = "irk_enrollment/self_calibration"
WS_SELF_CALIBRATION_SAVE = "irk_enrollment/self_calibration_save"
WS_SELF_CALIBRATION_BATCH = "irk_enrollment/self_calibration_batch"
WS_SELF_CALIBRATION_PROMOTE = "irk_enrollment/self_calibration_promote"
WS_SELF_CALIBRATION_CLEAR = "irk_enrollment/self_calibration_clear"
WS_GROUND_TRUTH = "irk_enrollment/ground_truth"
WS_GROUND_TRUTH_LABEL = "irk_enrollment/ground_truth_label"
WS_GROUND_TRUTH_REPORT = "irk_enrollment/ground_truth_report"
WS_GROUND_TRUTH_APPLY = "irk_enrollment/ground_truth_apply"
WS_CONFIRMATION = "irk_enrollment/calibration_confirmation"
WS_CONFIRMATION_SAVE = "irk_enrollment/calibration_confirmation_save"
WS_OTA_STATUS = "irk_enrollment/ota_status"
WS_OTA_PREFLIGHT = "irk_enrollment/ota_preflight"
WS_OTA_START = "irk_enrollment/ota_start"
WS_OTA_FETCH_RELEASE = "irk_enrollment/ota_fetch_release"

# Wizard station switch: toggle proxy->capture, wait for HA attach,
# set profile (may reboot), turn advertising on. Bounded poll.
STATION_WAIT_TIMEOUT_SECONDS = 150
STATION_WAIT_POLL_SECONDS = 2
