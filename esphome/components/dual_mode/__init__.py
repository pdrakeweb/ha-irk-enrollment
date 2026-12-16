import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.const import CONF_ID

DEPENDENCIES = ["esp32"]
CODEOWNERS = ["@pdrakeweb"]

CONF_ROLE = "role"
CONF_OTHER_PARTITION = "other_partition"
CONF_CAPTURE_WINDOW = "capture_window"

dual_mode_ns = cg.esphome_ns.namespace("dual_mode")
DualModeComponent = dual_mode_ns.class_("DualModeComponent", cg.Component)

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(DualModeComponent),
        cv.Required(CONF_ROLE): cv.one_of("proxy", "capture", lower=True),
        cv.Optional(CONF_OTHER_PARTITION): cv.string,  # deprecated, ignored
        cv.Optional(CONF_CAPTURE_WINDOW, default="300s"): cv.positive_time_period_seconds,
    }
).extend(cv.COMPONENT_SCHEMA)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    cg.add(var.set_role(config[CONF_ROLE] == "capture"))
    cg.add(var.set_other_partition(config.get(CONF_OTHER_PARTITION, "")))
    cg.add(var.set_capture_window_s(int(config[CONF_CAPTURE_WINDOW].total_seconds)))
