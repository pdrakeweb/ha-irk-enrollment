"""Config flow for IRK Enrollment."""

from __future__ import annotations

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers import selector

from .const import (
    CONF_ADVERTISING_SWITCH,
    CONF_ADVERTISING_TIMEOUT_MINUTES,
    CONF_CAPTURE_TOGGLE_BUTTON,
    CONF_AUTO_CREATE_PRIVATE_BLE,
    CONF_AUTO_DISABLE_KEY_ENTITIES,
    CONF_DEVICE_ID,
    CONF_FIRMWARE_MODE_SENSOR,
    CONF_KEY_ENTITIES,
    CONF_OTA_EXPECTED_BSSIDS,
    CONF_OTA_GITHUB_REPO,
    CONF_OTA_GITHUB_TOKEN,
    CONF_OTA_HOST,
    CONF_OTA_PAIR_DIR,
    CONF_PROFILE_SELECT,
    CONF_PURGE_AFTER_CAPTURE,
    DEFAULT_ADVERTISING_SWITCH,
    DEFAULT_KEY_ENTITIES,
    DEFAULT_PROFILE_SELECT,
    DEFAULT_TIMEOUT_MINUTES,
    DOMAIN,
)
from .core import CONSENT_SCOPE


def _schema(defaults: dict) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(
                CONF_DEVICE_ID, default=defaults.get(CONF_DEVICE_ID)
            ): selector.DeviceSelector(
                selector.DeviceSelectorConfig(integration="esphome")
            ),
            vol.Required(
                CONF_ADVERTISING_SWITCH,
                default=defaults.get(
                    CONF_ADVERTISING_SWITCH, DEFAULT_ADVERTISING_SWITCH
                ),
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="switch")
            ),
            vol.Required(
                CONF_PROFILE_SELECT,
                default=defaults.get(CONF_PROFILE_SELECT, DEFAULT_PROFILE_SELECT),
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="select")
            ),
            vol.Optional(
                CONF_FIRMWARE_MODE_SENSOR,
                default=defaults.get(CONF_FIRMWARE_MODE_SENSOR),
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            ),
            vol.Optional(
                CONF_CAPTURE_TOGGLE_BUTTON,
                default=defaults.get(CONF_CAPTURE_TOGGLE_BUTTON),
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="button")
            ),
            vol.Required(
                CONF_KEY_ENTITIES,
                default=defaults.get(CONF_KEY_ENTITIES, DEFAULT_KEY_ENTITIES),
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", multiple=True)
            ),
            vol.Required(
                CONF_AUTO_CREATE_PRIVATE_BLE,
                default=defaults.get(CONF_AUTO_CREATE_PRIVATE_BLE, True),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_AUTO_DISABLE_KEY_ENTITIES,
                default=defaults.get(CONF_AUTO_DISABLE_KEY_ENTITIES, True),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_PURGE_AFTER_CAPTURE,
                default=defaults.get(CONF_PURGE_AFTER_CAPTURE, True),
            ): selector.BooleanSelector(),
            vol.Optional(
                CONF_OTA_PAIR_DIR,
                default=defaults.get(CONF_OTA_PAIR_DIR),
            ): selector.TextSelector(),
            vol.Optional(
                CONF_OTA_HOST,
                default=defaults.get(CONF_OTA_HOST),
            ): selector.TextSelector(),
            vol.Optional(
                CONF_OTA_EXPECTED_BSSIDS,
                default=defaults.get(CONF_OTA_EXPECTED_BSSIDS),
            ): selector.TextSelector(),
            vol.Optional(
                CONF_OTA_GITHUB_REPO,
                default=defaults.get(CONF_OTA_GITHUB_REPO),
            ): selector.TextSelector(),
            vol.Optional(
                CONF_OTA_GITHUB_TOKEN,
                default=defaults.get(CONF_OTA_GITHUB_TOKEN),
            ): selector.TextSelector(
                selector.TextSelectorConfig(type="password")
            ),
            vol.Required(
                CONF_ADVERTISING_TIMEOUT_MINUTES,
    CONF_CAPTURE_TOGGLE_BUTTON,
                default=defaults.get(
                    CONF_ADVERTISING_TIMEOUT_MINUTES, DEFAULT_TIMEOUT_MINUTES
                ),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=60, step=1, mode="box", unit_of_measurement="min"
                )
            ),
        }
    )


class IrkEnrollmentConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle the config flow."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if user_input is not None:
            return self.async_create_entry(
                title="IRK Enrollment", data=user_input
            )
        return self.async_show_form(
            step_id="user",
            data_schema=_schema({}),
            description_placeholders={"consent_scope": CONSENT_SCOPE},
        )

    @staticmethod
    def async_get_options_flow(config_entry):
        return IrkEnrollmentOptionsFlow(config_entry)


class IrkEnrollmentOptionsFlow(config_entries.OptionsFlow):
    """Handle options."""

    def __init__(self, config_entry) -> None:
        self._entry = config_entry

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        defaults = {**self._entry.data, **self._entry.options}
        return self.async_show_form(step_id="init", data_schema=_schema(defaults))
