"""What all entities of a box or a hub have in common."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .hubs import Hubs

type MoveAlongConfigEntry = ConfigEntry[Hubs]

# A feature of the silence switch, so that the action leaves the other switches of a device alone.
CAN_SILENCE = 1


@callback
def add_when_found(
    entry: MoveAlongConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    find: Callable[[Hubs], Iterable[str]],
    make: Callable[[Hubs, str], list[Entity]],
) -> None:
    """Add entities for each hub or box, also for the ones that show up later."""
    hubs, known = entry.runtime_data, set[str]()

    @callback
    def look() -> None:
        found = sorted(set(find(hubs)) - known)
        if found:
            known.update(found)
            async_add_entities([entity for one in found for entity in make(hubs, one)])

    entry.async_on_unload(hubs.listen(look))
    look()


def local_boxes(hubs: Hubs) -> set[str]:
    """Return the boxes that some hub lets Home Assistant change, once it is known how they are."""
    return {box for hub in hubs.hubs.values() if hub["local"] for box in hub["boxes"]} & hubs.boxes.keys()


class MoveAlongEntity(Entity):
    """Follows the news."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hubs: Hubs, description: EntityDescription) -> None:
        """Keep both."""
        self.hubs = hubs
        self.entity_description = description

    async def async_added_to_hass(self) -> None:
        """Listen."""
        self.async_on_remove(self.hubs.listen(self.async_write_ha_state))


class BoxEntity(MoveAlongEntity):
    """A setting of a box. The box's sensors come from the MQTT integration, which the hub tells about them itself."""

    def __init__(self, hubs: Hubs, box: str, description: EntityDescription) -> None:
        """Belong to a device of its own, because two integrations can't share one."""
        super().__init__(hubs, description)
        self._box = box
        self._attr_unique_id = f"{box}_{description.key}"
        name = hubs.boxes[box].get("name")
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, box)},
            name=f"{name if isinstance(name, str) and name else box} controls",
            manufacturer="Move Along",
            model="Move Along Box",
            serial_number=box,
        )

    @property
    def settings(self) -> dict[str, Any]:
        """Return the newest ones: those it gets at its next check-in, or else those it has."""
        state = self.hubs.boxes.get(self._box, {})
        settings = state.get("next_settings") or state.get("settings")
        return settings if isinstance(settings, dict) else {}

    @property
    def available(self) -> bool:
        """They can be changed while the box is out of reach, but not while the cloud manages them."""
        return self.hubs.can_change(self._box) and bool(self.settings)

    async def _set(self, **settings: Any) -> None:
        await self.hubs.change(self._box, settings)
