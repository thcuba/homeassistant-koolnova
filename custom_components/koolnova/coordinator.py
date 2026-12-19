"""DataUpdateCoordinator for Koolnova."""

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .koolnova_api.client import KoolnovaAPIRestClient, topic_modes
from .koolnova_api.exceptions import KoolnovaError

from .const import (
    CONF_UPDATE_INTERVAL,
    DEFAULT_UPDATE_INTERVAL,
    CONF_PROJECT_UPDATE_FREQUENCY,
    DEFAULT_PROJECT_UPDATE_FREQUENCY,
    CONF_REQUEST_TIMEOUT,
    DEFAULT_REQUEST_TIMEOUT,
    MIN_REQUEST_TIMEOUT,
    MAX_REQUEST_TIMEOUT,
    KOOLNOVA_PROJECT_STOP_KEY,
)

_LOGGER = logging.getLogger(__name__)


def payload_changes_project(payload, current_project) -> bool:
    """Whether ``payload`` asks the project to move away from its cached state.

    Used to tell "the cloud dropped this command" apart from "there was nothing to
    apply": a PATCH that matches the current state is not expected to move
    ``last_sync``.
    """
    if not isinstance(payload, dict):
        return False
    current = current_project if isinstance(current_project, dict) else {}

    if "mode" in payload and str(payload["mode"]) != str(current.get("Mode")):
        return True

    if KOOLNOVA_PROJECT_STOP_KEY in payload:
        if bool(payload[KOOLNOVA_PROJECT_STOP_KEY]) != bool(
            current.get(KOOLNOVA_PROJECT_STOP_KEY)
        ):
            return True

    return False


def command_was_applied(previous_sync, response, payload, current_project) -> bool:
    """Did the cloud actually apply this command?

    ``last_sync`` is the only honest signal. The topics endpoint answers 200 and
    echoes back the values it was sent, so a command the server drops looks applied
    unless the project's ``last_sync`` moved — observed on a real installation, where
    an accepted ``{"mode": 2, "is_stop": false}`` left the installation stopped and
    ``last_sync`` untouched.

    Returns True when the payload asked for no change (nothing to apply) and when the
    response carries no ``last_sync`` (nothing to compare, keep the old behaviour).
    """
    if not isinstance(response, dict):
        return True

    new_sync = response.get("last_sync")
    if not new_sync:
        return True

    if not payload_changes_project(payload, current_project):
        return True

    return str(new_sync) != str(previous_sync)


