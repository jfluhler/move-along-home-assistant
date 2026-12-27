"""What the hubs say over MQTT, and the changes for them."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from homeassistant.components import mqtt
from homeassistant.components.mqtt.models import ReceiveMessage
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN, ROOT
from .signing import read_result, sign_change

ANSWER_SECONDS = 10
HUB_ID = re.compile(r"[0-9A-Za-z]{1,32}")
BOX_ID = re.compile(r"MA-[0-9A-Z]{8}")


class Refused(HomeAssistantError):
    """A change that didn't work. "reason" is a translation key, or what the hub called it."""

    def __init__(self, reason: str, text: str = "") -> None:
        """Keep the reason, for the config flow."""
        super().__init__(translation_domain=DOMAIN, translation_key=reason, translation_placeholders={"text": text})
        self.reason = reason


def _object(payload: Any) -> dict[str, Any]:
    """Return the JSON object in a message. Anyone on the broker can send there, so it may be anything."""
    try:
        content = json.loads(payload)
    except (ValueError, TypeError, RecursionError):
        return {}
    return content if isinstance(content, dict) else {}


class Hubs:
    """Everything that is known about hubs and boxes, and the way to change them."""

    def __init__(self, hass: HomeAssistant, key: str) -> None:
        """Start with nothing. Everything needed is retained by the broker."""
        self.hass = hass
        self.key = key
        self.hubs: dict[str, dict[str, Any]] = {}
        self.hub_names: dict[str, str] = {}
        self.online: dict[str, bool] = {}
        self.boxes: dict[str, dict[str, Any]] = {}
        self._number = 0
        self._waiting: dict[tuple[str, int], asyncio.Future[dict[str, Any]]] = {}
        self._listeners: list[CALLBACK_TYPE] = []
        self._stop: list[CALLBACK_TYPE] = []

    async def start(self) -> None:
        """Listen to the broker."""
        for topic, handler in (
            (f"{ROOT}/hub/+/control", self._on_control),
            (f"{ROOT}/hub/+/control/result", self._on_result),
            (f"{ROOT}/hub/+/state", self._on_hub),
            (f"{ROOT}/hub/+/status", self._on_hub_status),
            (f"{ROOT}/box/+/state", self._on_box),
        ):
            self._stop.append(await mqtt.async_subscribe(self.hass, topic, handler, qos=1))

    @callback
    def stop(self) -> None:
        """Stop listening."""
        while self._stop:
            self._stop.pop()()

    @callback
    def listen(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call this after every piece of news."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def _tell(self) -> None:
        for listener in list(self._listeners):
            listener()

    # ---------- What the hubs say ----------

    @callback
    def _on_control(self, message: ReceiveMessage) -> None:
        hub = message.topic.split("/")[2]
        content = _object(message.payload)
        if not HUB_ID.fullmatch(hub):
            return
        if content.get("hub") != hub or content.get("mode") not in ("local", "cloud"):
            self.hubs.pop(hub, None)  # An empty message removes it
        else:
            boxes = content.get("boxes")
            self.hubs[hub] = {
                "local": content["mode"] == "local",
                "key": content.get("key") is True,
                "session": str(content.get("session", "")),
                "boxes": [box for box in boxes if isinstance(box, str) and BOX_ID.fullmatch(box)]
                if isinstance(boxes, list)
                else [],
            }
        self._tell()

    @callback
    def _on_hub(self, message: ReceiveMessage) -> None:
        name = _object(message.payload).get("name")
        hub = message.topic.split("/")[2]
        if isinstance(name, str) and name and self.hub_names.get(hub) != name:
            self.hub_names[hub] = name[:80]
            self._tell()

    @callback
    def _on_hub_status(self, message: ReceiveMessage) -> None:
        self.online[message.topic.split("/")[2]] = message.payload == "online"
        self._tell()

    @callback
    def _on_box(self, message: ReceiveMessage) -> None:
        box = message.topic.split("/")[2]
        content = _object(message.payload)
        if content.get("box") != box or not BOX_ID.fullmatch(box):
            self.boxes.pop(box, None)
        else:
            self.boxes[box] = content
        self._tell()

    @callback
    def _on_result(self, message: ReceiveMessage) -> None:
        hub = message.topic.split("/")[2]
        result = read_result(self.key, str(message.payload))
        if result is None:
            # Signed with another key, so this hub has a code that isn't the newest. It says so without a number.
            if _object(_object(message.payload).get("payload")).get("error") == "signature":
                for (waiting_hub, _), future in self._waiting.items():
                    if waiting_hub == hub and not future.done():
                        future.set_result({"ok": False, "error": "signature"})
            return
        if message.retain or result.get("hub") != hub:
            return
        future = self._waiting.get((hub, result.get("number")))
        if future and not future.done() and result.get("session") == self.hubs.get(hub, {}).get("session"):
            future.set_result(result)

    # ---------- Changes ----------

    def hub_of(self, box: str) -> str | None:
        """Return the hub that changes the settings of a box, if one does. Only the primary hub lists it."""
        hubs = [hub for hub, about in self.hubs.items() if about["local"] and box in about["boxes"]]
        return next((hub for hub in hubs if self.online.get(hub, True)), hubs[0] if hubs else None)

    def can_change(self, box: str) -> bool:
        """Return whether a change would have a chance."""
        hub = self.hub_of(box)
        return hub is not None and self.hubs[hub]["key"] and self.online.get(hub, True)

    async def change(self, box: str, settings: dict[str, Any]) -> None:
        """Change settings of a box, or raise why not. The box itself gets them at its next check-in."""
        hub = self.hub_of(box)
        if hub is None:
            raise Refused("not_local")
        if not self.hubs[hub]["key"]:
            raise Refused("no_key")
        await self._ask(hub, {"box": box, "set": settings})

    async def check(self, hub: str) -> None:
        """Raise why a hub doesn't take changes from here. Changes nothing."""
        await self._ask(hub, {"do": "check"})

    async def _ask(self, hub: str, what: dict[str, Any]) -> None:
        # The hub may have restarted a moment ago, and then its new session arrives with the refusal.
        for last_try in (False, True):
            result = await self._send(hub, what)
            if result.get("ok") is True:
                return
            error = str(result.get("error"))
            if error != "session" or last_try:
                raise Refused("wrong_key" if error == "signature" else "refused", str(result.get("text", error)))
            await asyncio.sleep(1)

    async def _send(self, hub: str, what: dict[str, Any]) -> dict[str, Any]:
        # The time in it lets the numbers go on after a restart of Home Assistant.
        self._number = number = max(self._number + 1, int(time.time() * 1000))
        session = self.hubs.get(hub, {}).get("session", "")
        message = sign_change(self.key, {"hub": hub, "session": session, "number": number, **what})
        future = self._waiting[(hub, number)] = self.hass.loop.create_future()
        try:
            await mqtt.async_publish(self.hass, f"{ROOT}/hub/{hub}/control/set", message, qos=1)
            async with asyncio.timeout(ANSWER_SECONDS):
                return await future
        except TimeoutError:
            raise Refused("no_answer") from None
        finally:
            del self._waiting[(hub, number)]
