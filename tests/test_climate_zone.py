"""Tests for the zone and hub climate entities.

The project entity had no tests until ``fix/restart-after-stop``; the zone and the
hub had none at all, and they are the entities a user actually commands: a zone
temperature, a fan speed, an on/off. Every one of them is a PATCH to the cloud, so
a wrong field name or a wrong code reaches the installation silently — Home
Assistant reports the value it just wrote and nobody notices.

What is pinned here: which body each command sends, which commands must send
**nothing** (an out-of-range temperature, a fan speed the table lacks, a mode the
options do not offer), and the ``status`` code a zone reads back as its mode.
"""

import asyncio
import os
import sys
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_climate import _install_home_assistant_stubs  # noqa: E402

# Idempotent: test_climate has already installed the same stubs.
_install_home_assistant_stubs()

from custom_components.koolnova import const  # noqa: E402
from custom_components.koolnova.climate import (  # noqa: E402
    KoolnovaHubEntity,
    KoolnovaZoneEntity,
    async_setup_entry,
)
from homeassistant.components.climate import HVACMode  # noqa: E402

ZONE_ID = 5512
STATUS_HEAT = "01"
STATUS_OFF = "02"
STATUS_AUTO = "03"
SPEED_HIGH = "3"


def _make_sensor(**overrides):
    """A zone as the cloud returns it, with the fields the entity reads."""
    sensor = {
        "Room_id": ZONE_ID,
        "Room_Name": "Soggiorno",
        "Room_status": STATUS_OFF,
        "Room_speed": SPEED_HIGH,
        "Room_actual_temp": 20.5,
        "Room_setpoint_temp": 22.0,
        "Room_update_at": "2026-11-29T20:00:00+00:00",
        "Topic_id": 412217,
        "topic_info": {"last_sync": "2026-11-29T20:00:05+00:00"},
    }
    sensor.update(overrides)
    return sensor


class ZoneEntityTestBase(unittest.IsolatedAsyncioTestCase):
    """Builds a zone entity over a coordinator that records the payloads."""

    def _make_entity(self, sensor=None, project_online=True, options=None):
        self.sensor = sensor if sensor is not None else _make_sensor()
        self.coordinator = MagicMock()
        self.coordinator.last_update_success = True
        self.coordinator.data = {
            "projects": [
                {
                    "Topic_id": 412217,
                    "Project_Name": "Casa",
                    "is_online": project_online,
                }
            ],
            "sensors": [self.sensor],
            "hubs": [],
        }
        self.coordinator.async_update_sensor_data = AsyncMock(return_value={"ok": True})

        self.config_entry = MagicMock()
        self.config_entry.entry_id = "test_entry_id"
        self.config_entry.data = {}
        self.config_entry.options = dict(options or {})

        entity = KoolnovaZoneEntity(self.coordinator, self.config_entry, self.sensor)
        entity.hass = MagicMock()
        entity.async_write_ha_state = MagicMock()
        return entity

    def _sent(self):
        """(zone id, body) pairs actually sent to the cloud, in order."""
        return [call.args for call in self.coordinator.async_update_sensor_data.await_args_list]


