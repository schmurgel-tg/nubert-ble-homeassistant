"""The Nubert BLE integration."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import CONF_BLE_NAME, CONF_REGISTRY_KEY, DOMAIN
from .device import NubertDevice
from .model_config import advertised_name
from .models import CONF_MODEL, MODEL_AUTO, MODEL_CHOICES, migrate_model_data, resolve_model

PLATFORMS: list[Platform] = [
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.BUTTON,
]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    selection = entry.options.get(CONF_MODEL, entry.data.get(CONF_MODEL, MODEL_AUTO))
    name = entry.data.get(CONF_BLE_NAME) or advertised_name(hass, entry.data[CONF_ADDRESS])
    profile = resolve_model(selection, name, entry.title)
    if profile is None:
        raise ConfigEntryNotReady(translation_domain=DOMAIN, translation_key="unknown_model")
    device = NubertDevice(hass, entry.data[CONF_ADDRESS], profile, entry=entry)
    await device.async_start()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = device
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Keep the original registry key when the connection address later changes."""
    if entry.version > 3:
        return False
    data = dict(entry.data)
    if entry.version == 1:
        data = migrate_model_data(
            entry.data, entry.title, advertised_name(hass, entry.data[CONF_ADDRESS])
        )
        if data[CONF_MODEL] not in MODEL_CHOICES:
            return False
    if entry.version < 3:
        data[CONF_REGISTRY_KEY] = data[CONF_ADDRESS]
        hass.config_entries.async_update_entry(entry, data=data, version=3, minor_version=1)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        device: NubertDevice = hass.data[DOMAIN].pop(entry.entry_id)
        await device.async_stop()
    return unload_ok
