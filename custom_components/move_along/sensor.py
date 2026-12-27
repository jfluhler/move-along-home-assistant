"""Whether a box has its newest settings, and who manages those of a hub."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .entity import BoxEntity, MoveAlongConfigEntry, MoveAlongEntity, add_when_found, local_boxes
from .hubs import Hubs

DELIVERY = SensorEntityDescription(
    key="delivery",
    translation_key="delivery",
    device_class=SensorDeviceClass.ENUM,
    options=["applied", "waiting"],
    entity_category=EntityCategory.DIAGNOSTIC,
)
MANAGED = SensorEntityDescription(
    key="managed_by",
    translation_key="managed_by",
    device_class=SensorDeviceClass.ENUM,
    options=["cloud", "home_assistant", "needs_code"],
    entity_category=EntityCategory.DIAGNOSTIC,
)


async def async_setup_entry(
    hass: HomeAssistant, entry: MoveAlongConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add them for every box and hub."""
    add_when_found(entry, async_add_entities, local_boxes, lambda hubs, box: [DeliverySensor(hubs, box, DELIVERY)])
    add_when_found(entry, async_add_entities, lambda hubs: hubs.hubs, lambda hubs, hub: [ManagedSensor(hubs, hub)])


class DeliverySensor(BoxEntity, SensorEntity):
    """A box sleeps between its check-ins, so a change can take minutes to arrive."""

    @property
    def native_value(self) -> str:
        """Return it."""
        return "waiting" if self.hubs.boxes.get(self._box, {}).get("next_settings") else "applied"


class ManagedSensor(MoveAlongEntity, SensorEntity):
    """Who can change the settings of this hub's boxes."""

    def __init__(self, hubs: Hubs, hub: str) -> None:
        """Belong to a device for the hub."""
        super().__init__(hubs, MANAGED)
        self._hub = hub
        self._attr_unique_id = f"{hub}_{MANAGED.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, hub)},
            name=f"{hubs.hub_names.get(hub) or f'Hub {hub[-4:]}'} control",
            manufacturer="Move Along",
            model="Move Along Hub",
            serial_number=hub,
        )

    @property
    def available(self) -> bool:
        """Return whether the hub still says something."""
        return self._hub in self.hubs.hubs

    @property
    def native_value(self) -> str:
        """Return it."""
        about = self.hubs.hubs[self._hub]
        if not about["local"]:
            return "cloud"
        return "home_assistant" if about["key"] else "needs_code"
