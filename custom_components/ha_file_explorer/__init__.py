"""File Explorer for Home Assistant.

The integration registers a native Home Assistant custom panel. The panel is
loaded as an ES module inside the main HA document (no iframe), so it inherits
the active HA theme automatically.
"""
from __future__ import annotations

from pathlib import Path

from homeassistant.components.frontend import (
    async_register_built_in_panel,
    async_remove_panel,
)
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .http_api import DEFAULT_MAX_FILE_SIZE, RUNTIME_KEY, HttpApi
from .manifest import manifest

DOMAIN = manifest.domain
NAME = manifest.name
CONFIG_SCHEMA = cv.deprecated(DOMAIN)

PANEL_TAG = "ha-file-explorer-panel"
WWW_DIR = Path(__file__).parent / "www"

# A versioned prefix changes every module URL when the integration is upgraded,
# so browsers never reuse a stale cached copy of the panel.
STATIC_URL_PATH = f"/{DOMAIN}-assets/{manifest.version}"
PANEL_MODULE_URL = f"{STATIC_URL_PATH}/ha-file-explorer.js"
HTTP_READY_KEY = f"{DOMAIN}_http_ready"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the static panel modules and the HTTP API once."""
    if hass.data.get(HTTP_READY_KEY):
        return True

    # `cache_headers=True` sends `Cache-Control: public, max-age=2678400` (HA's
    # 31-day static default), which is only safe because every URL below carries
    # the integration version. The gzipped Prism grammars rely on it: the panel
    # fetches them and inflates them in the browser, and without cache headers
    # every panel load would re-download them.
    await hass.http.async_register_static_paths(
        [StaticPathConfig(STATIC_URL_PATH, str(WWW_DIR), True)]
    )
    hass.http.register_view(HttpApi)
    hass.data[HTTP_READY_KEY] = True
    return True


def _max_file_size_bytes(entry: ConfigEntry) -> int:
    """The configured ceiling in bytes; the options page stores megabytes."""
    try:
        megabytes = int(
            entry.options.get(
                "max_file_size", DEFAULT_MAX_FILE_SIZE // (1024 * 1024)
            )
        )
    except (TypeError, ValueError):
        return DEFAULT_MAX_FILE_SIZE
    return max(megabytes, 1) * 1024 * 1024


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply a settings change without waiting for a restart."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Register the file explorer as a native HA custom panel."""
    limit = _max_file_size_bytes(entry)
    hass.data[RUNTIME_KEY] = {"max_file_size": limit}
    # aiohttp copies this limit into every new request; HA defaults to 16 MB.
    # The upload handler also sets it per request, this keeps the app default in
    # step so bodies are rejected before they reach the handler.
    hass.http.app._client_max_size = limit
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    async_register_built_in_panel(
        hass,
        component_name="custom",
        sidebar_title=NAME,
        sidebar_icon="mdi:folder",
        frontend_url_path=DOMAIN,
        config={
            "version": manifest.version,
            "documentation": manifest.documentation,
            "_panel_custom": {
                "name": PANEL_TAG,
                "module_url": PANEL_MODULE_URL,
                "embed_iframe": False,
                "trust_external": False,
            },
        },
        require_admin=entry.data.get("require_admin", False),
        update=True,
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Remove the panel when the config entry is unloaded."""
    async_remove_panel(hass, DOMAIN)
    hass.data.pop(RUNTIME_KEY, None)
    return True
