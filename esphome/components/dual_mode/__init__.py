import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.const import CONF_ID

DEPENDENCIES = ["esp32"]
CODEOWNERS = ["@pdrakeweb"]

CONF_ROLE = "role"
CONF_OTHER_PARTITION = "other_partition"
CONF_CAPTURE_WINDOW = "capture_window"
CONF_PERSISTED_MODE = "persisted_mode"
CONF_BUTTON_PIN = "button_pin"

dual_mode_ns = cg.esphome_ns.namespace("dual_mode")
DualModeComponent = dual_mode_ns.class_("DualModeComponent", cg.Component)


def _validate(config):
    if config[CONF_PERSISTED_MODE]:
        if CONF_ROLE in config or CONF_OTHER_PARTITION in config:
            raise cv.Invalid(
                "persisted_mode reads the mode from NVS; role and "
                "other_partition belong to the two-image partition shape"
            )
    elif CONF_ROLE not in config or CONF_OTHER_PARTITION not in config:
        raise cv.Invalid(
            "dual_mode needs either persisted_mode: true (one image) or "
            "role + other_partition (two-image partition switch)"
        )
    return config


CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(DualModeComponent),
            cv.Optional(CONF_PERSISTED_MODE, default=False): cv.boolean,
            cv.Optional(CONF_ROLE): cv.one_of("proxy", "capture", lower=True),
            cv.Optional(CONF_OTHER_PARTITION): cv.one_of(
                "ota_0", "ota_1", lower=True
            ),
            cv.Optional(
                CONF_CAPTURE_WINDOW, default="300s"
            ): cv.positive_time_period_seconds,
            # Active-low mode button the capture image polls for the
            # release-then-press guard. ATOM Lite: GPIO39.
            cv.Optional(CONF_BUTTON_PIN, default=39): cv.int_range(min=0, max=39),
        }
    ).extend(cv.COMPONENT_SCHEMA),
    _validate,
)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    cg.add(var.set_persisted_mode(config[CONF_PERSISTED_MODE]))
    if not config[CONF_PERSISTED_MODE]:
        cg.add(var.set_role(config[CONF_ROLE] == "capture"))
        cg.add(var.set_other_partition(config[CONF_OTHER_PARTITION]))
    cg.add(
        var.set_capture_window_s(int(config[CONF_CAPTURE_WINDOW].total_seconds))
    )
    cg.add(var.set_button_pin(config[CONF_BUTTON_PIN]))
