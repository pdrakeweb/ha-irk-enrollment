"""Custom NimBLE bluetooth_proxy override for the dual-mode ATOM image.

Drop-in replacement for ESPHome's built-in bluetooth_proxy, loaded via
external_components so the api component's dispatch
(USE_BLUETOOTH_PROXY / USE_BLUETOOTH_PROXY_CONNECTIONS) and DeviceInfo
feature flags keep working unchanged.

Why it exists: ESPHome's stock proxy sits on Bluedroid, irk_capture
needs NimBLE's bond store, and ESP-IDF compiles exactly one host stack
per image. This override implements the HA bluetooth proxy protocol
(advertisement forwarding + active GATT connections, 3 slots) on
NimBLE, the same stack irk_capture uses.

Mode gate: the image boots in proxy mode or capture mode (persisted
in NVS, see dual_mode). In capture mode this component reports zero
feature flags and never touches Bluetooth; irk_capture owns the stack
and no scanning or central connection can run during a ceremony. In
proxy mode irk_capture is gated off and this component initializes
NimBLE itself. The two never operate in the same boot.
"""

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import esp32
from esphome.const import CONF_ACTIVE, CONF_ID

DEPENDENCIES = ["api", "esp32"]
CODEOWNERS = ["@pdrakeweb"]

CONF_CONNECTION_SLOTS = "connection_slots"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_SCAN_WINDOW = "scan_window"
CONF_ACTIVE_SCAN = "active_scan"

bluetooth_proxy_ns = cg.esphome_ns.namespace("bluetooth_proxy")
BluetoothProxy = bluetooth_proxy_ns.class_("BluetoothProxy", cg.Component)

CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(BluetoothProxy),
            # Active GATT connections. This override implements them on
            # NimBLE; active: false keeps advertisement forwarding only.
            cv.Optional(CONF_ACTIVE, default=True): cv.boolean,
            cv.Optional(CONF_CONNECTION_SLOTS, default=3): cv.int_range(
                min=1, max=3
            ),
            # NimBLE scan interval/window in ms. Default is continuous
            # scanning (window == interval), matching a stock proxy.
            cv.Optional(CONF_SCAN_INTERVAL, default=320): cv.int_range(
                min=10, max=10240
            ),
            cv.Optional(CONF_SCAN_WINDOW, default=320): cv.int_range(
                min=10, max=10240
            ),
            # Passive until HA requests active mode at runtime
            # (BluetoothScannerSetModeRequest), same as stock.
            cv.Optional(CONF_ACTIVE_SCAN, default=False): cv.boolean,
        }
    ).extend(cv.COMPONENT_SCHEMA),
    cv.only_with_framework(["esp-idf"]),
)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    cg.add(var.set_active(config[CONF_ACTIVE]))
    cg.add(var.set_scan_params(config[CONF_SCAN_INTERVAL], config[CONF_SCAN_WINDOW]))
    cg.add(var.set_scan_active(config[CONF_ACTIVE_SCAN]))

    cg.add_define("USE_BLUETOOTH_PROXY")
    cg.add_define("BLUETOOTH_PROXY_ADVERTISEMENT_BATCH_SIZE", 16)
    if config[CONF_ACTIVE]:
        cg.add_define("USE_BLUETOOTH_PROXY_CONNECTIONS")
        cg.add_define(
            "BLUETOOTH_PROXY_MAX_CONNECTIONS", config[CONF_CONNECTION_SLOTS]
        )
    else:
        cg.add_define("BLUETOOTH_PROXY_MAX_CONNECTIONS", 0)

    # NimBLE with every role compiled in; the boot mode decides which
    # roles actually run. irk_capture's fork sets the same values, so
    # component codegen order does not matter.
    if hasattr(esp32, "request_bluetooth"):
        esp32.request_bluetooth()
    elif hasattr(esp32, "include_builtin_idf_component"):
        esp32.include_builtin_idf_component("bt")
    esp32.add_idf_sdkconfig_option("CONFIG_BT_ENABLED", True)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_BLUEDROID_ENABLED", False)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_NIMBLE_ENABLED", True)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_NIMBLE_ROLE_CENTRAL", True)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_NIMBLE_ROLE_OBSERVER", True)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_NIMBLE_ROLE_PERIPHERAL", True)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_NIMBLE_ROLE_BROADCASTER", True)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_NIMBLE_SECURITY_ENABLE", True)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_NIMBLE_SM_LEGACY", True)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_NIMBLE_SM_SC", True)
    # Bonds are RAM-only in both modes. Persisting them would leave a
    # captured device's bond (and IRK) in flash between a ceremony and
    # the next boot, which the capture security model forbids. Proxy
    # pairings therefore re-pair after a reboot; documented behavior.
    esp32.add_idf_sdkconfig_option("CONFIG_BT_NIMBLE_NVS_PERSIST", False)
    # 3 proxy slots; capture mode uses 1 of the 3 for its peripheral
    # connection and its state machine still owns exactly one session.
    esp32.add_idf_sdkconfig_option(
        "CONFIG_BT_NIMBLE_MAX_CONNECTIONS", config[CONF_CONNECTION_SLOTS]
    )
    esp32.add_idf_sdkconfig_option("CONFIG_BT_NIMBLE_MAX_BONDS", 8)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_NIMBLE_HOST_TASK_STACK_SIZE", 5120)
