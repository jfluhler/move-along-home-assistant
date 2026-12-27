"""The controls, with a made-up hub on the other side of the broker."""

import hashlib
import hmac
import json

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_mqtt_message

from custom_components.move_along.const import DOMAIN
from custom_components.move_along.signing import Broker, make_code, read_result, sign_change

KEY = "0123456789abcdef" * 4
HUB, BOX, SESSION = "A1B2C3D4E5F6", "MA-ABCD2345", "00112233AABBCCDD"
SETTINGS = {
    "motion_detection": "on", "outputs": "sound_light", "alarm_seconds": 30, "check_in_minutes": 5,
    "motion_seconds": 3, "motion_window_s": 10, "has_schedule": False,
}  # fmt: skip


def signature(mark: str, payload: str, key: str = KEY) -> str:
    return hmac.new(bytes.fromhex(key), (mark + "\n" + payload).encode(), hashlib.sha256).hexdigest()


class FakeHub:
    """Does what the firmware does with changes."""

    def __init__(self, hass, mqtt_mock):
        self.hass, self.changes, self.settings, self.answer, self.answer_key = hass, [], dict(SETTINGS), {"ok": True}, KEY
        self.session, self.number = SESSION, 0
        mqtt_mock.async_publish.side_effect = self.receive

    def control(self, **change):
        state = {"hub": HUB, "mode": "local", "session": self.session, "key": True, "boxes": [BOX], **change}
        async_fire_mqtt_message(self.hass, f"movealong/hub/{HUB}/control", json.dumps(state))

    def box(self, **more):
        state = {"box": BOX, "name": "Gate", "settings": self.settings, **more}
        async_fire_mqtt_message(self.hass, f"movealong/box/{BOX}/state", json.dumps(state))

    async def receive(self, topic, payload, qos=0, retain=False, **_):
        if topic != f"movealong/hub/{HUB}/control/set":
            return
        assert not retain and len(payload) <= 900
        message = json.loads(payload)
        assert message["signature"] == signature("movealong-change-1", message["payload"])
        change = json.loads(message["payload"])
        assert change["hub"] == HUB and change["number"] > self.number
        self.number = change["number"]
        self.changes.append(change.get("set"))
        if self.answer is None:
            return
        answer = {"hub": HUB, "session": self.session, "number": self.number, **self.answer}
        if change["session"] != self.session:
            answer = {**answer, "ok": False, "error": "session", "text": "The hub has restarted"}
            self.control()
        text = json.dumps(answer)
        signed = {"payload": text, "signature": signature("movealong-result-1", text, self.answer_key)}
        async_fire_mqtt_message(self.hass, f"movealong/hub/{HUB}/control/result", json.dumps(signed))


@pytest.fixture
async def hub(hass, mqtt_mock):
    """One hub with one box."""
    entry = MockConfigEntry(domain=DOMAIN, data={"key": KEY})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    fake = FakeHub(hass, mqtt_mock)
    fake.control()
    fake.box()
    await hass.async_block_till_done()
    return fake


def entity(hass, platform: str, key: str, owner: str = BOX) -> str:
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{owner}_{key}")


def state(hass, platform: str, key: str, owner: str = BOX) -> str:
    return hass.states.get(entity(hass, platform, key, owner)).state


async def call(hass, domain: str, action: str, platform: str, key: str, **data) -> None:
    await hass.services.async_call(domain, action, {"entity_id": entity(hass, platform, key), **data}, blocking=True)


def test_signatures() -> None:
    """The same numbers as in the tests of the hub's firmware."""
    key = bytes(range(32)).hex()
    assert signature("movealong-change-1", "{}", key) == "1efb02f72bbbb0d226e4ef78f50589e19afe6edc4c5ab7db1739345488036abb"
    assert json.loads(sign_change(key, {}))["signature"] == signature("movealong-change-1", "{}", key)
    for bad in ("", "7", "[]", "null", '{"payload":1,"signature":"a"}', '{"payload":"{}","signature":null}', '{"payload":"{}","signature":"é"}'):
        assert read_result(key, bad) is None
    code = make_code(key, Broker("mqtts://10.0.0.6", "hub", "é", ""))
    assert code.startswith("MOVEALONG1.") and "=" not in code


