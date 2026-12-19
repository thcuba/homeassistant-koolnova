"""Tests for the Koolnova coordinator.

Home Assistant is not installed in CI, so module-level stubs are registered
before any ``custom_components.koolnova`` import touches ``__init__.py`` or
``coordinator.py`` (both depend on HA symbols).
"""

import importlib.util
import sys
import types
import unittest
import asyncio
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parent


def _install_home_assistant_stubs():
    """Register minimal stubs for every HA symbol that the package init and
    coordinator need, so these tests can run without Home Assistant installed."""
    if "homeassistant.core" in sys.modules:
        return

    # ---- homeassistant.config_entries ----
    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = MagicMock

    # ---- homeassistant.core ----
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = MagicMock

    # ---- homeassistant.exceptions ----
    exceptions = types.ModuleType("homeassistant.exceptions")
    exceptions.ConfigEntryAuthFailed = type("ConfigEntryAuthFailed", (Exception,), {})

    # ---- homeassistant.helpers.update_coordinator ----
    class _DataUpdateCoordinator:
        """Minimal stand-in so KoolnovaDataUpdateCoordinator.__init__ can
        call super().__init__(hass, logger, **kwargs) without going through
        MagicMock's spec machinery."""
        def __init__(self, hass, logger, **kwargs):
            self.hass = hass
            self.update_interval = kwargs.get("update_interval")
            self.data = {}

    uc = types.ModuleType("homeassistant.helpers.update_coordinator")
    uc.DataUpdateCoordinator = _DataUpdateCoordinator
    uc.UpdateFailed = type("UpdateFailed", (Exception,), {})

    # ---- homeassistant.const ----
    ha_const = types.ModuleType("homeassistant.const")
    ha_const.Platform = MagicMock

    # ---- homeassistant.components.climate (same stub as test_const.py) ----
    from enum import StrEnum

    class HVACMode(StrEnum):
        OFF = "off"
        HEAT = "heat"
        COOL = "cool"
        HEAT_COOL = "heat_cool"
        AUTO = "auto"
        DRY = "dry"
        FAN_ONLY = "fan_only"

    climate = types.ModuleType("homeassistant.components.climate")
    climate.HVACMode = HVACMode
    climate.FAN_LOW = "low"
    climate.FAN_MEDIUM = "medium"
    climate.FAN_HIGH = "high"
    climate.FAN_AUTO = "auto"

    # ---- Wire the package tree ----
    ha = types.ModuleType("homeassistant")
    ha.const = ha_const
    ha.config_entries = config_entries
    ha.core = core
    ha.exceptions = exceptions

    components = types.ModuleType("homeassistant.components")
    components.climate = climate

    helpers = types.ModuleType("homeassistant.helpers")
    helpers.update_coordinator = uc

    ha.components = components
    ha.helpers = helpers

    sys.modules["homeassistant"] = ha
    sys.modules["homeassistant.const"] = ha_const
    sys.modules["homeassistant.config_entries"] = config_entries
    sys.modules["homeassistant.core"] = core
    sys.modules["homeassistant.exceptions"] = exceptions
    sys.modules["homeassistant.components"] = components
    sys.modules["homeassistant.components.climate"] = climate
    sys.modules["homeassistant.helpers"] = helpers
    sys.modules["homeassistant.helpers.update_coordinator"] = uc


_install_home_assistant_stubs()

# ── Add custom_components to sys.path and import via importlib so that    ─
#    relative imports within the koolnova package resolve correctly.
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "custom_components"))

# ├─ Load koolnova_api submodules in dependency order (coordinator depends on
#    them via relative imports).  importlib.import_module sets up __package__
#    and sys.modules properly for dotted names.
for mod_name in [
    "custom_components.koolnova.koolnova_api.exceptions",
    "custom_components.koolnova.koolnova_api.const",
    "custom_components.koolnova.koolnova_api.session",
    "custom_components.koolnova.koolnova_api.client",
]:
    importlib.import_module(mod_name)

