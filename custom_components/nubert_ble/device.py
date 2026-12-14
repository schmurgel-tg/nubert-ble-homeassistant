"""Persistent BLE connection and model-aware push state for one Nubert unit."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak_retry_connector import establish_connection

from homeassistant.components import bluetooth
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant

from . import const, diagnostics, protocol
from .notifications import NubertNotifications
from .models import MODEL_XS7500, ModelProfile, PROFILES, UNKNOWN, detect_model
from .rediscovery import async_gatt_name, other_entry_matches, watch_advertisements

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)


@dataclass
class NubertState:
    """Received device state; XS-7500 never substitutes assumed values."""

    volume_db: float | None = None
    muted: bool | None = None
    input_index: int | None = None
    power_on: bool | None = None
    bass_db: float | None = None
    mid_high_db: float | None = None
    balance_db: float | None = None
    highpass_hz: int | None = None
    sub_crossover_hz: int | None = None
    loudness: bool | None = None
    analog_gain: bool | None = None
    preset: int | None = None  # 0 = custom/no active preset on XS-7500
    eq_bands: list[int | None] = field(default_factory=lambda: [None] * const.EQ_BAND_COUNT)
    wide_sound: int | None = None
    channel: int | None = None
    display_content: int | None = None
    display_light: int | None = None
    auto_power: bool | None = None
    available: bool = False


class NubertDevice:
    """Owns the single persistent GATT connection to one Nubert unit.

    The device only accepts one BLE management connection at a time (firmware limitation) -- if
    the official phone app connects, this loop will fail to (re)connect until it disconnects.
    Reconnection uses capped backoff rather than erroring loudly.
    """

    def __init__(
        self, hass: HomeAssistant, address: str, profile: ModelProfile | None = None,
        *, entry: ConfigEntry | None = None,
    ) -> None:
        self.hass = hass
        self.address = address
        self.profile = profile or UNKNOWN
        self._entry = entry
        self._connection_lock = asyncio.Lock()
        self.state = NubertState()
        self._client: BleakClient | None = None
        self._notifications: NubertNotifications | None = None
        self._listeners: list[Callable[[], None]] = []
        self._connection_task: asyncio.Task | None = None
        self._refresh_task: asyncio.Task | None = None
        self._refresh_querying = False
        self._refresh_again = False
        self._refresh_recall_slots: set[int] = set()
        # Values stay visible while pending; only valid RX clears their freshness flag.
        self.pending_status: set[str] = set(self.profile.status_attributes)
        self._stopping = False

    def add_listener(self, callback: Callable[[], None], *, replay: bool = False) -> Callable[[], None]:
        self._listeners.append(callback)
        # Replay the current snapshot, including notifications received during setup.
        if replay:
            callback()

        def remove() -> None:
            self._listeners.remove(callback)

        return remove

    def _notify_listeners(self) -> None:
        for cb in self._listeners:
            cb()

    async def async_start(self) -> None:
        if self.profile.id not in PROFILES:
            raise ValueError("Resolve the speaker model before starting BLE communication")
        self._stopping = False
        self._connection_task = asyncio.create_task(self._connection_loop())

    async def async_stop(self) -> None:
        self._stopping = True
        if self._connection_task:
            self._connection_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._connection_task
            self._connection_task = None

    async def _connection_loop(self) -> None:
        backoff_idx = 0
        while not self._stopping:
            try:
                async with self._connection_lock:
                    self._client = await self._async_connect()
                    if self._client is not None:
                        self.state = NubertState()
                        self.pending_status = set(self.profile.status_attributes)
                        self._notifications = NubertNotifications(self._client, self._handle_indication)
                        await self._notifications.async_start()
                        if not self._client.is_connected:
                            raise ConnectionError("Disconnected while subscribing to Nubert status")
                        self.state.available = True
                        backoff_idx = 0
                        self._notify_listeners()
                        await self.async_refresh_status(delay=0)
                if self._client is not None:
                    while self._client.is_connected and not self._stopping:
                        await asyncio.sleep(5)
            except Exception as err:  # noqa: BLE001 -- must keep retrying regardless of cause
                _LOGGER.debug("Nubert connection attempt failed (%s)", type(err).__name__)
            finally:
                self.state.available = False
                self._notify_listeners()
                async with self._connection_lock:
                    await self._cleanup_connection()
            if not self._stopping:
                await asyncio.sleep(const.RECONNECT_BACKOFF_SECONDS[backoff_idx])
                backoff_idx = min(backoff_idx + 1, len(const.RECONNECT_BACKOFF_SECONDS) - 1)

    async def _async_connect_address(self, address: str) -> BleakClient | None:
        ble_device = bluetooth.async_ble_device_from_address(self.hass, address, connectable=True)
        if ble_device is None:
            return None
        return await establish_connection(BleakClient, ble_device, address, self._disconnected_callback)

    def _rediscovery_name(self) -> str | None:
        if (self.profile.id == MODEL_XS7500 and self._entry is not None
                and self._entry.data.get(const.CONF_NAME_REDISCOVERY)):
            return self._entry.data.get(const.CONF_BLE_NAME)
        return None

    async def _async_connect(self) -> BleakClient | None:
        name = self._rediscovery_name()
        if not name:
            return await self._async_connect_address(self.address)
        try:
            async with asyncio.timeout(const.REDISCOVERY_CONNECT_TIMEOUT):
                client = await self._async_connect_address(self.address)
        except Exception as err:
            _LOGGER.debug("Nubert stored address %s could not connect (%s)", self.address, type(err).__name__)
        else:
            if client is not None:
                return client
        if self._rediscovery_name() != name:
            return None
        return await self._async_rediscover(name)

    async def _async_rediscover(self, name: str) -> BleakClient | None:
        client = None
        adopted = False
        try:
            with watch_advertisements(self.hass, name) as seen:
                await asyncio.sleep(const.REDISCOVERY_OBSERVATION_SECONDS)
                if len(seen) != 1:
                    return None
                address, connectable = next(iter(seen.items()))
                if (not connectable or address == self.address.upper() or self._rediscovery_name() != name
                        or other_entry_matches(self.hass, address, entry=self._entry, name=name)):
                    return None
                async with asyncio.timeout(const.REDISCOVERY_CONNECT_TIMEOUT):
                    client = await self._async_connect_address(address)
                    if client is None or await async_gatt_name(client) != name:
                        return None
                if (len(seen) != 1 or self._rediscovery_name() != name or self._stopping
                        or not client.is_connected
                        or other_entry_matches(self.hass, address, entry=self._entry, name=name)):
                    return None
                self._save_assignment(address, name, True)
                adopted = True
                return client
        finally:
            if client is not None and not adopted:
                await self._async_disconnect(client)

    def _save_assignment(self, address: str, name: str | None, allow: bool) -> None:
        entry = self._entry
        assert entry is not None
        old_address = entry.data[CONF_ADDRESS]
        self.hass.config_entries.async_update_entry(entry, data={
            **entry.data, CONF_ADDRESS: address, const.CONF_NAME_REDISCOVERY: allow,
            const.CONF_BLE_NAME: name,
        })
        self.address = address
        if address.upper() != old_address.upper():
            _LOGGER.info("Reassigned Nubert BLE address from %s to %s", old_address, address)

    async def async_reconfigure(self, address: str, allow: bool) -> str | None:
        """Validate an explicit assignment, or revoke consent even while offline."""
        entry = self._entry
        assert entry is not None
        if not allow and address == self.address.upper():
            self._save_assignment(self.address, entry.data.get(const.CONF_BLE_NAME), False)
            return None
        async with self._connection_lock:
            current = address == self.address.upper()
            client = self._client if self._client is not None and self._client.is_connected else None
            if client is not None and not current:
                return "speaker_connected"
            if other_entry_matches(self.hass, address, entry=entry):
                return "address_in_use"
            saved_name = entry.data.get(const.CONF_BLE_NAME)
            info = bluetooth.async_last_service_info(self.hass, address, connectable=True)
            advertised = info.name if info is not None else None
            probe = None
            try:
                async with asyncio.timeout(const.REDISCOVERY_CONNECT_TIMEOUT):
                    if client is None:
                        probe = client = await self._async_connect_address(address)
                    if client is None:
                        return "cannot_connect"
                    name = await async_gatt_name(client)
                if (detect_model(name) != MODEL_XS7500 or (saved_name and name != saved_name)
                        or (advertised and name != advertised) or (not current and not advertised)):
                    return "device_mismatch"
                if not client.is_connected or self._stopping:
                    return "cannot_connect"
                if other_entry_matches(self.hass, address, entry=entry):
                    return "address_in_use"
                self._save_assignment(address, name, allow)
            except Exception as err:
                _LOGGER.debug("Nubert address validation failed (%s)", type(err).__name__)
                return "cannot_connect"
            finally:
                if probe is not None:
                    await self._async_disconnect(probe)
        return None

    async def _async_disconnect(self, client: BleakClient) -> None:
        try:
            async with asyncio.timeout(const.REDISCOVERY_CONNECT_TIMEOUT):
                await client.disconnect()
        except Exception as err:
            _LOGGER.debug("Nubert disconnect failed (%s)", type(err).__name__)

    async def _cleanup_connection(self) -> None:
        self.pending_status.update(self.profile.status_attributes)
        task, self._refresh_task = self._refresh_task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        self._refresh_querying = False
        self._refresh_again = False
        self._refresh_recall_slots.clear()
        notifications, self._notifications = self._notifications, None
        client, self._client = self._client, None
        try:
            if notifications is not None:
                await notifications.async_stop()
        except Exception as err:  # noqa: BLE001 -- still release the connection
            _LOGGER.debug("Nubert notification cleanup failed (%s)", type(err).__name__)
        finally:
            if client is not None and client.is_connected:
                await self._async_disconnect(client)

    def _disconnected_callback(self, _client: BleakClient) -> None:
        if _client is not self._client:
            return
        if self._notifications is not None:
            self._notifications.disconnected()
        self.state.available = False
        self.pending_status.update(self.profile.status_attributes)
        self._notify_listeners()

    def _handle_indication(self, _sender: BleakGATTCharacteristic, data: bytearray) -> None:
        payload = bytes(data)
        diagnostics.log_received(_LOGGER, payload)
        updates, preset_event = {}, False
        blob = protocol.parse_status_blob(payload)
        if blob is not None:
            updates = self.profile.decode_status_blob(blob)
        elif (eq_bands := protocol.parse_eq_bands_push(payload)) is not None:
            updates = self.profile.decode_status_value(0x10, eq_bands)
        else:
            echo = protocol.parse_echo(payload)
            if echo is not None:
                updates = self.profile.decode_echo(*echo)
                preset_event = echo[0] == 0x0148
        if self._apply_updates(updates, preset_event=preset_event):
            self._notify_listeners()

    async def _prime_status(self) -> None:
        for query in self.profile.status_queries:
            if self._client is None or not self._client.is_connected:
                return
            await self._write_packet(query)
            await asyncio.sleep(0.3)
        if (
            not self.profile.supports(const.OPCODE_EQ_QUERY)
            or self._client is None or not self._client.is_connected
        ):
            return
        await self._write_packet(protocol.encode_write(const.OPCODE_EQ_QUERY, const.EQ_QUERY_TRIGGER))
        await asyncio.sleep(0.3)

    def _request_refresh(self, delay: float = 0.3) -> asyncio.Task:
        """Coalesce startup, manual and confirmed preset refreshes into one read pass."""
        if self._refresh_task is None or self._refresh_task.done():
            self._refresh_recall_slots.clear()
            self._refresh_again = False
            self._refresh_task = asyncio.create_task(self._run_refresh(delay))
            self._refresh_task.add_done_callback(self._refresh_done)
        return self._refresh_task

    @staticmethod
    def _refresh_done(task: asyncio.Task) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            _LOGGER.debug("Nubert status refresh failed (%s)", type(error).__name__)

    async def _run_refresh(self, delay: float) -> None:
        if delay:
            await asyncio.sleep(delay)
        self._refresh_querying = True
        try:
            while True:
                self._refresh_again = False
                self.pending_status.update(self.profile.status_attributes)
                await self._prime_status()
                if not self._refresh_again:
                    break
                await asyncio.sleep(0.3)
        finally:
            self._refresh_querying = False

    async def async_refresh_status(self, *, delay: float = 0.3) -> None:
        """Read the device without writing any cached HA settings back to it."""
        await asyncio.shield(self._request_refresh(delay))

    def _apply_updates(self, updates: dict, *, preset_event: bool = False) -> bool:
        recall = preset_event or (
            self.state.preset is not None and updates.get("preset", self.state.preset) != self.state.preset
        )
        if recall and updates.get("preset") in (1, 2, 3):
            # A recall changes multiple parameters without individual notifications.
            # Duplicate notifications / replies during this read pass must not loop.
            if self._client is not None and self._client.is_connected and not self._stopping:
                idle = self._refresh_task is None or self._refresh_task.done()
                new_event = preset_event and updates["preset"] not in self._refresh_recall_slots
                if idle or new_event:
                    # Preserve the last confirmed snapshot, but do not call it fresh.
                    self.pending_status.update(self.profile.status_attributes)
                    if idle:
                        self._request_refresh()
                    elif self._refresh_querying:
                        # A recall during an initial/in-flight read can invalidate fields
                        # already queried. Do one trailing pass, not one per duplicate echo.
                        self._refresh_again = True
                    self._refresh_recall_slots.add(updates["preset"])
        changed = False
        for attribute, value in updates.items():
            if attribute == "eq_band":
                band_index, band_value = value
                changed |= self.state.eq_bands[band_index] != band_value
                self.state.eq_bands[band_index] = band_value
            else:
                changed |= getattr(self.state, attribute) != value
                setattr(self.state, attribute, value)
                self.pending_status.discard(attribute)
        return changed

    async def _write_packet(self, packet: bytes) -> None:
        if self.profile.id not in PROFILES:
            raise ValueError("Resolve the speaker model before sending BLE packets")
        # This is the single transport write boundary, including status priming. Do
        # not let a future caller bypass the model's destructive-command block.
        if packet not in self.profile.status_queries:
            self.profile.validate_write(int.from_bytes(packet[:2], "little"), packet[2:])
        if self._client is None or not self._client.is_connected:
            raise ConnectionError("Nubert is not connected")
        _LOGGER.debug("TX HEX %s", packet.hex())
        await self._client.write_gatt_char(const.CHAR_UUID, packet, response=True)

    async def async_write(self, opcode: int, payload: bytes = b"") -> None:
        self.profile.validate_write(opcode, payload)
        await self._write_packet(protocol.encode_write(opcode, payload))
        if updates := self.profile.optimistic_updates(opcode, payload):
            for attribute, value in updates.items():
                setattr(self.state, attribute, value)
            self._notify_listeners()
        if opcode == const.OPCODE_PRESET and not self.profile.authoritative_state:
            await self.async_refresh_status()
