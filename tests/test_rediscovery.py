"""Exercise the rediscovery loop with HA Bluetooth boundary stubs."""
import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from bleak.exc import BleakError


OLD = "6D:BC:25:CD:94:D2"
NEW = "6A:F5:DE:46:7D:19"
OTHER = "7B:B1:CB:94:C8:58"
NAME = "nubert X-BASE 1817"


@pytest.fixture
def radio(device_module, monkeypatch):
    module = device_module
    bluetooth = module.bluetooth
    opened = asyncio.Event()
    subscriptions = {}
    discoveries = []

    def info(address, *, time=100, source="proxy1", connectable=True):
        return SimpleNamespace(
            name=NAME, address=address, time=time, rssi=-30 if address == OLD else -83,
            source=source, connectable=connectable,
        )

    def register(_hass, callback, matcher, mode, *, replay):
        assert matcher == {"connectable": False, "local_name": NAME}
        assert replay == "disabled"
        discoveries.append(callback)
        opened.set()
        return lambda: discoveries.remove(callback)

    def register_address(_hass, callback, address):
        subscriptions[address] = callback
        return lambda: subscriptions.pop(address)

    def broadcast(address, **kwargs):
        advertisement = info(address, **kwargs)
        if address in subscriptions:
            subscriptions[address](advertisement)
        else:
            for callback in discoveries[:]:
                callback(advertisement, None)

    for key, value in {
        "async_discovered_service_info": Mock(return_value=[info(OLD, time=50), info(OTHER, time=65)]),
        "async_register_callback": register,
        "async_register_advertisement_callback": register_address,
        "MONOTONIC_TIME": lambda: 100,
        "BluetoothScanningMode": SimpleNamespace(PASSIVE="passive"),
        "BluetoothCallbackReplay": SimpleNamespace(DISABLED="disabled"),
    }.items():
        monkeypatch.setattr(bluetooth, key, value, raising=False)

    entry = SimpleNamespace(
        title="Living room", source="user",
        data={"address": OLD, "registry_key": OLD, "name_rediscovery": True, "ble_name": NAME},
    )
    entries = [entry]

    def update(target, *, data):
        target.data = data

    hass = SimpleNamespace(config_entries=SimpleNamespace(
        async_entries=Mock(return_value=entries), async_update_entry=Mock(side_effect=update),
    ))
    service = SimpleNamespace(get_characteristic=Mock(return_value=SimpleNamespace(properties=["notify", "write"])))
    client = SimpleNamespace(
        is_connected=True, services=SimpleNamespace(get_service=Mock(return_value=service)),
        start_notify=AsyncMock(), stop_notify=AsyncMock(), write_gatt_char=AsyncMock(),
        read_gatt_char=AsyncMock(return_value=NAME.encode()), disconnect=AsyncMock(),
    )

    async def connect(_client, _device, address, _callback):
        if address == OLD:
            raise BleakError("stale address still in the HA cache")
        return client

    connect_mock = AsyncMock(side_effect=connect)
    monkeypatch.setattr(module, "establish_connection", connect_mock)
    monkeypatch.setattr(module.const, "REDISCOVERY_OBSERVATION_SECONDS", 0.03)
    device = module.NubertDevice(hass, OLD, module.PROFILES["xs_7500"], entry=entry)
    return SimpleNamespace(
        opened=opened, subscriptions=subscriptions, discoveries=discoveries, broadcast=broadcast,
        entry=entry, entries=entries, device=device, client=client, connect=connect_mock,
    )


def test_stale_address_and_late_candidate_reconnect_before_notifications(radio, monkeypatch, caplog):
    async def run():
        primed = asyncio.Event()

        async def prime():
            assert radio.entry.data["address"] == NEW
            assert radio.entry.data["registry_key"] == OLD
            radio.client.read_gatt_char.assert_awaited_once()
            radio.client.start_notify.assert_awaited_once()
            primed.set()

        monkeypatch.setattr(radio.device, "_prime_status", prime)
        await radio.device.async_start()
        await asyncio.wait_for(radio.opened.wait(), 1)
        assert OLD in radio.subscriptions and OTHER in radio.subscriptions
        radio.broadcast(OLD, time=50)
        radio.broadcast(NEW, source="proxy1")
        radio.broadcast(NEW, source="proxy2")
        await asyncio.wait_for(primed.wait(), 1)
        assert not radio.subscriptions and not radio.discoveries
        assert radio.device.state.available
        assert [call.args[2] for call in radio.connect.await_args_list] == [OLD, NEW]
        radio.broadcast(OTHER)
        assert radio.device.state.available
        assert radio.entry.data["address"] == NEW
        assert any(record.levelno == logging.INFO and OLD in record.message and NEW in record.message
                   for record in caplog.records)
        await radio.device.async_stop()

    with caplog.at_level(logging.DEBUG):
        asyncio.run(run())
    sightings = [record for record in caplog.records if "rediscovery saw" in record.message]
    assert len(sightings) == 2 and all(record.levelno == logging.DEBUG for record in sightings)


@pytest.mark.parametrize("reason", ["ambiguous", "late_conflict", "wrong_name", "timeout", "claimed", "revoked"])
def test_rejected_candidates_do_not_save_subscribe_or_write(radio, device_module, monkeypatch, reason):
    async def run():
        if reason == "wrong_name":
            radio.client.read_gatt_char.return_value = b"nubert X-BASE 9999"
        if reason == "timeout":
            monkeypatch.setattr(device_module.const, "REDISCOVERY_CONNECT_TIMEOUT", 0.02)

        async def read(_uuid):
            if reason == "timeout":
                await asyncio.Event().wait()
            radio.broadcast(OTHER)
            return NAME.encode()

        if reason in {"late_conflict", "timeout"}:
            radio.client.read_gatt_char.side_effect = read
        if reason == "claimed":
            radio.entries.append(SimpleNamespace(data={"address": NEW}, title="Other entry", source="user"))
        connect = asyncio.create_task(radio.device._async_connect())
        await asyncio.wait_for(radio.opened.wait(), 1)
        radio.broadcast(NEW)
        if reason == "ambiguous":
            radio.broadcast(OTHER, connectable=False)
        if reason == "revoked":
            assert await radio.device.async_reconfigure(OLD, False) is None
        if reason == "timeout":
            with pytest.raises(TimeoutError):
                await connect
        else:
            assert await connect is None
        assert radio.entry.data["address"] == OLD
        assert not radio.subscriptions and not radio.discoveries
        if reason in {"late_conflict", "wrong_name", "timeout"}:
            radio.client.disconnect.assert_awaited_once()
        else:
            radio.client.read_gatt_char.assert_not_awaited()
        radio.client.start_notify.assert_not_awaited()
        radio.client.write_gatt_char.assert_not_awaited()

    asyncio.run(run())


def test_unload_removes_callbacks_and_cancels_observation(radio, device_module, monkeypatch):
    async def run():
        monkeypatch.setattr(device_module.const, "REDISCOVERY_OBSERVATION_SECONDS", 60)
        await radio.device.async_start()
        await asyncio.wait_for(radio.opened.wait(), 1)
        radio.broadcast(NEW)
        await asyncio.wait_for(radio.device.async_stop(), 1)
        assert not radio.subscriptions and not radio.discoveries
        assert radio.entry.data["address"] == OLD
        radio.connect.assert_awaited_once()

    asyncio.run(run())
