"""Custom integration to integrate Public Transport Departures with Home Assistant.

For more details about this integration, please refer to
https://github.com/alex-jung/ha-departures
"""

import logging
from dataclasses import dataclass

import homeassistant.helpers.config_validation as cv
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.core_config import Config
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .api.data_classes import Line
from .const import (
    CONF_AVAILABLE_LINES,
    CONF_LINES,
    DOMAIN,
    ISSUE_LINE_RENAMED,
    STARTUP_MESSAGE,
)
from .coordinator import DeparturesDataUpdateCoordinator, renamed_issue_id
from .helper import legacy_line_unique_id, line_unique_id

_LOGGER: logging.Logger = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class RuntimeData:
    """Data class for runtime data."""

    coordinator: DeparturesDataUpdateCoordinator


async def async_setup(hass: HomeAssistant, config: Config):
    """Set up this integration using YAML is not supported."""
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate an old config entry."""
    if entry.version != 2:
        _LOGGER.error(
            "Hub '%s' was created by a version before 3.0 and can not be migrated. "
            "Please delete it and add it again",
            entry.title,
        )
        return False

    if entry.minor_version < 1:
        _migrate_unique_ids(hass, entry)

        hass.config_entries.async_update_entry(
            entry,
            data={k: v for k, v in entry.data.items() if k != CONF_AVAILABLE_LINES},
            minor_version=1,
        )

    return True


@callback
def _migrate_unique_ids(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the hub name and the destination from the unique IDs of the sensors.

    Only the sensors in use are migrated. Sensors orphaned by an earlier change
    of the name or the destination would get the same unique ID, they stay as
    they are.
    """
    registry = er.async_get(hass)

    for line in map(Line.from_dict, entry.options.get(CONF_LINES, [])):
        old_id = legacy_line_unique_id(
            entry.title, line.route_id, line.direction_id, line.head_sign
        )
        new_id = line_unique_id(entry.entry_id, line.route_id, line.direction_id)

        for suffix in ("", "-expected", "-delay"):
            entity_id = registry.async_get_entity_id(
                Platform.SENSOR, DOMAIN, f"{old_id}{suffix}"
            )

            # Hubs with a similar name could share a unique ID, the sensor then
            # belongs to the other hub
            if (
                entity_id is None
                or registry.async_get(entity_id).config_entry_id != entry.entry_id
                or registry.async_get_entity_id(
                    Platform.SENSOR, DOMAIN, f"{new_id}{suffix}"
                )
            ):
                continue

            registry.async_update_entity(entity_id, new_unique_id=f"{new_id}{suffix}")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Set up this integration using UI."""

    _LOGGER.info(STARTUP_MESSAGE)

    _delete_renamed_issues(
        hass,
        entry,
        keep={
            renamed_issue_id(entry.entry_id, line)
            for line in entry.options.get(CONF_LINES, [])
        },
    )

    coordinator = DeparturesDataUpdateCoordinator(hass, entry)

    await coordinator.async_config_entry_first_refresh()

    if not coordinator.last_update_success:
        raise ConfigEntryNotReady("Failed to get data from server")

    entry.runtime_data = RuntimeData(coordinator)

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def _async_update_listener(hass: HomeAssistant, entry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload ha-departures config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the repair issues of a deleted hub."""
    _delete_renamed_issues(hass, entry, keep=set())


@callback
def _delete_renamed_issues(
    hass: HomeAssistant, entry: ConfigEntry, keep: set[str]
) -> None:
    """Delete the repair issues of a hub, except the ones to keep."""
    prefix = f"{ISSUE_LINE_RENAMED}_{entry.entry_id}_"

    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue_id.startswith(prefix) and issue_id not in keep:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
