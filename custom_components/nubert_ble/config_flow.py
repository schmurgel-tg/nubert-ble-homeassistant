"""Model discovery and configuration for the Nubert BLE integration."""
from __future__ import annotations

import re
from typing import Any

import probatio

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig, SelectSelectorMode

from .const import CONF_BLE_NAME, CONF_NAME_REDISCOVERY, CONF_REGISTRY_KEY, DOMAIN
from .device import NubertDevice
from .model_config import advertised_name
from .models import CONF_MODEL, MODEL_AUTO, MODEL_CHOICES, MODEL_XS7500, PROFILES, detect_model, resolve_model
from .rediscovery import other_entry_matches

_MAC_ADDRESS = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")


def _model_schema(default: str = MODEL_AUTO) -> probatio.Schema:
    return probatio.Schema({probatio.Required(CONF_MODEL, default=default): SelectSelector(
        SelectSelectorConfig(options=list(MODEL_CHOICES), translation_key="model", mode=SelectSelectorMode.DROPDOWN)
    )})


class NubertConfigFlow(ConfigFlow, domain=DOMAIN):
    """Select a model using the advertised name or an explicit user choice."""

    VERSION = 3

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> NubertOptionsFlow:
        return NubertOptionsFlow()

    def __init__(self) -> None:
        self._discovered_address: str | None = None
        self._discovered_name: str | None = None

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        if abort := self._discovery_abort(discovery_info.address, discovery_info.name):
            return self.async_abort(reason=abort)
        self._discovered_address = discovery_info.address
        self._discovered_name = discovery_info.name or discovery_info.address
        self.context["title_placeholders"] = {"name": self._discovered_name}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if abort := self._discovery_abort(self._discovered_address, self._discovered_name):
                return self.async_abort(reason=abort)
            selection = user_input.get(CONF_MODEL, MODEL_AUTO)
            errors = self._model_errors(selection, self._discovered_name)
            if not errors:
                return self.async_create_entry(
                    title=self._discovered_name or self._discovered_address,
                    data={
                        CONF_ADDRESS: self._discovered_address, CONF_REGISTRY_KEY: self._discovered_address,
                        CONF_MODEL: selection, CONF_BLE_NAME: self._discovered_name,
                    },
                )
        return self.async_show_form(
            step_id="bluetooth_confirm",
            data_schema=_model_schema(),
            errors=errors,
            description_placeholders={"name": self._discovered_name or ""},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            if other_entry_matches(self.hass, address):
                return self.async_abort(reason="already_configured")
            name = advertised_name(self.hass, address)
            selection = user_input.get(CONF_MODEL, MODEL_AUTO)
            errors = self._model_errors(selection, name)
            if not errors:
                return self.async_create_entry(
                    title=name or address, data={
                        CONF_ADDRESS: address, CONF_REGISTRY_KEY: address, CONF_MODEL: selection, CONF_BLE_NAME: name,
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema({
                probatio.Required(CONF_ADDRESS): str, **_model_schema().schema,
            }),
            errors=errors,
        )

    def _discovery_abort(self, address: str, name: str | None) -> str | None:
        if other_entry_matches(self.hass, address):
            return "already_configured"
        if detect_model(name) == MODEL_XS7500 and other_entry_matches(self.hass, address, name=name):
            return "reconfigure_existing"
        return None

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        current_address = entry.data[CONF_ADDRESS]
        selection = entry.options.get(CONF_MODEL, entry.data.get(CONF_MODEL, MODEL_AUTO))
        name = entry.data.get(CONF_BLE_NAME) or advertised_name(self.hass, current_address)
        profile = resolve_model(selection, name, entry.title)
        if profile is not None and profile.id != MODEL_XS7500:
            return self.async_abort(reason="rediscovery_unsupported")

        errors: dict[str, str] = {}
        if user_input is not None:
            address = (user_input.get(CONF_ADDRESS, "").strip() or current_address).upper()
            if not _MAC_ADDRESS.fullmatch(address):
                errors[CONF_ADDRESS] = "invalid_address"
            else:
                running = self.hass.data.get(DOMAIN, {}).get(entry.entry_id)
                device = running or NubertDevice(self.hass, current_address, PROFILES[MODEL_XS7500], entry=entry)
                if error := await device.async_reconfigure(address, user_input[CONF_NAME_REDISCOVERY]):
                    errors["base"] = error
                else:
                    if running is None:
                        self.hass.config_entries.async_schedule_reload(entry.entry_id)
                    return self.async_abort(reason="rediscovery_configured")
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=probatio.Schema({
                probatio.Optional(CONF_ADDRESS): str,
                probatio.Required(CONF_NAME_REDISCOVERY, default=entry.data.get(CONF_NAME_REDISCOVERY, False)): bool,
            }),
            errors=errors,
            description_placeholders={"address": current_address},
        )

    @staticmethod
    def _model_errors(selection: str, name: str | None) -> dict[str, str]:
        if selection not in MODEL_CHOICES:
            return {CONF_MODEL: "invalid_model"}
        if resolve_model(selection, name) is None:
            return {CONF_MODEL: "unknown_model"}
        return {}


class NubertOptionsFlow(OptionsFlowWithReload):
    """Allow overriding an ambiguous or migrated model without replacing the entry."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            selection = user_input[CONF_MODEL]
            if selection not in MODEL_CHOICES:
                errors[CONF_MODEL] = "invalid_model"
            else:
                # Automatic can be saved offline; setup retries until the name is known.
                return self.async_create_entry(
                    title="", data={**self.config_entry.options, CONF_MODEL: selection}
                )
        default = self.config_entry.options.get(
            CONF_MODEL, self.config_entry.data.get(CONF_MODEL, MODEL_AUTO)
        )
        return self.async_show_form(step_id="init", data_schema=_model_schema(default), errors=errors)
