"""Sensor platform for wasp_in_a_box."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
)

from .const import (
    ATTR_DOOR_SENSOR_STATE,
    ATTR_MOTION_SENSOR_STATE,
    CONF_DOOR_CLOSED_DELAY,
    CONF_DOOR_OPEN_TIMEOUT,
    CONF_IMMEDIATE_ON,
    LOGGER,
    SERVICE_RESET,
)

if TYPE_CHECKING:
    from . import WaspInABoxConfigEntry


def _source_state(state: State | None) -> str:
    """Normalize a missing or unavailable source state."""
    if state is None or state.state == STATE_UNAVAILABLE:
        return STATE_UNKNOWN
    return state.state


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WaspInABoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> bool:
    """Initialize config entry."""

    wasp_entity_id, box_entity_id = config_entry.runtime_data
    delay = config_entry.options[CONF_DOOR_CLOSED_DELAY]
    timeout = config_entry.options[CONF_DOOR_OPEN_TIMEOUT]
    immediate_on = config_entry.options[CONF_IMMEDIATE_ON]

    async_add_entities(
        [
            WaspInABoxSensor(
                hass,
                wasp_entity_id,
                box_entity_id,
                delay,
                timeout,
                immediate_on,
                config_entry.title,
                config_entry.entry_id,
            )
        ]
    )

    # Register entity services
    platform = async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_RESET,
        {},
        "async_reset",
    )

    return True


class WaspInABoxSensor(BinarySensorEntity):
    """Representation of a wasp_in_a_box sensor."""

    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY
    _attr_should_poll = False
    _attr_translation_key = "wasp_in_a_box"
    _state_had_real_change = False
    _wasp_state: str = STATE_UNKNOWN
    _box_state: str = STATE_UNKNOWN
    _door_closed_delay_timer: CALLBACK_TYPE | None = None
    _door_open_timeout_timer: CALLBACK_TYPE | None = None
    _motion_was_detected: bool = False

    def __init__(  # noqa: PLR0913
        self,
        hass: HomeAssistant,
        wasp_entity_id: str,
        box_entity_id: str,
        delay: int,
        timeout: int,
        immediate_on: bool,
        name: str | None,
        unique_id: str | None,
    ) -> None:
        """Initialize the min/max sensor."""
        self._attr_unique_id = unique_id
        self._wasp_entity_id = wasp_entity_id
        self._box_entity_id = box_entity_id
        self._delay = delay
        self._timeout = timeout
        self._immediate_on = immediate_on
        self._attr_name = name
        self._state: str = STATE_UNKNOWN

    async def async_added_to_hass(self) -> None:
        """Handle added to Hass."""

        await super().async_added_to_hass()

        self.async_on_remove(self._async_cancel_timers)
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                self._wasp_entity_id,
                self._async_wasp_state_listener,
            )
        )
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                self._box_entity_id,
                self._async_box_state_listener,
            )
        )

        registry = er.async_get(self.hass)
        wasp_entry = registry.async_get(self._wasp_entity_id)
        box_entry = registry.async_get(self._box_entity_id)

        if not wasp_entry:
            LOGGER.warning(
                "Unable to find entity %s",
                self._wasp_entity_id,
            )
        if not box_entry:
            LOGGER.warning(
                "Unable to find entity %s",
                self._box_entity_id,
            )

        self._wasp_state = _source_state(self.hass.states.get(self._wasp_entity_id))
        self._box_state = _source_state(self.hass.states.get(self._box_entity_id))
        if self._wasp_state == STATE_OFF and self._box_state == STATE_ON:
            self._async_start_door_open_timeout()
        self._calculate_occupancy()

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Opt in to in-place entity ID changes."""
        super().async_entity_id_changed(old_entity_id)

    @callback
    def _async_cancel_timers(self) -> None:
        """Cancel pending door timers."""
        if self._door_closed_delay_timer is not None:
            self._door_closed_delay_timer()
            self._door_closed_delay_timer = None

        if self._door_open_timeout_timer is not None:
            self._door_open_timeout_timer()
            self._door_open_timeout_timer = None

    @property
    def is_on(self) -> bool | None:
        """Return true if occupancy is detected."""
        if self._state in [STATE_UNKNOWN, STATE_UNAVAILABLE]:
            return None
        # Convert state to boolean - "on" means occupied
        return self._state == STATE_ON

    @property
    def available(self) -> bool:
        """Return False when any source sensor is missing or unavailable."""
        for entity_id in (self._wasp_entity_id, self._box_entity_id):
            state = self.hass.states.get(entity_id)
            if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
                return False
        return True

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        """Return state attributes."""
        return {
            ATTR_MOTION_SENSOR_STATE: self._wasp_state,
            ATTR_DOOR_SENSOR_STATE: self._box_state,
        }

    @callback
    def _async_wasp_state_listener(self, event: Event[EventStateChangedData]) -> None:
        """Handle the wasp sensor state changes."""
        new_state = event.data["new_state"]
        old_state = event.data.get("old_state")

        if (
            new_state is not None
            and old_state is not None
            and new_state.state == old_state.state
        ):
            return

        LOGGER.debug("Wasp state changed from %s to %s", old_state, new_state)

        self._wasp_state = _source_state(new_state)

        # Cancel any existing timeout timer
        if self._door_open_timeout_timer is not None:
            self._door_open_timeout_timer()
            self._door_open_timeout_timer = None

        if self._wasp_state == STATE_OFF and (
            self._box_state in [STATE_ON, STATE_UNKNOWN]
        ):
            self._async_start_door_open_timeout()

        if self._immediate_on or self._door_closed_delay_timer is None:
            self._calculate_occupancy()
        self.async_write_ha_state()

    @callback
    def _async_box_state_listener(self, event: Event[EventStateChangedData]) -> None:
        """Handle the box sensor state changes."""
        new_state = event.data["new_state"]
        old_state = event.data.get("old_state")

        # Attribute updates must not disturb pending door timers.
        if (
            new_state is not None
            and old_state is not None
            and new_state.state == old_state.state == self._box_state
        ):
            return

        LOGGER.debug("Box state changed from %s to %s", old_state, new_state)

        self._async_cancel_timers()
        self._box_state = _source_state(new_state)

        if (
            old_state is not None
            and old_state.state == STATE_ON
            and self._box_state == STATE_OFF
        ):
            LOGGER.debug(
                "Door closed, waiting %s seconds before recalculating", self._delay
            )
            self._door_closed_delay_timer = async_call_later(
                self.hass, self._delay, self._async_door_closed_delay_callback
            )
            return

        if self._wasp_state == STATE_OFF and self._box_state == STATE_ON:
            self._async_start_door_open_timeout()

        self._calculate_occupancy()
        self.async_write_ha_state()

    @callback
    def _async_start_door_open_timeout(self) -> None:
        """Start the open-door timeout."""
        LOGGER.debug(
            "Motion unoccupied and door open, waiting %s seconds before recalculating",
            self._timeout,
        )
        self._door_open_timeout_timer = async_call_later(
            self.hass, self._timeout, self._async_door_open_timeout_callback
        )

    @callback
    def _async_door_closed_delay_callback(self, _now: datetime) -> None:
        """Handle the delay timer callback."""
        self._door_closed_delay_timer = None
        LOGGER.debug("Door closed delay expired, recalculating state")
        self._motion_was_detected = False
        self._calculate_occupancy()
        self.async_write_ha_state()

    @callback
    def _async_door_open_timeout_callback(self, _now: datetime) -> None:
        """Handle the timeout timer callback."""
        self._door_open_timeout_timer = None
        LOGGER.debug("Door open timeout expired, setting state to off")
        self._wasp_state = STATE_OFF
        self._motion_was_detected = False

        self._state = STATE_OFF
        self.async_write_ha_state()

    def _calculate_occupancy(self) -> None:
        """Calculate the state based on wasp and box states."""
        LOGGER.debug(
            "Calculating state: wasp_state=%s, box_state=%s, motion_was_detected=%s",
            self._wasp_state,
            self._box_state,
            self._motion_was_detected,
        )

        if self._wasp_state == STATE_UNKNOWN:
            self._state = STATE_UNKNOWN
            return

        # Room is occupied when door is closed (box 'off') and motion detected (wasp 'on')
        door_closed = (
            False if self._box_state == STATE_UNKNOWN else self._box_state == STATE_OFF
        )
        motion_detected_now = self._wasp_state == STATE_ON
        motion_detected = motion_detected_now or self._motion_was_detected

        if door_closed and motion_detected:
            self._state = STATE_ON
        else:
            self._state = STATE_OFF

        if not door_closed and self._immediate_on:
            self._state = STATE_ON

        if motion_detected_now and self._immediate_on:
            self._state = STATE_ON

        self._motion_was_detected = motion_detected

    async def async_reset(self) -> None:
        """Reset the occupancy sensor to off."""

        self._async_cancel_timers()

        # Reset internal state
        self._motion_was_detected = False
        self._state = STATE_OFF
        self.async_write_ha_state()
