"""When the box reacts to motion."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoxEntity, MoveAlongConfigEntry, add_when_found, local_boxes

# A setting, so that Home Assistant doesn't hand it to voice assistants unless someone chooses that.
MODE = SelectEntityDescription(
    key="motion_detection", translation_key="motion_detection", entity_category=EntityCategory.CONFIG
)


async def async_setup_entry(
    hass: HomeAssistant, entry: MoveAlongConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add it for every box."""
    add_when_found(entry, async_add_entities, local_boxes, lambda hubs, box: [ModeSelect(hubs, box, MODE)])


class ModeSelect(BoxEntity, SelectEntity):
    """Always, never, or by its hours."""

    @property
    def options(self) -> list[str]:
        """Offer the schedule only when the box has hours. They are set on the website."""
        return ["on", "off", *(["schedule"] if self.settings.get("has_schedule") else [])]

    @property
    def current_option(self) -> str | None:
        """Return it."""
        mode = self.settings.get("motion_detection")
        return mode if mode in self.options else None

    async def async_select_option(self, option: str) -> None:
        """Change it."""
        await self._set(motion_detection=option)