class ZoneCommandTest(ZoneEntityTestBase):
    """The body each zone command sends, and the ones that must send nothing."""

    async def test_the_temperature_is_rounded_to_the_configured_step(self):
        """21.7 with the default 0.5 step goes out as 21.5, not as 21.7."""
        entity = self._make_entity()

        await entity.async_set_temperature(temperature=21.7)

        self.assertEqual(self._sent(), [(ZONE_ID, {"setpoint_temperature": 21.5})])

    async def test_a_temperature_outside_the_range_is_not_sent(self):
        """The configured min/max is a hard limit, and nothing leaves the house."""
        entity = self._make_entity()

        await entity.async_set_temperature(temperature=30.0)

        self.assertEqual(self._sent(), [], "an out-of-range temperature must not be PATCHed")

    async def test_a_command_without_a_temperature_does_nothing(self):
        """``set_temperature`` with no value (an attribute-only call) is ignored."""
        entity = self._make_entity()

        await entity.async_set_temperature(target_temp_high=25)

        self.assertEqual(self._sent(), [])

    async def test_the_fan_mode_is_sent_as_its_speed_code(self):
        """``high`` is the code ``3``: the entity never sends the label."""
        entity = self._make_entity()

        await entity.async_set_fan_mode("high")

        self.assertEqual(self._sent(), [(ZONE_ID, {"speed": SPEED_HIGH})])

    async def test_an_unknown_fan_mode_is_not_sent(self):
        """A label outside the table is refused instead of sent as garbage."""
        entity = self._make_entity()

        await entity.async_set_fan_mode("turbo")

        self.assertEqual(self._sent(), [])

    async def test_the_hvac_mode_is_sent_as_its_status_code(self):
        """``heat`` is status ``01`` — the zone encoding, not the project ``mode``."""
        entity = self._make_entity(options={const.CONF_ZONE_HVAC_MODES: ["heat", "off"]})

        await entity.async_set_hvac_mode(HVACMode.HEAT)

        self.assertEqual(self._sent(), [(ZONE_ID, {"status": STATUS_HEAT})])

    async def test_a_mode_the_options_do_not_offer_is_not_sent(self):
        """With only off/auto configured, ``heat`` must not reach the cloud."""
        entity = self._make_entity(options={const.CONF_ZONE_HVAC_MODES: ["off", "auto"]})

        await entity.async_set_hvac_mode(HVACMode.HEAT)

        self.assertEqual(self._sent(), [])

    async def test_turn_on_prefers_auto_when_it_is_configured(self):
        """Zones default to off+auto, so ``turn_on`` means status 03."""
        entity = self._make_entity()

        await entity.async_turn_on()

        self.assertEqual(self._sent(), [(ZONE_ID, {"status": STATUS_AUTO})])

    async def test_turn_on_falls_back_to_the_first_running_mode(self):
        """Without auto, the first non-off mode configured is used."""
        entity = self._make_entity(
            options={const.CONF_ZONE_HVAC_MODES: ["off", "cool", "heat"]}
        )

        await entity.async_turn_on()

        self.assertEqual(self._sent(), [(ZONE_ID, {"status": "00"})])

    async def test_turn_off_sends_the_off_status(self):
        """``turn_off`` is status 02, and it is always available."""
        entity = self._make_entity(options={const.CONF_ZONE_HVAC_MODES: ["heat", "off"]})

        await entity.async_turn_off()

        self.assertEqual(self._sent(), [(ZONE_ID, {"status": STATUS_OFF})])

    async def test_a_failed_command_notifies_instead_of_raising(self):
        """A cloud error must not take the entity down: it is logged and notified."""
        entity = self._make_entity()
        self.coordinator.async_update_sensor_data = AsyncMock(
            side_effect=RuntimeError("cloud down")
        )

        with patch("custom_components.koolnova.climate.async_create") as notify:
            await entity.async_set_fan_mode("low")

        notify.assert_called_once()
        self.assertIn("cloud down", notify.call_args.args[1])


