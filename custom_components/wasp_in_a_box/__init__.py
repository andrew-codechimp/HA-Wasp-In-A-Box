"""Custom integration to provide wasp_in_a_box helpers for Home Assistant.

For more details about this integration, please refer to
https://github.com/andrew-codechimp/HA-Wasp-In-A-Box
"""

from __future__ import annotations

import probatio
from awesomeversion.awesomeversion import AwesomeVersion

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import __version__ as HA_VERSION  # noqa: N812
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.event import async_track_entity_registry_updated_event
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_BOX_ID,
    CONF_WASP_ID,
    DOMAIN,
    LOGGER,
    MIN_HA_VERSION,
    PLATFORMS,
)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type WaspInABoxConfigEntry = ConfigEntry[tuple[str, str]]


async def async_setup(
    hass: HomeAssistant,
    config: ConfigType,
) -> bool:
    """Integration setup."""

    if AwesomeVersion(HA_VERSION) < AwesomeVersion(MIN_HA_VERSION):
        msg = (
            "This integration requires at least Home Assistant version "
            f"{MIN_HA_VERSION}, you are running version {HA_VERSION}."
            " Please upgrade Home Assistant to continue using this integration."
        )
        LOGGER.critical(msg)
        return False

    return True


async def async_setup_entry(hass: HomeAssistant, entry: WaspInABoxConfigEntry) -> None:
    """Set up from a config entry."""

    entity_registry = er.async_get(hass)

    def _resolve(option_id: str, label: str) -> str:
        """Resolve an option value (registry-id or entity_id) to an entity_id.

        Falls back to the raw value when the entity is not (yet) in the
        registry, so the helper can still load and listen for the entity
        to appear.
        """
        try:
            return er.async_validate_entity_id(entity_registry, option_id)
        except probatio.Invalid:
            LOGGER.warning(
                "%s source entity %s is not in the registry; "
                "helper will be unavailable until it appears",
                label,
                option_id,
            )
            return option_id

    entry.runtime_data = (
        _resolve(entry.options[CONF_WASP_ID], "Motion"),
        _resolve(entry.options[CONF_BOX_ID], "Door"),
    )
    unsubscribe: CALLBACK_TYPE

    @callback
    def async_registry_updated(
        event: Event[er.EventEntityRegistryUpdatedData],
    ) -> None:
        """Keep source subscriptions current after a rename or removal."""
        nonlocal unsubscribe
        data = event.data
        if data["action"] == "remove":
            hass.config_entries.async_schedule_reload(entry.entry_id)
            return

        if data["action"] != "update" or "old_entity_id" not in data:
            return

        old_entity_id = data["old_entity_id"]
        new_entity_id = data["entity_id"]
        updated_options = {
            option: new_entity_id
            for option in (CONF_WASP_ID, CONF_BOX_ID)
            if entry.options[option] == old_entity_id
        }
        if updated_options:
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, **updated_options}
            )

        wasp_entity_id, box_entity_id = entry.runtime_data
        entry.runtime_data = (
            new_entity_id if wasp_entity_id == old_entity_id else wasp_entity_id,
            new_entity_id if box_entity_id == old_entity_id else box_entity_id,
        )
        # A source can be renamed again before the reload finishes.
        unsubscribe()
        unsubscribe = async_track_entity_registry_updated_event(
            hass, set(entry.runtime_data), async_registry_updated
        )
        hass.config_entries.async_schedule_reload(entry.entry_id)

    unsubscribe = async_track_entity_registry_updated_event(
        hass, set(entry.runtime_data), async_registry_updated
    )

    @callback
    def async_unsubscribe() -> None:
        """Remove the current registry listener."""
        unsubscribe()

    entry.async_on_unload(async_unsubscribe)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
