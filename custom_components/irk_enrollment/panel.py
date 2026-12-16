"""Admin-only sidebar panel registration for IRK Enrollment.

The panel is a single self-contained web component served from this
integration's www folder. It is registered with require_admin=True, and
every websocket command behind it is admin-only as well; hiding the
sidebar entry is not the security boundary.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import (
    DOMAIN,
    PANEL_ICON,
    PANEL_JS_URL,
    PANEL_TITLE,
    PANEL_URL_PATH,
    PANEL_WEBCOMPONENT,
)

_LOGGER = logging.getLogger(__name__)

_REGISTERED_KEY = f"{DOMAIN}_panel_registered"


async def async_register_panel(hass: HomeAssistant) -> None:
    """Serve the panel JS and register the sidebar panel once."""
    if hass.data.get(_REGISTERED_KEY):
        return
    js_path = Path(__file__).parent / "www" / "irk-enrollment-panel.js"
    # Content-hash the module URL. The unversioned URL let browsers
    # and the HA service worker keep serving a previous panel build
    # after HACS updates; a hash query changes exactly when the JS
    # changes, so no manual hard-refresh is needed.
    js_hash = hashlib.sha256(js_path.read_bytes()).hexdigest()[:12]
    module_url = f"{PANEL_JS_URL}?v={js_hash}"
    await hass.http.async_register_static_paths(
        [StaticPathConfig(PANEL_JS_URL, str(js_path), cache_headers=False)]
    )
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL_PATH,
        webcomponent_name=PANEL_WEBCOMPONENT,
        sidebar_title=PANEL_TITLE,
        sidebar_icon=PANEL_ICON,
        module_url=module_url,
        embed_iframe=False,
        trust_external=False,
        require_admin=True,
    )
    hass.data[_REGISTERED_KEY] = True
    _LOGGER.debug("IRK Enrollment admin panel registered at /%s", PANEL_URL_PATH)


def async_remove_panel(hass: HomeAssistant) -> None:
    """Remove the sidebar panel when the last entry unloads."""
    if hass.data.pop(_REGISTERED_KEY, None):
        frontend.async_remove_panel(hass, PANEL_URL_PATH)