class KoolnovaDataUpdateCoordinator(DataUpdateCoordinator):
    """Coordinator to fetch data from Koolnova API."""

    @staticmethod
    def _get_request_timeout(config_data: dict, options_data: dict) -> float:
        """Resolve the per-request timeout option, clamped to the allowed range.

        The option is user-visible in the options flow, so an out-of-range or
        unparsable stored value must not be forwarded to the HTTP session as is.
        """
        raw = options_data.get(
            CONF_REQUEST_TIMEOUT,
            config_data.get(CONF_REQUEST_TIMEOUT, DEFAULT_REQUEST_TIMEOUT),
        )
        try:
            timeout = float(raw)
        except (TypeError, ValueError):
            _LOGGER.warning(
                "Invalid request timeout %r, using %ss", raw, DEFAULT_REQUEST_TIMEOUT
            )
            return DEFAULT_REQUEST_TIMEOUT
        return min(max(timeout, MIN_REQUEST_TIMEOUT), MAX_REQUEST_TIMEOUT)

    def __init__(self, hass: HomeAssistant, config_entry):
        """Initialize coordinator."""
        # Get configured update interval
        config_data = config_entry.data
        options_data = config_entry.options
        
        update_interval = options_data.get(
            CONF_UPDATE_INTERVAL,
            config_data.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
        )

        super().__init__(
            hass,
            _LOGGER,
            name="koolnova",
            update_interval=timedelta(seconds=update_interval),
            config_entry=config_entry,
        )

        self.client = KoolnovaAPIRestClient(
            username="",
            email=config_data["email"],
            password=config_data["password"],
            request_timeout=self._get_request_timeout(config_data, options_data),
        )
        self.config_entry = config_entry
        self.data = {"projects": [], "sensors": [], "hubs": []}
        self._hubs_discovery_started = False

        # Counter for periodic project updates
        self._project_update_counter = 0
        self._project_update_frequency = options_data.get(
            CONF_PROJECT_UPDATE_FREQUENCY,
            config_data.get(CONF_PROJECT_UPDATE_FREQUENCY, DEFAULT_PROJECT_UPDATE_FREQUENCY)
        )

    def get_project_sensors(self, topic_id=None):
        """Get sensors filtered by project topic_id. Returns all sensors if topic_id is None."""
        all_sensors = self.data.get("sensors", [])
        if topic_id is None:
            return all_sensors
        return [s for s in all_sensors if s.get("Topic_id") == topic_id]

    def _fetch_hubs(self) -> list:
        """Fetch the state of every hub, one request at a time.

        This used to fan out over a ``ThreadPoolExecutor`` to solve an N+1: one
        ``get_hub_state`` per hub, issued one after the other. That was worth it
        when the calls could really overlap, but the request throttle is now
        process-wide **and** serialising (``_RequestThrottle.wait_for_slot`` hands
        out one slot at a time and refuses a second call while one is in flight),
        so parallel callers only queue on the same brake: the total time is
        N × ``MIN_REQUEST_INTERVAL`` either way. A plain loop says what actually
        happens instead of pretending otherwise.
        """
        hubs = []
        try:
            module_ids = self.client.search_all_ids()
            for hub_id in module_ids.get("hub", []):
                try:
                    hub_state = self.client.get_hub_state(hub_id)
                except Exception as e:
                    _LOGGER.warning("Could not fetch state for hub %s: %s", hub_id, e)
                    continue
                hubs.append({
                    "Hub_id": hub_id,
                    "State": hub_state.get("state"),
                    "Mode": hub_state.get("mode"),
                })
        except Exception as e:
            _LOGGER.warning("Could not discover hubs: %s", e)

        return hubs

    async def async_discover_hubs(self) -> None:
        """Discover hubs off the startup path.

        ``/modules/`` plus one ``/hub/{id}/state`` per hub costs 1 + N throttled
        requests, which is what used to hold up the first refresh and every
        platform while Home Assistant waited for setup to finish. It now runs
        once in the background after the platforms are loaded; hub entities are
        added when the result arrives.
        """
        if self._hubs_discovery_started:
            return
        self._hubs_discovery_started = True
        started = time.monotonic()
        try:
            hubs = await self.hass.async_add_executor_job(self._fetch_hubs)
        except Exception as err:
            _LOGGER.warning("Could not discover hubs: %s", err)
            return
        _LOGGER.debug(
            "Hub discovery completed in %.1fs (%d hub(s))",
            time.monotonic() - started,
            len(hubs),
        )
        if hubs:
            self.data["hubs"] = hubs
            self.async_update_listeners()

    def _fetch_data_fallback(self) -> dict:
        """Fetch data using alternative 'devices' endpoint as fallback."""
        try:
            _LOGGER.debug("Attempting fallback data fetch via /devices/ endpoint")
            devices = self.client.get_devices()
            if not devices:
                _LOGGER.warning("Fallback: No devices found in /devices/")
                return None

            sensors = []
            projects_dict = {}

            for device in devices:
                sensor_data = device.get("sensor")
                if not sensor_data:
                    continue

                topic_info = sensor_data.get("topic_info", {})
                topic_id = topic_info.get("id", "Unknown")

                # Map to internal sensor format
                sensors.append({
                    "Room_Name": sensor_data.get("name"),
                    "Room_id": sensor_data.get("id"),
                    "Room_status": sensor_data.get("status"),
                    "Room_update_at": sensor_data.get("updated_at"),
                    "Room_actual_temp": sensor_data.get("temperature"),
                    "Room_setpoint_temp": sensor_data.get("setpoint_temperature"),
                    "Room_humidity": sensor_data.get("humidity"),
                    "Room_co2": sensor_data.get("co2"),
                    "Room_speed": sensor_data.get("speed"),
                    "Topic_id": topic_id,
                    "topic_info": topic_info
                })

                # Extract project/topic info if not already captured
                if topic_id not in projects_dict:
                    projects_dict[topic_id] = {
                        "Project_Name": device.get("project_name", "Home"),
                        "Topic_Name": topic_info.get("name", "Main"),
                        "Topic_id": topic_id,
                        "Mode": topic_info.get("mode"),
                        "Topic_modes": topic_modes(topic_info),
                        "is_stop": topic_info.get("is_stop"),
                        "is_online": topic_info.get("is_online"),
                        "eco": topic_info.get("eco"),
                        "last_sync": topic_info.get("last_sync"),
                    }

            # Hubs are discovered in the background by async_discover_hubs();
            # the fallback must not repeat that request chain.
            return {
                "projects": list(projects_dict.values()),
                "sensors": sensors,
                "hubs": list((self.data or {}).get("hubs", [])),
            }
        except Exception as err:
            _LOGGER.error("Fallback data fetch failed: %s", err)
            return None

    def _fetch_data(self, include_hubs: bool = True) -> dict:
        """Fetch projects and sensors from the Koolnova API.

        ``include_hubs=False`` is used for the initial refresh and fallback:
        hub discovery costs 1 + N throttled requests (``/modules/`` plus one
        ``/hub/{id}/state`` per hub), so it runs separately in the background
        via :meth:`async_discover_hubs` instead of holding up startup.
        Periodic full refreshes keep refreshing the hubs as before.
        """
        try:
            _LOGGER.debug("Fetching projects and sensors from Koolnova API")
            started = time.monotonic()
            try:
                projects = self.client.get_project()
                sensors = self.client.get_sensors()

                if include_hubs:
                    hubs = self._fetch_hubs()
                else:
                    hubs = list((self.data or {}).get("hubs", []))

                _LOGGER.debug(
                    "Successfully fetched %d projects, %d sensors and %d hubs in %.1fs",
                    len(projects), len(sensors), len(hubs), time.monotonic() - started,
                )
                return {"projects": projects, "sensors": sensors, "hubs": hubs}
            except Exception as e:
                _LOGGER.warning("Primary fetch failed, trying fallback: %s", e)
                fallback_data = self._fetch_data_fallback()
                if fallback_data:
                    _LOGGER.info("Fallback fetch successful")
                    return fallback_data
                raise
        except KoolnovaError as err:
            _LOGGER.error("Koolnova API error: %s", err)
            raise UpdateFailed(f"Error communicating with Koolnova API: {err}")
        except Exception as err:
            _LOGGER.error("Unexpected error fetching data: %s", err)
            raise UpdateFailed(f"Unexpected error: {err}")

    def _fetch_sensors_only(self) -> dict:
        """Fetch only sensors data from Koolnova API. Called during periodic updates."""
        try:
            _LOGGER.debug("Fetching sensors data from Koolnova API (periodic update)")
            try:
                sensors = self.client.get_sensors()
            except Exception as e:
                _LOGGER.warning("Primary sensors fetch failed, trying fallback: %s", e)
                # Fallback gives full data (projects + sensors) - extract sensors
                fallback_data = self._fetch_data_fallback()
                if fallback_data:
                    sensors = fallback_data.get("sensors", [])
                    # Also update projects from fallback if we have them
                    if fallback_data.get("projects"):
                        self.data["projects"] = fallback_data["projects"]
                    if fallback_data.get("hubs"):
                        self.data["hubs"] = fallback_data["hubs"]
                else:
                    raise

            _LOGGER.debug("Successfully fetched %d sensors", len(sensors))
            # Keep existing projects and hubs data, only update sensors
            return {
                "projects": self.data.get("projects", []),
                "sensors": sensors,
                "hubs": self.data.get("hubs", []),
            }
        except KoolnovaError as err:
            _LOGGER.error("Koolnova API error fetching sensors: %s", err)
            raise UpdateFailed(f"Error communicating with Koolnova API: {err}")
        except Exception as err:
            _LOGGER.error("Unexpected error fetching sensors: %s", err)
            raise UpdateFailed(f"Unexpected error: {err}")

    async def _async_update_data(self) -> dict:
        """
        Update data asynchronously with intelligent polling strategy.

        This method implements a smart polling approach to optimize API usage:
        - FIRST RUN: Fetches complete data (projects + sensors) for initial setup
        - PERIODIC UPDATES: Uses counter-based strategy for project updates
          * Every Nth update: fetches projects + sensors (N = project_update_frequency)
          * Other updates: fetches only sensors for efficiency

        This optimization reduces API load since project data rarely changes,
        while sensor data (temperatures, status) updates frequently.
        However, project mode is updated periodically to keep Global Control entity current.

        Additionally, this method fires a "koolnova_update_completed" event after each update
        with detailed information about the update type, success status, and data counts.
        The event data includes:
        - update_type: "initial", "full", "sensors_only", "cached", or "failed"
        - success: boolean indicating if the update was successful
        - timestamp: timestamp of when the update occurred
        - entry_id: unique identifier for this integration instance
        - last_sync: timestamp of the last synchronization
        - projects_count: number of projects (for full/initial updates)
        - sensors_count: number of sensors (for full/sensors_only updates)
        - error: error message (for failed updates)

        Returns:
            dict: Data structure with 'projects' and 'sensors' keys
        """
        try:
            if self.data and self.data.get("projects"):
                # PERIODIC UPDATE STRATEGY with project update counter
                self._project_update_counter += 1

                if self._project_update_counter >= self._project_update_frequency:
                    # TIME TO UPDATE PROJECTS: fetch complete dataset
                    _LOGGER.debug("Project update cycle reached (%d/%d): fetching projects + sensors",
                                self._project_update_counter, self._project_update_frequency)
                    self._project_update_counter = 0  # Reset counter
                    result = await self.hass.async_add_executor_job(self._fetch_data, True)

                    # Fire event after full update
                    self.hass.bus.async_fire("koolnova_update_completed", {
                        "update_type": "full",
                        "success": True,
                        "timestamp": datetime.now().isoformat(),
                        "entry_id": self.config_entry.entry_id,
                        "last_sync": result.get("projects", [{}])[0].get("last_sync") if result.get("projects") else None,
                        "projects_count": len(result.get("projects", [])),
                        "sensors_count": len(result.get("sensors", [])),
                        "hubs_count": len(result.get("hubs", []))
                    })
                    
                    return result
                else:
                    # NORMAL UPDATE: Only fetch sensors for efficiency
                    _LOGGER.debug("Using optimized polling: sensors only (projects cached) - counter: %d/%d",
                                self._project_update_counter, self._project_update_frequency)
                    result = await self.hass.async_add_executor_job(self._fetch_sensors_only)

                    # Fire event after partial update (sensors only)
                    self.hass.bus.async_fire("koolnova_update_completed", {
                        "update_type": "sensors_only",
                        "success": True,
                        "timestamp": datetime.now().isoformat(),
                        "entry_id": self.config_entry.entry_id,
                        "last_sync": self.data.get("projects", [{}])[0].get("last_sync") if self.data.get("projects") else None,
                        "sensors_count": len(result.get("sensors", [])),
                        "hubs_count": len(result.get("hubs", []))
                    })
                    
                    return result
            else:
                # INITIAL SETUP: Fetch projects + sensors only and reset counter.
                # Hubs are discovered in the background after platforms load.
                _LOGGER.debug("Initial setup: fetching projects + sensors (hubs are discovered in background)")
                self._project_update_counter = 0
                result = await self.hass.async_add_executor_job(self._fetch_data, False)

                # Fire event after initial setup
                self.hass.bus.async_fire("koolnova_update_completed", {
                    "update_type": "initial",
                    "success": True,
                    "timestamp": datetime.now().isoformat(),
                    "entry_id": self.config_entry.entry_id,
                    "last_sync": result.get("projects", [{}])[0].get("last_sync") if result.get("projects") else None,
                    "projects_count": len(result.get("projects", [])),
                    "sensors_count": len(result.get("sensors", [])),
                    "hubs_count": len(result.get("hubs", []))
                })
                
                return result
        except Exception as err:
            # Enhanced error handling for authentication failures
            error_msg = str(err)
            if "Authentication failed" in error_msg or "429" in error_msg:
                _LOGGER.warning("Authentication/rate limiting error during data update: %s", err)
                # For auth failures, return existing data if available to avoid disabling the integration
                if self.data and (self.data.get("projects") or self.data.get("sensors")):
                    _LOGGER.info("Returning cached data due to authentication error")

                    # Fire error event with cached data
                    self.hass.bus.async_fire("koolnova_update_completed", {
                        "update_type": "cached",
                        "success": False,
                        "error": "authentication_failed",
                        "timestamp": datetime.now().isoformat(),
                        "entry_id": self.config_entry.entry_id,
                        "last_sync": self.data.get("projects", [{}])[0].get("last_sync") if self.data.get("projects") else None
                    })
                    
                    return self.data
                else:
                    # No cached data available, re-raise to trigger proper error handling

                    # Fire critical error event
                    self.hass.bus.async_fire("koolnova_update_completed", {
                        "update_type": "failed",
                        "success": False,
                        "error": str(err),
                        "timestamp": datetime.now().isoformat(),
                        "entry_id": self.config_entry.entry_id
                    })
                    
                    raise UpdateFailed(f"Authentication failed and no cached data available: {err}")
            else:
                # Re-raise other errors

                # Fire generic error event
                self.hass.bus.async_fire("koolnova_update_completed", {
                    "update_type": "failed",
                    "success": False,
                    "error": str(err),
                    "timestamp": datetime.now().isoformat(),
                    "entry_id": self.config_entry.entry_id
                })
                
                raise

    def _fetch_projects(self):
        """Fetch only projects from API."""
        try:
            _LOGGER.debug("Fetching projects from Koolnova API (on-demand)")
            return self.client.get_project()
        except Exception as err:
            _LOGGER.error("Error fetching projects: %s", err)
            raise UpdateFailed(f"Error fetching projects: {err}")

    def _fetch_sensors(self):
        """Fetch only sensors from API."""
        try:
            _LOGGER.debug("Fetching sensors from Koolnova API (on-demand)")
            return self.client.get_sensors()
        except Exception as err:
            _LOGGER.error("Error fetching sensors: %s", err)
            raise UpdateFailed(f"Error fetching sensors: {err}")

    async def async_refresh_projects(self):
        """Refresh only the projects (for project entities when accessed)."""
        projects = await self.hass.async_add_executor_job(self._fetch_projects)
        self.data["projects"] = projects
        self.async_update_listeners()
        return projects

    async def async_refresh_sensors(self):
        """Refresh only the sensors (for zone entities when accessed)."""
        sensors = await self.hass.async_add_executor_job(self._fetch_sensors)
        self.data["sensors"] = sensors
        self.async_update_listeners()
        return sensors

    def _update_sensor_in_cache(self, sensor_id: int, updated_sensor_data: dict):
        """Update specific sensor in local cache using complete API response."""
        if "sensors" in self.data:
            for i, sensor in enumerate(self.data["sensors"]):
                if sensor.get("Room_id") == sensor_id:
                    self.data["sensors"][i].update({
                        "Room_setpoint_temp": updated_sensor_data.get("setpoint_temperature"),
                        "Room_actual_temp": updated_sensor_data.get("temperature"),
                        "Room_status": updated_sensor_data.get("status"),
                        "Room_speed": updated_sensor_data.get("speed"),
                        "Room_id": updated_sensor_data.get("id"),
                        "Room_Name": updated_sensor_data.get("name"),
                        "Topic_id": updated_sensor_data.get("topic_info", {}).get("id") if updated_sensor_data.get("topic_info") else None,
                        "Room_update_at": updated_sensor_data.get("updated_at"),
                    })
                    # Only overwrite humidity/CO2 when the PUT response carries them,
                    # so the sensors don't blank out between polls
                    for api_key, cache_key in (("humidity", "Room_humidity"), ("co2", "Room_co2")):
                        if api_key in updated_sensor_data:
                            self.data["sensors"][i][cache_key] = updated_sensor_data[api_key]
                    _LOGGER.debug("Updated sensor %s in local cache using API response", sensor_id)
                    return True
        return False

    def _update_project_in_cache(self, topic_id: int, updated_project_data: dict):
        """Update specific project in local cache using complete API response."""
        if "projects" in self.data:
            for i, project in enumerate(self.data["projects"]):
                if project.get("Topic_id") == topic_id:
                    if "mode" in updated_project_data:
                        self.data["projects"][i]["Mode"] = updated_project_data["mode"]
                    if "is_online" in updated_project_data:
                        self.data["projects"][i]["is_online"] = updated_project_data["is_online"]
                    if "eco" in updated_project_data:
                        self.data["projects"][i]["eco"] = updated_project_data["eco"]
                    if "last_sync" in updated_project_data:
                        self.data["projects"][i]["last_sync"] = updated_project_data["last_sync"]
                    if "is_stop" in updated_project_data:
                        self.data["projects"][i]["is_stop"] = updated_project_data["is_stop"]
                    _LOGGER.debug("Updated project %s in local cache using API response", topic_id)
                    return True
        return False

    async def async_update_sensor_data(self, sensor_id: int, payload: dict) -> dict:
        """Update sensor using API and update local cache - NO additional API calls."""
        try:
            _LOGGER.debug("Updating sensor %s with payload: %s", sensor_id, payload)
            result = await self.hass.async_add_executor_job(
                self.client.update_sensor, sensor_id, payload
            )
            _LOGGER.debug("API response for sensor %s: %s", sensor_id, result)
            self._update_sensor_in_cache(sensor_id, result)
            self.async_update_listeners()
            return result
        except Exception as err:
            _LOGGER.error("Error updating sensor %s: %s", sensor_id, err)
            raise

    def _cached_project(self, topic_id) -> dict | None:
        """The project as it is currently cached, if any."""
        for project in self.data.get("projects", []):
            if project.get("Topic_id") == topic_id:
                return project
        return None

    async def async_update_project_data(self, topic_id: int, payload: dict) -> dict:
        """Update project using API and update local cache - NO additional API calls."""
        try:
            _LOGGER.debug("Updating project %s with payload: %s", topic_id, payload)
            current_project = self._cached_project(topic_id)
            previous_sync = (current_project or {}).get("last_sync")
            result = await self.hass.async_add_executor_job(
                self.client.update_project, topic_id, payload
            )
            _LOGGER.debug("API response for project %s: %s", topic_id, result)
            if command_was_applied(previous_sync, result, payload, current_project):
                self._update_project_in_cache(topic_id, result)
                self.async_update_listeners()
            else:
                # The server answered 200 without touching the topic: copying that
                # answer into the cache would have Home Assistant report a mode the
                # installation is not running, and with projects re-read once per
                # `project_update_frequency` cycles it would stay wrong for up to an
                # hour. Keep the real state and say so, loudly.
                _LOGGER.error(
                    "Project %s: the cloud accepted the command but did not apply it "
                    "(last_sync still %s), so the installation state is unchanged. "
                    "Not caching the new values. Payload: %s",
                    topic_id,
                    previous_sync,
                    payload,
                )
            return result
        except Exception as err:
            _LOGGER.error("Error updating project %s: %s", topic_id, err)
            raise

    async def async_update_all_sensors_temperature(self, temperature: float, topic_id: Any = None):
        """Update temperature setpoint for all sensors in the project."""
        try:
            _LOGGER.info("Updating temperature to %s degrees for sensors in project %s",
                         temperature, topic_id if topic_id is not None else "all")

            sensors_to_update = self.data.get("sensors", [])
            if topic_id is not None:
                sensors_to_update = [s for s in sensors_to_update if s.get("Topic_id") == topic_id]

            updated_count = 0
            failed_count = 0
            
            tasks = []
            sensors_in_tasks = []

            for sensor in sensors_to_update:
                sensor_id = sensor.get("Room_id")
                if sensor_id is not None:
                    tasks.append(self.async_update_sensor_data(sensor_id, {"setpoint_temperature": temperature}))
                    sensors_in_tasks.append(sensor)

            if tasks:
                results = await asyncio.gather(*tasks, return_exceptions=True)

                for sensor, result in zip(sensors_in_tasks, results):
                    sensor_id = sensor.get("Room_id")
                    room_name = sensor.get("Room_Name", "Unknown")

                    if isinstance(result, Exception):
                        failed_count += 1
                        _LOGGER.error("Failed to update temperature for sensor %s (%s): %s", 
                                    sensor_id, room_name, result)
                    else:
                        updated_count += 1
                        _LOGGER.debug("Updated temperature for sensor %s (%s) to %s degrees",
                                    sensor_id, room_name, temperature)
            
            _LOGGER.info("Temperature update completed for project %s: %d successful, %d failed",
                        topic_id if topic_id is not None else "all", updated_count, failed_count)
            return {"updated": updated_count, "failed": failed_count}
        except Exception as err:
            _LOGGER.error("Error updating sensors temperature: %s", err)
            raise

    async def async_update_all_sensors_status(self, status_code: str, topic_id: Any = None):
        """Update status for all sensors in the project."""
        try:
            _LOGGER.info("Updating status to %s for sensors in project %s",
                         status_code, topic_id if topic_id is not None else "all")

            sensors_to_update = self.data.get("sensors", [])
            if topic_id is not None:
                sensors_to_update = [s for s in sensors_to_update if s.get("Topic_id") == topic_id]

            updated_count = 0
            failed_count = 0
            
            tasks = []
            sensors_in_tasks = []

            for sensor in sensors_to_update:
                sensor_id = sensor.get("Room_id")
                if sensor_id is not None:
                    tasks.append(self.async_update_sensor_data(sensor_id, {"status": status_code}))
                    sensors_in_tasks.append(sensor)

            if tasks:
                results = await asyncio.gather(*tasks, return_exceptions=True)

                for sensor, result in zip(sensors_in_tasks, results):
                    sensor_id = sensor.get("Room_id")
                    room_name = sensor.get("Room_Name", "Unknown")

                    if isinstance(result, Exception):
                        failed_count += 1
                        _LOGGER.error("Failed to update status for sensor %s (%s): %s", 
                                    sensor_id, room_name, result)
                    else:
                        updated_count += 1
                        _LOGGER.debug("Updated status for sensor %s (%s) to %s",
                                    sensor_id, room_name, status_code)
            
            _LOGGER.info("Status update completed for project %s: %d successful, %d failed",
                        topic_id if topic_id is not None else "all", updated_count, failed_count)
            return {"updated": updated_count, "failed": failed_count}
        except Exception as err:
            _LOGGER.error("Error updating sensors status: %s", err)
            raise

    async def async_update_all_sensors_fan_speed(self, speed_code: str, topic_id: Any = None):
        """Update fan speed for all sensors in the project."""
        try:
            _LOGGER.info("Updating fan speed to %s for sensors in project %s",
                         speed_code, topic_id if topic_id is not None else "all")

            sensors_to_update = self.data.get("sensors", [])
            if topic_id is not None:
                sensors_to_update = [s for s in sensors_to_update if s.get("Topic_id") == topic_id]

            updated_count = 0
            failed_count = 0
            
            tasks = []
            sensors_in_tasks = []

            for sensor in sensors_to_update:
                sensor_id = sensor.get("Room_id")
                if sensor_id is not None:
                    tasks.append(self.async_update_sensor_data(sensor_id, {"speed": speed_code}))
                    sensors_in_tasks.append(sensor)

            if tasks:
                results = await asyncio.gather(*tasks, return_exceptions=True)

                for sensor, result in zip(sensors_in_tasks, results):
                    sensor_id = sensor.get("Room_id")
                    room_name = sensor.get("Room_Name", "Unknown")

                    if isinstance(result, Exception):
                        failed_count += 1
                        _LOGGER.error("Failed to update fan speed for sensor %s (%s): %s", 
                                    sensor_id, room_name, result)
                    else:
                        updated_count += 1
                        _LOGGER.debug("Updated fan speed for sensor %s (%s) to %s",
                                    sensor_id, room_name, speed_code)
            
            _LOGGER.info("Fan speed update completed for project %s: %d successful, %d failed",
                        topic_id if topic_id is not None else "all", updated_count, failed_count)
            return {"updated": updated_count, "failed": failed_count}
        except Exception as err:
            _LOGGER.error("Error updating sensors fan speed: %s", err)
            raise

    async def async_options_updated(self):
        """Handle updated options - update coordinator settings without full restart."""
        config_data = self.config_entry.data
        options_data = self.config_entry.options

        # Apply the request timeout to the live client/session: the option is
        # meant to take effect immediately, without waiting for a re-auth.
        new_timeout = self._get_request_timeout(config_data, options_data)
        if new_timeout != self.client.request_timeout:
            _LOGGER.info(
                "Updating request timeout from %s to %ss",
                self.client.request_timeout,
                new_timeout,
            )
            self.client.set_request_timeout(new_timeout)

        # Update update interval
        new_update_interval = options_data.get(
            CONF_UPDATE_INTERVAL,
            config_data.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
        )
        self.update_interval = timedelta(seconds=new_update_interval)
        _LOGGER.info("Updated coordinator update interval to %s seconds", new_update_interval)

        # Update project update frequency
        new_frequency = options_data.get(
            CONF_PROJECT_UPDATE_FREQUENCY,
            config_data.get(CONF_PROJECT_UPDATE_FREQUENCY, DEFAULT_PROJECT_UPDATE_FREQUENCY)
        )

        if new_frequency != self._project_update_frequency:
            _LOGGER.info("Updating project update frequency from %s to %s",
                        self._project_update_frequency, new_frequency)
            self._project_update_frequency = new_frequency
            self._project_update_counter = 0  # Reset counter with new frequency

    # Backward compatibility methods
    async def async_update_sensor(self, sensor_id: int, payload: dict) -> dict:
        return await self.async_update_sensor_data(sensor_id, payload)

    async def async_update_project(self, topic_id: int, payload: dict) -> dict:
        return await self.async_update_project_data(topic_id, payload)