async def test_every_control(hass, hub) -> None:
    """Each one sends what the hub understands."""
    assert [state(hass, "number", k) for k in ("alarm_seconds", "motion_seconds", "motion_window_s", "check_in_minutes")] == ["30", "3", "10", "5"]
    assert state(hass, "sensor", "managed_by", HUB) == "home_assistant"
    await call(hass, "number", "set_value", "number", "alarm_seconds", value=45)
    await call(hass, "switch", "turn_off", "switch", "sound_light")
    await call(hass, "switch", "turn_on", "switch", "silence")
    await call(hass, "switch", "turn_off", "switch", "silence")
    await call(hass, DOMAIN, "silence", "switch", "silence", minutes=90)
    await call(hass, "switch", "turn_on", "switch", "test")
    await call(hass, "select", "select_option", "select", "motion_detection", option="off")
    assert hub.changes == [
        {"alarm_seconds": 45}, {"outputs": "notify"}, {"silence_minutes": 60}, {"silence_minutes": 0}, {"silence_minutes": 90},
        {"test_minutes": 10}, {"motion_detection": "off"},
    ]  # fmt: skip
    with pytest.raises(ServiceValidationError):
        await call(hass, "select", "select_option", "select", "motion_detection", option="schedule")
    registry = er.async_get(hass)
    assert all(e.entity_category for e in registry.entities.values() if e.platform == DOMAIN), "not for voice assistants by default"


async def test_waiting_settings(hass, hub) -> None:
    """What the box gets at its next check-in counts."""
    hub.box(next_settings={**SETTINGS, "alarm_seconds": 99, "has_schedule": True, "motion_detection": "schedule"})
    await hass.async_block_till_done()
    assert (state(hass, "number", "alarm_seconds"), state(hass, "sensor", "delivery"), state(hass, "select", "motion_detection")) == ("99", "waiting", "schedule")
    hub.box()
    await hass.async_block_till_done()
    assert (state(hass, "number", "alarm_seconds"), state(hass, "sensor", "delivery")) == ("30", "applied")


async def test_refusals(hass, hub, monkeypatch) -> None:
    """People see why something didn't work."""

    async def fails(text: str) -> None:
        with pytest.raises(HomeAssistantError) as error:
            await call(hass, "switch", "turn_on", "switch", "silence")
        assert text in str(error.value) or text == error.value.translation_key, error.value

    hub.answer = {"ok": False, "error": "refused", "text": "Too much"}
    await fails("refused")
    hub.answer_key = "f" * 64
    hub.answer = {"ok": False, "error": "signature", "text": "Wrong"}
    await fails("wrong_key")
    monkeypatch.setattr("custom_components.move_along.hubs.ANSWER_SECONDS", 0.05)
    hub.answer = {"ok": True}  # Signed with a key that isn't ours, so it says nothing
    await fails("no_answer")
    hub.answer = None
    await fails("no_answer")


async def test_a_restarted_hub(hass, hub, monkeypatch) -> None:
    """A change that was signed for the time before the restart is signed again."""
    hub.session = "FFEEDDCCBBAA9988"
    await call(hass, "switch", "turn_on", "switch", "silence")
    assert hub.changes == [{"silence_minutes": 60}] * 2


async def test_who_is_in_charge(hass, hub) -> None:
    """Controls only work while the hub lets them."""
    for change, managed in (({"key": False}, "needs_code"), ({"mode": "cloud"}, "cloud")):
        hub.control(**change)
        await hass.async_block_till_done()
        assert (state(hass, "switch", "silence"), state(hass, "sensor", "managed_by", HUB)) == ("unavailable", managed)
    hub.control()
    async_fire_mqtt_message(hass, f"movealong/hub/{HUB}/status", "offline")
    await hass.async_block_till_done()
    assert state(hass, "switch", "silence") == "unavailable"


async def test_nonsense_from_the_broker(hass, hub) -> None:
    """Anyone with a login can send anything."""
    for topic in (f"hub/{HUB}/control", f"hub/{HUB}/control/result", f"hub/{HUB}/state", f"hub/{HUB}/status", f"box/{BOX}/state"):
        for payload in ("", "null", "[]", "7", "{", "[" * 100_000, '{"payload":{},"signature":1}', '{"name":[],"settings":1,"box":[]}',
                        json.dumps({"hub": HUB, "mode": "local", "boxes": "MA-ABCD2345", "key": 1}),
                        json.dumps({"box": BOX, "settings": {"alarm_seconds": "x", "motion_detection": [], "silenced_until": 1}, "next_settings": 3})):  # fmt: skip
            async_fire_mqtt_message(hass, f"movealong/{topic}", payload)
        await hass.async_block_till_done()
    async_fire_mqtt_message(hass, f"movealong/hub/{HUB}/status", "online")
    hub.control()
    hub.box()
    await hass.async_block_till_done()
    assert state(hass, "number", "alarm_seconds") == "30"