# ├─ Load integration const, then coordinator (before __init__.py)
const = importlib.import_module("custom_components.koolnova.const")
coordinator = importlib.import_module("custom_components.koolnova.coordinator")

# ── Symbols used by test methods ──────────────────────────────────────────
KoolnovaDataUpdateCoordinator = coordinator.KoolnovaDataUpdateCoordinator
CONF_UPDATE_INTERVAL = const.CONF_UPDATE_INTERVAL
DEFAULT_UPDATE_INTERVAL = const.DEFAULT_UPDATE_INTERVAL


class TestKoolnovaCoordinator(unittest.TestCase):
    def setUp(self):
        self.hass = MagicMock()
        self.config_entry = MagicMock()
        self.config_entry.data = {
            "email": "test@example.com",
            "password": "password",
            CONF_UPDATE_INTERVAL: 60,
        }
        self.config_entry.options = {
            CONF_UPDATE_INTERVAL: 70,
        }
        self.config_entry.entry_id = "test_entry_id"

    def test_update_interval_initialization(self):
        """Test that the update interval is initialized from options."""
        coordinator_instance = KoolnovaDataUpdateCoordinator(self.hass, self.config_entry)
        self.assertEqual(coordinator_instance.update_interval, timedelta(seconds=70))

    def test_async_options_updated_changes_interval(self):
        """Test that async_options_updated correctly changes the update interval."""
        coordinator_instance = KoolnovaDataUpdateCoordinator(self.hass, self.config_entry)

        # Change options to a different interval
        self.config_entry.options = {
            CONF_UPDATE_INTERVAL: 80,
            "project_update_frequency": 20,
        }

        # Call async_options_updated using existing event loop
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(coordinator_instance.async_options_updated())
        finally:
            loop.close()

        self.assertEqual(coordinator_instance.update_interval, timedelta(seconds=80))
        self.assertEqual(coordinator_instance._project_update_frequency, 20)

    def test_the_devices_fallback_carries_the_topic_modes(self):
        """`topics/sensors/` has no `configurations`, but the devices payload does.

        Without this the entity would go back to "nothing known" every time the
        fallback path is taken, and stop narrowing the offered modes.
        """
        from unittest.mock import patch

        coordinator_instance = KoolnovaDataUpdateCoordinator(self.hass, self.config_entry)
        devices = [
            {
                "project_name": "Home",
                "sensor": {
                    "id": 7,
                    "name": "Living room",
                    "status": "00",
                    "topic_info": {
                        "id": 42,
                        "name": "Main topic",
                        "mode": "1",
                        "is_stop": False,
                        "configurations": [
                            {"key": "TopicExtra", "value": "x"},
                            {"key": "TopicModes", "value": "0110011"},
                        ],
                    },
                },
            }
        ]

        with patch.object(
            coordinator_instance.client, "get_devices", return_value=devices
        ), patch.object(
            KoolnovaDataUpdateCoordinator, "_fetch_hubs", return_value=[]
        ):
            data = coordinator_instance._fetch_data_fallback()

        self.assertEqual(data["projects"][0]["Topic_modes"], "0110011")

    def test_the_devices_fallback_tolerates_missing_topic_modes(self):
        from unittest.mock import patch

        coordinator_instance = KoolnovaDataUpdateCoordinator(self.hass, self.config_entry)
        devices = [
            {
                "project_name": "Home",
                "sensor": {
                    "id": 7,
                    "name": "Living room",
                    "topic_info": {"id": 42, "mode": "1"},
                },
            }
        ]

        with patch.object(
            coordinator_instance.client, "get_devices", return_value=devices
        ), patch.object(
            KoolnovaDataUpdateCoordinator, "_fetch_hubs", return_value=[]
        ):
            data = coordinator_instance._fetch_data_fallback()

        self.assertIsNone(data["projects"][0]["Topic_modes"])