class ZoneStateTest(ZoneEntityTestBase):
    """What the zone reads back as its state, and when it is available."""

    async def test_the_status_code_becomes_the_hvac_mode(self):
        """``01`` reads as heat when heat is one of the offered modes."""
        entity = self._make_entity(
            sensor=_make_sensor(Room_status=STATUS_HEAT),
            options={const.CONF_ZONE_HVAC_MODES: ["heat", "off"]},
        )

        self.assertEqual(entity.hvac_mode, HVACMode.HEAT)

    async def test_a_mode_the_options_do_not_offer_reads_as_off(self):
        """A zone running cool on an off/auto installation must not report cool."""
        entity = self._make_entity(sensor=_make_sensor(Room_status="00"))

        self.assertEqual(entity.hvac_mode, HVACMode.OFF)

    async def test_an_unknown_status_code_reads_as_off(self):
        """A code the table lacks is not guessed."""
        entity = self._make_entity(sensor=_make_sensor(Room_status="99"))

        self.assertEqual(entity.hvac_mode, HVACMode.OFF)

    async def test_the_temperatures_come_from_the_sensor(self):
        """Current and target temperature are the sensor fields, not our own state."""
        entity = self._make_entity()

        self.assertEqual(entity.native_current_temperature, 20.5)
        self.assertEqual(entity.native_target_temperature, 22.0)

    async def test_the_fan_speed_code_becomes_its_label(self):
        """``3`` reads as high."""
        entity = self._make_entity()

        self.assertEqual(entity.fan_mode, "high")

    async def test_the_coordinator_data_refreshes_the_sensor(self):
        """A fresh coordinator payload wins over the sensor the entity was built with."""
        entity = self._make_entity()
        self.coordinator.data["sensors"] = [
            _make_sensor(Room_setpoint_temp=24.0, Room_status=STATUS_AUTO)
        ]

        self.assertEqual(entity.native_target_temperature, 24.0)

    async def test_available_requires_the_project_online(self):
        """The zone is unavailable when its project is offline, or the refresh failed."""
        self.assertFalse(self._make_entity(project_online=False).available)

        entity = self._make_entity()
        self.coordinator.last_update_success = False
        self.assertFalse(entity.available, "a failed refresh must mark the zone unavailable")

        entity = self._make_entity()
        self.assertTrue(entity.available)

    async def test_extra_state_attributes_expose_the_raw_codes(self):
        """The raw status/speed stay visible, which is how a user checks the tables."""
        entity = self._make_entity()

        attributes = entity.extra_state_attributes

        self.assertEqual(attributes["room_id"], ZONE_ID)
        self.assertEqual(attributes["room_status_raw"], STATUS_OFF)
        self.assertEqual(attributes["room_speed_raw"], SPEED_HIGH)
        self.assertEqual(attributes["topic_id"], 412217)
        self.assertEqual(
            attributes["system_last_sync"], datetime.fromisoformat("2026-11-29T20:00:05+00:00")
        )

    async def test_an_unparsable_last_sync_is_kept_as_it_is(self):
        """A malformed timestamp is shown verbatim instead of breaking the attributes."""
        entity = self._make_entity(sensor=_make_sensor(topic_info={"last_sync": "not-a-date"}))

        self.assertEqual(entity.extra_state_attributes["system_last_sync"], "not-a-date")

    async def test_a_missing_topic_info_does_not_crash(self):
        """The whole ``topic_info`` block can be absent."""
        entity = self._make_entity(sensor=_make_sensor(topic_info={}))

        self.assertIsNone(entity.extra_state_attributes["system_last_sync"])


class HubEntityTest(unittest.IsolatedAsyncioTestCase):
    """The legacy hub: on/off is ``State``, and the preset is ``Mode``."""

    def _make_entity(self, state=True, mode="auto"):
        self.hub = {"Hub_id": "HUB1", "State": state, "Mode": mode}
        self.coordinator = MagicMock()
        self.coordinator.last_update_success = True
        self.coordinator.data = {"projects": [], "sensors": [], "hubs": [self.hub]}
        self.coordinator.client.set_hub_state = MagicMock(return_value={"state": False, "mode": "manual"})
        self.coordinator.client.set_hub_mode = MagicMock(return_value={"state": True, "mode": "planning"})
        self.coordinator.hass = MagicMock()
        self.coordinator.hass.async_add_executor_job = AsyncMock(
            return_value={"state": False, "mode": "manual"}
        )

        config_entry = MagicMock()
        config_entry.entry_id = "test_entry_id"

        entity = KoolnovaHubEntity(self.coordinator, config_entry, self.hub)
        entity.hass = MagicMock()
        entity.async_write_ha_state = MagicMock()
        return entity

    def _executed(self):
        """(callable, hub id, value) triples handed to the executor, in order."""
        return [call.args for call in self.coordinator.hass.async_add_executor_job.await_args_list]

    async def test_the_hub_state_is_read_from_the_state_field(self):
        """``State`` true reads as auto, false as off."""
        self.assertEqual(self._make_entity(state=True).hvac_mode, HVACMode.AUTO)
        self.assertEqual(self._make_entity(state=False).hvac_mode, HVACMode.OFF)

    async def test_setting_auto_sends_true_and_off_sends_false(self):
        """The cloud takes a boolean, not the HA mode string."""
        entity = self._make_entity()

        await entity.async_set_hvac_mode(HVACMode.AUTO)
        await entity.async_set_hvac_mode(HVACMode.OFF)

        executed = self._executed()
        self.assertEqual(executed[0][1:], ("HUB1", True))
        self.assertEqual(executed[1][1:], ("HUB1", False))

    async def test_turn_on_and_turn_off_delegate_to_the_hvac_mode(self):
        """``turn_on``/``turn_off`` are the auto/off shortcuts, no separate payload."""
        entity = self._make_entity()

        await entity.async_turn_on()
        await entity.async_turn_off()

        executed = self._executed()
        self.assertEqual([call[1:] for call in executed], [("HUB1", True), ("HUB1", False)])

    async def test_the_preset_is_sent_through_its_own_client_call(self):
        """The preset goes to ``set_hub_mode``, not to ``set_hub_state``."""
        entity = self._make_entity()

        await entity.async_set_preset_mode("planning")

        executed = self._executed()
        self.assertEqual(executed[0][1:], ("HUB1", "planning"))
        self.coordinator.client.set_hub_state.assert_not_called()

    async def test_the_cache_follows_the_cloud_response(self):
        """The entity stores what the cloud answered, not what we asked for."""
        entity = self._make_entity()

        await entity.async_set_hvac_mode(HVACMode.OFF)

        self.assertEqual(entity.preset_mode, "manual")
        self.assertEqual(entity.hvac_mode, HVACMode.OFF)
        entity.async_write_ha_state.assert_called_once()

    async def test_a_failed_hub_command_is_logged_not_raised(self):
        """A hub the cloud refuses must not raise into the event loop."""
        entity = self._make_entity()
        self.coordinator.hass.async_add_executor_job = AsyncMock(
            side_effect=RuntimeError("hub offline")
        )

        await entity.async_set_hvac_mode(HVACMode.AUTO)

        entity.async_write_ha_state.assert_not_called()

    async def test_the_preset_modes_are_the_three_the_cloud_knows(self):
        """``manual``, ``auto`` and ``planning``: anything else is not offered."""
        self.assertEqual(self._make_entity().preset_modes, ["manual", "auto", "planning"])


