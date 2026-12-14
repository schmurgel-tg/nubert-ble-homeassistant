"""Exercise actual config-flow and migration code with HA boundary stubs."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import probatio


ADDRESS = "00:00:00:00:00:01"


def entry(**kwargs):
    values = dict(
        data={"address": ADDRESS}, options={}, title=ADDRESS,
        entry_id="unchanged-entry-id", unique_id=ADDRESS, version=1, minor_version=1, source="user",
    )
    values.update(kwargs)
    return SimpleNamespace(**values)


def flow_hass(*entries):
    def update(target, **changes):
        for key, value in changes.items():
            setattr(target, key, value)

    return SimpleNamespace(
        existing_unique_ids={item.unique_id for item in entries}, data={},
        config_entries=SimpleNamespace(
            async_entries=Mock(return_value=entries), async_update_entry=Mock(side_effect=update),
            async_schedule_reload=Mock(),
        ),
    )


@pytest.mark.parametrize("name,model", [("nubert X-BASE", "xs_7500"), ("nubert X-2 test", "x2")])
def test_discovery_and_confirmation(ha_runtime, name, model):
    async def run():
        flow_module = ha_runtime.load("config_flow")
        flow = flow_module.NubertConfigFlow()
        flow.hass = flow_hass()
        flow.context = {}
        result = await flow.async_step_bluetooth(SimpleNamespace(address=ADDRESS, name=name))
        assert result["step_id"] == "bluetooth_confirm"
        assert result["data_schema"]({}) == {"model": "auto"}
        assert flow.unique_id == ADDRESS
        result = await flow.async_step_bluetooth_confirm({"model": "auto"})
        assert result["data"] == {"address": ADDRESS, "registry_key": ADDRESS, "model": "auto", "ble_name": name}
        assert flow_module.resolve_model("auto", result["title"]).id == model
        assert flow.VERSION == 3
    asyncio.run(run())


def test_unknown_discovery_requires_manual_model_and_accepts_override(ha_runtime):
    async def run():
        module = ha_runtime.load("config_flow")
        flow = module.NubertConfigFlow()
        flow.hass, flow.context = flow_hass(), {}
        await flow.async_step_bluetooth(SimpleNamespace(address=ADDRESS, name="unknown"))
        result = await flow.async_step_bluetooth_confirm({"model": "auto"})
        assert result["errors"] == {"model": "unknown_model"}
        result = await flow.async_step_bluetooth_confirm({"model": "xs_7500"})
        assert result["data"]["model"] == "xs_7500"
        result = await flow.async_step_bluetooth_confirm({"model": "invalid"})
        assert result["errors"] == {"model": "invalid_model"}
    asyncio.run(run())


@pytest.mark.parametrize("name,selection,success", [
    ("nubert X-BASE", "auto", True), (None, "auto", False),
    (None, "xs_7500", True), ("nubert X-BASE", "x2", True),
])
def test_manual_setup(ha_runtime, name, selection, success):
    async def run():
        ha_runtime.bluetooth.async_last_service_info.return_value = SimpleNamespace(name=name) if name else None
        module = ha_runtime.load("config_flow")
        flow = module.NubertConfigFlow()
        flow.hass = flow_hass()
        form = await flow.async_step_user()
        with pytest.raises(probatio.Invalid):
            form["data_schema"]({"address": ADDRESS, "model": "future"})
        result = await flow.async_step_user({"address": ADDRESS, "model": selection})
        assert (result["type"] == "create_entry") is success
        if success:
            assert result["data"] == {
                "address": ADDRESS, "registry_key": ADDRESS, "model": selection, "ble_name": name,
            }
        else:
            assert result["errors"] == {"model": "unknown_model"}
    asyncio.run(run())


def test_duplicate_entry_is_not_recreated(ha_runtime):
    async def run():
        flow = ha_runtime.load("config_flow").NubertConfigFlow()
        flow.hass, flow.context = flow_hass(entry()), {}
        with pytest.raises(RuntimeError, match="already_configured"):
            await flow.async_step_bluetooth(SimpleNamespace(address=ADDRESS, name="nubert X-BASE"))
        with pytest.raises(RuntimeError, match="already_configured"):
            await flow.async_step_user({"address": ADDRESS, "model": "xs_7500"})
    asyncio.run(run())


def test_options_override_retains_other_options_and_enables_reload(ha_runtime):
    async def run():
        flow = ha_runtime.load("config_flow").NubertConfigFlow.async_get_options_flow(entry())
        flow.config_entry = entry(options={"other_option": True})
        form = await flow.async_step_init()
        assert form["data_schema"]({}) == {"model": "auto"}
        for selection in ("xs_7500", "x2", "auto"):
            result = await flow.async_step_init({"model": selection})
            assert result["data"] == {"other_option": True, "model": selection}
        assert flow.automatic_reload is True
        result = await flow.async_step_init({"model": "invalid"})
        assert result["errors"] == {"model": "invalid_model"}
    asyncio.run(run())


@pytest.mark.parametrize("name,title,existing,expected", [
    ("nubert X-BASE", ADDRESS, None, "xs_7500"),
    (None, "nubert X-BASE", None, "xs_7500"),
    (None, "nubert X-2 test", None, "x2"),
    ("nubert X-BASE", "nubert X-2", None, "xs_7500"),
    (None, ADDRESS, None, "auto"),
    ("nubert X-BASE", ADDRESS, "x2", "x2"),
])
def test_migration_preserves_entry_identity_and_data(ha_runtime, name, title, existing, expected):
    async def run():
        integration = ha_runtime.load("integration")
        ha_runtime.bluetooth.async_last_service_info.return_value = SimpleNamespace(name=name) if name else None
        data = {"address": ADDRESS, "other_data": "preserved"}
        if existing:
            data["model"] = existing
        config_entry = entry(title=title, data=data, options={"model": "xs_7500"})

        def update(target, **changes):
            for key, value in changes.items():
                setattr(target, key, value)

        manager = SimpleNamespace(async_update_entry=Mock(side_effect=update))
        hass = SimpleNamespace(config_entries=manager)
        assert await integration.async_migrate_entry(hass, config_entry)
        assert config_entry.data == {**data, "model": expected, "registry_key": ADDRESS}
        assert config_entry.options == {"model": "xs_7500"}
        assert config_entry.version == 3
        assert config_entry.unique_id == ADDRESS
        assert config_entry.entry_id == "unchanged-entry-id"
        assert config_entry.title == title
        assert await integration.async_migrate_entry(hass, config_entry)
        manager.async_update_entry.assert_called_once()
        config_entry.version = 4
        assert not await integration.async_migrate_entry(hass, config_entry)
    asyncio.run(run())


def test_v2_offline_migration_keeps_original_registry_key(ha_runtime):
    integration = ha_runtime.load("integration")
    config_entry = entry(version=2, data={"address": ADDRESS.lower(), "model": "xs_7500"})
    hass = flow_hass(config_entry)
    assert asyncio.run(integration.async_migrate_entry(hass, config_entry))
    assert config_entry.data == {"address": ADDRESS.lower(), "model": "xs_7500", "registry_key": ADDRESS.lower()}
    assert config_entry.version == 3
    assert config_entry.unique_id == ADDRESS
    ha_runtime.bluetooth.async_last_service_info.assert_not_called()


def test_discovery_avoids_duplicate_after_rotation_and_allows_explicit_second_device(ha_runtime):
    async def run():
        name = "nubert X-BASE 1817"
        assigned, different = "00:00:00:00:00:02", "00:00:00:00:00:03"
        existing = entry(title="Living room", data={"address": assigned, "ble_name": name})
        flow_class = ha_runtime.load("config_flow").NubertConfigFlow

        for address, reason in ((assigned, "already_configured"), (different, "reconfigure_existing")):
            flow = flow_class()
            flow.hass, flow.context = flow_hass(existing), {}
            result = await flow.async_step_bluetooth(SimpleNamespace(name=name, address=address))
            assert result == {"type": "abort", "reason": reason}
        flow = flow_class()
        flow.hass = flow_hass(existing)
        ha_runtime.bluetooth.async_last_service_info.return_value = SimpleNamespace(name=name)
        result = await flow.async_step_user({"address": different})
        assert result["type"] == "create_entry"
        assert result["data"]["address"] == different

    asyncio.run(run())


def test_reconfigure_assigns_existing_entry_and_revokes_offline(ha_runtime, proxy_client, monkeypatch):
    async def run():
        name = "nubert X-BASE 1817"
        target = "00:00:00:00:00:02"
        configured = entry(version=3, data={"address": ADDRESS, "registry_key": ADDRESS, "model": "xs_7500"})
        flow = ha_runtime.load("config_flow").NubertConfigFlow()
        flow.reconfigure_entry = configured
        flow.hass = flow_hass(configured)
        proxy = proxy_client()
        proxy.client.read_gatt_char = AsyncMock(return_value=name.encode())
        proxy.client.disconnect = AsyncMock()
        proxy.client.start_notify = AsyncMock()
        proxy.client.write_gatt_char = AsyncMock()
        ha_runtime.bluetooth.async_last_service_info.return_value = SimpleNamespace(name=name)
        ha_runtime.bluetooth.async_ble_device_from_address.return_value = object()
        monkeypatch.setattr(ha_runtime.device_module, "establish_connection", AsyncMock(return_value=proxy.client))

        form = await flow.async_step_reconfigure()
        assert form["data_schema"]({}) == {"name_rediscovery": False}
        assert form["description_placeholders"] == {"address": ADDRESS}
        result = await flow.async_step_reconfigure({"address": target, "name_rediscovery": True})
        assert result["reason"] == "rediscovery_configured"
        assert configured.data == {
            "address": target, "registry_key": ADDRESS, "model": "xs_7500", "ble_name": name, "name_rediscovery": True,
        }
        assert configured.unique_id == ADDRESS
        proxy.client.read_gatt_char.assert_awaited_once()
        proxy.client.disconnect.assert_awaited_once()
        proxy.client.start_notify.assert_not_awaited()
        proxy.client.write_gatt_char.assert_not_awaited()

        ha_runtime.bluetooth.async_last_service_info.return_value = None
        result = await flow.async_step_reconfigure({"name_rediscovery": False})
        assert result["reason"] == "rediscovery_configured"
        assert configured.data["name_rediscovery"] is False
        proxy.client.read_gatt_char.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("name,data,options,expected", [
    ("nubert X-BASE", {"model": "auto"}, {}, "xs_7500"),
    ("nubert X-BASE", {"model": "auto"}, {"model": "x2"}, "x2"),
    (None, {"model": "xs_7500"}, {}, "xs_7500"),
    (None, {"model": "auto"}, {}, None),
])
def test_setup_resolves_model_before_starting_connection(ha_runtime, monkeypatch, name, data, options, expected):
    async def run():
        integration = ha_runtime.load("integration")
        ha_runtime.bluetooth.async_last_service_info.return_value = SimpleNamespace(name=name) if name else None
        device = SimpleNamespace(async_start=AsyncMock())
        factory = Mock(return_value=device)
        monkeypatch.setattr(integration, "NubertDevice", factory)
        hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(async_forward_entry_setups=AsyncMock()))
        config_entry = entry(version=2, data={"address": ADDRESS, **data}, options=options)
        if expected is None:
            with pytest.raises(ha_runtime.ConfigEntryNotReady):
                await integration.async_setup_entry(hass, config_entry)
            factory.assert_not_called()
        else:
            assert await integration.async_setup_entry(hass, config_entry)
            assert factory.call_args.args[2].id == expected
            device.async_start.assert_awaited_once()
    asyncio.run(run())


def test_model_form_serializes_with_ha_validator(ha_runtime):
    module = ha_runtime.load("config_flow")
    # HA supplies a custom serializer for selectors when serializing flow schemas.
    fields = probatio.to_field_list(module._model_schema(), custom_serializer=lambda node: node.serialize())
    assert fields[0]["name"] == "model"
    assert fields[0]["default"] == "auto"
    assert fields[0]["selector"]["select"]["options"] == list(module.MODEL_CHOICES)
    assert fields[0]["selector"]["select"]["translation_key"] == "model"


def test_advertised_name_falls_back_to_ble_device(ha_runtime):
    module = ha_runtime.load("model_config")
    ha_runtime.bluetooth.async_last_service_info.return_value = None
    ha_runtime.bluetooth.async_ble_device_from_address.return_value = SimpleNamespace(name="nubert X-BASE")
    assert module.advertised_name(object(), ADDRESS) == "nubert X-BASE"


def test_migration_rejects_unrecognized_explicit_model(ha_runtime):
    async def run():
        integration = ha_runtime.load("integration")
        manager = SimpleNamespace(async_update_entry=Mock())
        config_entry = entry(data={"address": ADDRESS, "model": "future"})
        assert not await integration.async_migrate_entry(SimpleNamespace(config_entries=manager), config_entry)
        manager.async_update_entry.assert_not_called()
        assert config_entry.version == 1
    asyncio.run(run())