class TestHubDiscoveryOffStartupPath(unittest.IsolatedAsyncioTestCase):
    """Hub discovery runs in the background, not during initial setup."""

    def setUp(self):
        self.hass = MagicMock()
        self.config_entry = MagicMock()
        self.config_entry.data = {
            "email": "test@example.com",
            "password": "password",
            CONF_UPDATE_INTERVAL: 60,
        }
        self.config_entry.options = {}
        self.config_entry.entry_id = "test_entry_id"
        self.coordinator = KoolnovaDataUpdateCoordinator(
            self.hass, self.config_entry
        )

    async def _run_in_executor(self, func, *args):
        return func(*args)

    def test_initial_fetch_skips_hubs_and_keeps_cached_ones(self):
        self.coordinator.data = {
            "projects": [],
            "sensors": [],
            "hubs": [{"Hub_id": "KEEP"}],
        }
        with patch.object(
            self.coordinator.client, "get_project", return_value=[{"Topic_id": 1}]
        ), patch.object(
            self.coordinator.client, "get_sensors", return_value=[{"Room_id": 2}]
        ), patch.object(self.coordinator, "_fetch_hubs") as fetch_hubs:
            data = self.coordinator._fetch_data(include_hubs=False)

        fetch_hubs.assert_not_called()
        self.assertEqual(data["hubs"], [{"Hub_id": "KEEP"}])

    def test_full_fetch_still_refreshes_hubs(self):
        hubs = [{"Hub_id": "H1", "State": True, "Mode": "auto"}]
        with patch.object(
            self.coordinator.client, "get_project", return_value=[]
        ), patch.object(
            self.coordinator.client, "get_sensors", return_value=[]
        ), patch.object(
            self.coordinator, "_fetch_hubs", return_value=hubs
        ) as fetch_hubs:
            data = self.coordinator._fetch_data(include_hubs=True)

        fetch_hubs.assert_called_once()
        self.assertEqual(data["hubs"], hubs)

    def test_devices_fallback_does_not_repeat_hub_discovery(self):
        self.coordinator.data = {
            "projects": [],
            "sensors": [],
            "hubs": [{"Hub_id": "KEEP"}],
        }
        devices = [
            {
                "project_name": "Home",
                "sensor": {
                    "id": 7,
                    "name": "Living room",
                    "topic_info": {"id": 42, "mode": "1"},
                },
            }
        ]
        with patch.object(
            self.coordinator.client, "get_devices", return_value=devices
        ), patch.object(self.coordinator, "_fetch_hubs") as fetch_hubs:
            data = self.coordinator._fetch_data_fallback()

        fetch_hubs.assert_not_called()
        self.assertEqual(data["hubs"], [{"Hub_id": "KEEP"}])

    async def test_initial_update_fetches_only_projects_and_sensors(self):
        self.coordinator.data = {"projects": [], "sensors": [], "hubs": []}
        self.coordinator.hass.async_add_executor_job = AsyncMock(
            side_effect=self._run_in_executor
        )
        with patch.object(
            self.coordinator,
            "_fetch_data",
            return_value={"projects": [], "sensors": [], "hubs": []},
        ) as fetch_data:
            await self.coordinator._async_update_data()

        fetch_data.assert_called_once_with(False)

    async def test_background_discovery_updates_data_and_notifies_once(self):
        self.coordinator.hass.async_add_executor_job = AsyncMock(
            side_effect=self._run_in_executor
        )
        self.coordinator.async_update_listeners = MagicMock()
        hubs = [{"Hub_id": "H1", "State": True, "Mode": "auto"}]
        with patch.object(
            self.coordinator, "_fetch_hubs", return_value=hubs
        ) as fetch_hubs:
            await self.coordinator.async_discover_hubs()
            await self.coordinator.async_discover_hubs()

        fetch_hubs.assert_called_once()
        self.assertEqual(self.coordinator.data["hubs"], hubs)
        self.coordinator.async_update_listeners.assert_called_once()

    async def test_background_discovery_failure_does_not_raise_or_notify(self):
        self.coordinator.hass.async_add_executor_job = AsyncMock(
            side_effect=self._run_in_executor
        )
        self.coordinator.async_update_listeners = MagicMock()
        with patch.object(
            self.coordinator, "_fetch_hubs", side_effect=RuntimeError("offline")
        ):
            await self.coordinator.async_discover_hubs()

        self.assertEqual(self.coordinator.data["hubs"], [])
        self.coordinator.async_update_listeners.assert_not_called()


