"""A file people can attach to a question, without the key or what tells one box from another."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .entity import MoveAlongConfigEntry

PRIVATE = {"box", "boxes", "name", "session"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: MoveAlongConfigEntry) -> dict[str, Any]:
    """Return it."""
    hubs = entry.runtime_data
    return {
        "hubs": [
            {**async_redact_data(about, PRIVATE), "boxes": len(about["boxes"]), "online": hubs.online.get(hub)}
            for hub, about in hubs.hubs.items()
        ],
        "boxes": [async_redact_data(box, PRIVATE) for box in hubs.boxes.values()],
    }
