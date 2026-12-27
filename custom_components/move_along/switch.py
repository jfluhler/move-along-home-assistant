"""Sound and light, silence, and test mode."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SILENCE_MINUTES, TEST_MINUTES
from .entity import CAN_SILENCE, BoxEntity, MoveAlongConfigEntry, add_when_found, local_boxes


def _switch(key: str) -> SwitchEntityDescription:
    # All are settings, so that Home Assistant doesn't hand them to voice assistants unless someone chooses that.
    return SwitchEntityDescription(key=key, translation_key=key, entity_category=EntityCategory.CONFIG)


async def async_setup_entry(
    hass: HomeAssistant, entry: MoveAlongConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add them for every box."""
    add_when_found(
        entry,
        async_add_entities,
        local_boxes,
        lambda hubs, box: [
            SoundLightSwitch(hubs, box, _switch("sound_light")),
            SilenceSwitch(hubs, box, _switch("silence")),
            TestSwitch(hubs, box, _switch("test")),
        ],
    )


class SoundLightSwitch(BoxEntity, SwitchEntity):
    """Off: the box only reports. It switches sound and light together."""

    @property
    def is_on(self) -> bool:
        """Return it."""
        return self.settings.get("outputs") == "sound_light"

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Let it sound and flash."""
        await self._set(outputs="sound_light")

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Keep it quiet and dark."""
        await self._set(outputs="notify")


class SilenceSwitch(BoxEntity, SwitchEntity):
    """No sound and light for a while. It ends by itself."""

    _attr_supported_features = CAN_SILENCE

    @property
    def is_on(self) -> bool:
        """Return it."""
        return bool(self.settings.get("silenced_until"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Say when it ends."""
        return {"until": self.settings.get("silenced_until")}

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Silence it for an hour."""
        await self.async_silence(SILENCE_MINUTES)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """End it early."""
        await self.async_silence(0)

    async def async_silence(self, minutes: int) -> None:
        """Silence it for a chosen time."""
        await self._set(silence_minutes=minutes)


class TestSwitch(BoxEntity, SwitchEntity):
    """React at once, with a short sound. It ends by itself."""

    @property
    def is_on(self) -> bool:
        """Return it."""
        return bool(self.settings.get("test_until"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Say when it ends."""
        return {"until": self.settings.get("test_until")}

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Test for ten minutes."""
        await self._set(test_minutes=TEST_MINUTES)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """End it early."""
        await self._set(test_minutes=0)