class TestRequestTimeout(unittest.TestCase):
    """The timeout option must always reach the HTTP session as a sane float."""

    def test_defaults_when_unset(self):
        self.assertEqual(
            KoolnovaDataUpdateCoordinator._get_request_timeout({}, {}),
            const.DEFAULT_REQUEST_TIMEOUT,
        )

    def test_options_win_over_data(self):
        self.assertEqual(
            KoolnovaDataUpdateCoordinator._get_request_timeout(
                {const.CONF_REQUEST_TIMEOUT: 60}, {const.CONF_REQUEST_TIMEOUT: 90}
            ),
            90.0,
        )

    def test_falls_back_to_data_when_option_missing(self):
        self.assertEqual(
            KoolnovaDataUpdateCoordinator._get_request_timeout(
                {const.CONF_REQUEST_TIMEOUT: 60}, {}
            ),
            60.0,
        )

    def test_string_value_is_coerced(self):
        self.assertEqual(
            KoolnovaDataUpdateCoordinator._get_request_timeout(
                {}, {const.CONF_REQUEST_TIMEOUT: "75"}
            ),
            75.0,
        )

    def test_clamped_to_allowed_range(self):
        self.assertEqual(
            KoolnovaDataUpdateCoordinator._get_request_timeout(
                {}, {const.CONF_REQUEST_TIMEOUT: 1}
            ),
            float(const.MIN_REQUEST_TIMEOUT),
        )
        self.assertEqual(
            KoolnovaDataUpdateCoordinator._get_request_timeout(
                {}, {const.CONF_REQUEST_TIMEOUT: 9999}
            ),
            float(const.MAX_REQUEST_TIMEOUT),
        )

    def test_invalid_value_uses_default(self):
        for invalid in ("not-a-number", None, [1]):
            with self.subTest(invalid=invalid):
                self.assertEqual(
                    KoolnovaDataUpdateCoordinator._get_request_timeout(
                        {}, {const.CONF_REQUEST_TIMEOUT: invalid}
                    ),
                    const.DEFAULT_REQUEST_TIMEOUT,
                )

    def test_client_receives_resolved_timeout(self):
        hass = MagicMock()
        config_entry = MagicMock()
        config_entry.data = {"email": "test@example.com", "password": "password"}
        config_entry.options = {const.CONF_REQUEST_TIMEOUT: 120}
        config_entry.entry_id = "test_entry_id"

        coordinator_instance = KoolnovaDataUpdateCoordinator(hass, config_entry)

        self.assertEqual(coordinator_instance.client.request_timeout, 120.0)

    def test_options_update_applies_new_timeout(self):
        hass = MagicMock()
        config_entry = MagicMock()
        config_entry.data = {"email": "test@example.com", "password": "password"}
        config_entry.options = {const.CONF_REQUEST_TIMEOUT: 60}
        config_entry.entry_id = "test_entry_id"

        coordinator_instance = KoolnovaDataUpdateCoordinator(hass, config_entry)
        self.assertEqual(coordinator_instance.client.request_timeout, 60.0)

        config_entry.options = {const.CONF_REQUEST_TIMEOUT: 180}
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(coordinator_instance.async_options_updated())
        finally:
            loop.close()

        self.assertEqual(coordinator_instance.client.request_timeout, 180.0)


if __name__ == "__main__":
    unittest.main()