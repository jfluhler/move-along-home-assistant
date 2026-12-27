"""Settings that are a length of time."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberEntityDescription, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoxEntity, MoveAlongConfigEntry, add_when_found, local_boxes


def _time(key: str, low: int, high: int, unit: str = UnitOfTime.SECONDS) -> NumberEntityDescription:
    return NumberEntityDescription(
        key=key,
        translation_key=key,
        device_class=NumberDeviceClass.DURATION,
        entity_category=EntityCategory.CONFIG,
        native_min_value=low,
        native_max_value=high,
        native_step=1,
        native_unit_of_measurement=unit,
        mode=NumberMode.BOX,
    )


# The keys are the names the hub has for them. It checks the same limits.
NUMBERS = [
    _time("alarm_seconds", 5, 300),
    _time("motion_seconds", 0, 30),
    _time("motion_window_s", 5, 60),
    _time("check_in_minutes", 1, 60, UnitOfTime.MINUTES),
]


async def async_setup_entry(
    hass: HomeAssistant, entry: MoveAlongConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add them for every box."""
    add_when_found(
        entry, async_add_entities, local_boxes, lambda hubs, box: [SettingNumber(hubs, box, about) for about in NUMBERS]
    )


class SettingNumber(BoxEntity, NumberEntity):
    """One of them."""

    @property
    def native_value(self) -> float | None:
        """Return it."""
        value = self.settings.get(self.entity_description.key)
        return value if isinstance(value, (int, float)) else None

    async def async_set_native_value(self, value: float) -> None:
        """Change it."""
        await self._set(**{self.entity_description.key: int(value)})
