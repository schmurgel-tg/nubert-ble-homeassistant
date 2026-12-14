"""Observe fresh HA advertisements and perform a read-only Nubert GATT check."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import logging
from typing import TYPE_CHECKING

from homeassistant.components import bluetooth
from homeassistant.const import CONF_ADDRESS

from .const import CHAR_UUID, CONF_BLE_NAME, DOMAIN, SERVICE_UUID

if TYPE_CHECKING:
    from collections.abc import Iterator

    from bleak import BleakClient
    from homeassistant.components.bluetooth import BluetoothChange, BluetoothServiceInfoBleak
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)
_DEVICE_NAME_UUID = "00002a00-0000-1000-8000-00805f9b34fb"


def other_entry_matches(
    hass: HomeAssistant, address: str, *, entry: ConfigEntry | None = None, name: str | None = None
) -> bool:
    """Look for a claimed address or a competing entry with the same name."""
    for other in hass.config_entries.async_entries(DOMAIN):
        if other is entry or other.source == "ignore":
            continue
        if other.data[CONF_ADDRESS].upper() == address.upper():
            return True
        if name and (other.data.get(CONF_BLE_NAME) or other.title) == name:
            return True
    return False


@contextmanager
def watch_advertisements(hass: HomeAssistant, name: str) -> Iterator[dict[str, bool]]:
    """Track matching addresses seen live, including through listen-only scanners."""
    seen: dict[str, bool] = {}
    subscribed: set[str] = set()
    started = bluetooth.MONOTONIC_TIME()
    pattern = name.replace("[", "[[]").replace("*", "[*]").replace("?", "[?]")

    with ExitStack() as cleanup:
        def received(info: BluetoothServiceInfoBleak) -> None:
            if info.time >= started and info.name == name:
                address = info.address.upper()
                seen[address] = seen.get(address, False) or info.connectable
                _LOGGER.debug("Nubert rediscovery saw %s via %s", address, info.source)

        def subscribe(address: str) -> None:
            if address not in subscribed:
                cleanup.callback(bluetooth.async_register_advertisement_callback(hass, received, address))
                subscribed.add(address)

        def discovered(info: BluetoothServiceInfoBleak, _change: BluetoothChange) -> None:
            if info.name == name:
                subscribe(info.address)
                received(info)

        cleanup.callback(bluetooth.async_register_callback(
            hass, discovered, {"connectable": False, "local_name": pattern},
            bluetooth.BluetoothScanningMode.PASSIVE, replay=bluetooth.BluetoothCallbackReplay.DISABLED,
        ))
        for info in bluetooth.async_discovered_service_info(hass, connectable=False):
            if info.name == name:
                subscribe(info.address)
        yield seen


async def async_gatt_name(client: BleakClient) -> str | None:
    """Read the name after checking the Nubert GATT interface."""
    service = client.services.get_service(SERVICE_UUID)
    characteristic = service.get_characteristic(CHAR_UUID) if service is not None else None
    if characteristic is None:
        return None
    properties = characteristic.properties
    if "write" not in properties or not {"notify", "indicate"}.intersection(properties):
        return None
    value = await client.read_gatt_char(_DEVICE_NAME_UUID)
    return value.decode("utf-8").rstrip("\0")