class _FakeCoordinator:
    def __init__(self, data):
        self.data = data
        self.last_update_success = True
        self.listeners = []
        self.hass = MagicMock()

    def async_add_listener(self, callback, context=None):
        self.listeners.append(callback)
        return lambda: self.listeners.remove(callback)

    def refresh(self):
        for callback in list(self.listeners):
            callback()


class HubPlatformSetupTest(unittest.TestCase):
    """Hub entities discovered after startup are added by the coordinator listener."""

    def setUp(self):
        self.added = []
        self.unloads = []
        self.entry = SimpleNamespace(
            entry_id="entry1", async_on_unload=self.unloads.append
        )

    def _setup(self, data):
        coordinator = _FakeCoordinator(data)
        hass = SimpleNamespace(data={"koolnova": {"entry1": coordinator}})
        asyncio.run(
            async_setup_entry(
                hass,
                self.entry,
                lambda entities, **kwargs: self.added.extend(entities),
            )
        )
        return coordinator

    def test_no_hub_entity_until_background_discovery_completes(self):
        coordinator = self._setup({"projects": [], "sensors": [], "hubs": []})
        self.assertEqual(self.added, [])

        coordinator.data["hubs"] = [{"Hub_id": "H1", "State": True, "Mode": "auto"}]
        coordinator.refresh()

        self.assertEqual(
            [entity._attr_unique_id for entity in self.added], ["entry1_hub_H1"]
        )

    def test_hubs_are_not_added_twice_and_new_ones_are_picked_up(self):
        coordinator = self._setup({"projects": [], "sensors": [], "hubs": []})
        coordinator.data["hubs"] = [{"Hub_id": "H1", "State": True, "Mode": "auto"}]
        coordinator.refresh()
        coordinator.refresh()

        coordinator.data["hubs"].append(
            {"Hub_id": "H2", "State": False, "Mode": "manual"}
        )
        coordinator.refresh()

        self.assertEqual(
            sorted(entity._attr_unique_id for entity in self.added),
            ["entry1_hub_H1", "entry1_hub_H2"],
        )

    def test_listener_is_removed_on_unload(self):
        coordinator = self._setup({"projects": [], "sensors": [], "hubs": []})
        self.assertEqual(len(coordinator.listeners), 1)
        self.assertEqual(len(self.unloads), 1)

        self.unloads[0]()

        self.assertEqual(coordinator.listeners, [])


if __name__ == "__main__":
    unittest.main()
