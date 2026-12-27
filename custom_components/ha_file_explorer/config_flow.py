"""Config flow for File Explorer."""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

from .http_api import (
    DEFAULT_MAX_FILE_SIZE,
    MAX_MAX_FILE_SIZE_MB,
    MIN_MAX_FILE_SIZE_MB,
)
from .manifest import manifest

DOMAIN = manifest.domain

DATA_SCHEMA = vol.Schema({vol.Required("require_admin", default=True): bool})

DEFAULT_MAX_FILE_SIZE_MB = DEFAULT_MAX_FILE_SIZE // (1024 * 1024)


def _options_schema(current: dict[str, Any]) -> vol.Schema:
    """The settings page holds one field: the size ceiling.

    It is stored in megabytes, which is what the form asks for; entry setup
    converts it to bytes exactly once. Nothing else belongs here.
    """
    return vol.Schema(
        {
            vol.Required(
                "max_file_size",
                default=current.get("max_file_size", DEFAULT_MAX_FILE_SIZE_MB),
            ): vol.All(
                vol.Coerce(int),
                vol.Range(min=MIN_MAX_FILE_SIZE_MB, max=MAX_MAX_FILE_SIZE_MB),
            ),
        }
    )


class SimpleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a single File Explorer config entry."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step."""
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        if user_input is None:
            return self.async_show_form(step_id="user", data_schema=DATA_SCHEMA)

        return self.async_create_entry(title=manifest.name, data=user_input)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the settings page for an existing entry."""
        return SimpleOptionsFlow()


class SimpleOptionsFlow(OptionsFlow):
    """Settings page: the single size ceiling plus the admin-only switch."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show and store the options."""
        entry = self.config_entry
        current = {
            "max_file_size": entry.options.get(
                "max_file_size", DEFAULT_MAX_FILE_SIZE_MB
            )
        }
        schema = _options_schema(current)

        if user_input is not None:
            try:
                user_input = schema(user_input)
            except vol.Invalid:
                return self.async_show_form(
                    step_id="init",
                    data_schema=schema,
                    errors={"base": "invalid_max_file_size"},
                )
            return self.async_create_entry(title="", data=user_input)

        return self.async_show_form(step_id="init", data_schema=schema)
