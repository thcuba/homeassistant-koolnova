"""The Koolnova integration."""
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import DOMAIN, PLATFORMS
from .coordinator import KoolnovaDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Koolnova from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    coordinator = KoolnovaDataUpdateCoordinator(hass, entry)

    # Only do first refresh if no projects loaded yet (initial setup)
    if not coordinator.data.get("projects"):
        await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = coordinator

    # Services are per Home Assistant instance, not per entry: register once.
    # Imported here so that importing the package does not require voluptuous.
    from .services import async_register_services

    async_register_services(hass)

    # Set up platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Hub discovery costs 1 + N throttled requests; run it after the platforms
    # are up so it never delays startup. Entities are added when it completes.
    hubs_task = hass.async_create_task(coordinator.async_discover_hubs())
    entry.async_on_unload(hubs_task.cancel)

    # Listen for options updates
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    return True

async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)

    return unload_ok

async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry when options change."""
    coordinator = hass.data[DOMAIN].get(entry.entry_id)
    if coordinator:
        # Update coordinator options without full reload
        await coordinator.async_options_updated()
        _LOGGER.info("Updated coordinator options for entry %s", entry.entry_id)
    else:
        # Fallback to full reload if coordinator not found
        _LOGGER.warning("Coordinator not found for entry %s, performing full reload", entry.entry_id)
        await async_unload_entry(hass, entry)
        await async_setup_entry(hass, entry)
