"""Move Along: change the settings of outdoor motion alarms through their hub, without a cloud."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.components import mqtt
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import service
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.typing import ConfigType

from .const import CONF_KEY, DOMAIN, MAX_SILENCE_MINUTES
from .entity import CAN_SILENCE, MoveAlongConfigEntry
from .hubs import Hubs

PLATFORMS = [Platform.NUMBER, Platform.SELECT, Platform.SENSOR, Platform.SWITCH]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Add the action that silences for a chosen time."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        "silence",
        entity_domain=SWITCH_DOMAIN,
        schema={vol.Required("minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=MAX_SILENCE_MINUTES))},
        func="async_silence",
        required_features=[CAN_SILENCE],
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MoveAlongConfigEntry) -> bool:
    """Listen to the hubs."""
    if not await mqtt.async_wait_for_mqtt_client(hass):
        raise ConfigEntryNotReady(translation_domain=DOMAIN, translation_key="no_mqtt")
    hubs = Hubs(hass, entry.data[CONF_KEY])
    entry.async_on_unload(hubs.stop)
    entry.runtime_data = hubs
    await hubs.start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MoveAlongConfigEntry) -> bool:
    """Stop."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(hass: HomeAssistant, entry: MoveAlongConfigEntry, device: DeviceEntry) -> bool:
    """Let people delete hubs and boxes that are gone."""
    known = set(entry.runtime_data.hubs) | {box for hub in entry.runtime_data.hubs.values() for box in hub["boxes"]}
    return not any(domain == DOMAIN and identifier in known for domain, identifier in device.identifiers)
