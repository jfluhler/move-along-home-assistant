"""Guided setup: get the broker ready, show one code for the hub, and check that the hub took it."""

from __future__ import annotations

import asyncio
from typing import Any

import voluptuous as vol
from homeassistant.components import mqtt
from homeassistant.components.network import async_get_source_ip
from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigFlow, ConfigFlowResult
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
from homeassistant.helpers.service_info.mqtt import MqttServiceInfo

from .broker import SetupProblem, app_ready, check_certificate, log_in, prepare_app, split_address
from .const import CONF_KEY, DOCUMENTATION, DOMAIN
from .hubs import Hubs, Refused
from .signing import Broker, make_code, new_key

HUB_SECONDS = 25
CONF_HOST, CONF_ADDRESS, CONF_USER, CONF_PASSWORD, CONF_CERTIFICATE = "host", "address", "user", "password", "certificate"
CONF_CODE, CONF_LATER = "code", "later"
LINES = TextSelector(TextSelectorConfig(multiline=True))
SECRET = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off"))


class MoveAlongConfigFlow(ConfigFlow, domain=DOMAIN):
    """Everything up to the switch at the hub, which an owner has to use."""

    VERSION = 1

    def __init__(self) -> None:
        """Start with a key of its own. A new code always has a new key, so an old code is worth nothing."""
        self._key = new_key()
        self._host = ""
        self._broker: Broker | None = None
        self._problem: str | None = None
        self._task: asyncio.Task[Broker] | None = None

    async def async_step_mqtt(self, discovery_info: MqttServiceInfo) -> ConfigFlowResult:
        """A hub on the broker is ready for this."""
        if not discovery_info.payload:
            return self.async_abort(reason="invalid_discovery_info")
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask before anything changes."""
        if user_input is not None:
            return await self.async_step_broker_choice()
        self._set_confirm_only()
        return self.async_show_form(step_id="confirm", description_placeholders={"url": DOCUMENTATION})

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Somebody added the integration."""
        await self.async_set_unique_id(DOMAIN, raise_on_progress=False)
        return await self.async_step_broker_choice()

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Make a new code. The old one stops working when the hub gets the new one."""
        return await self.async_step_broker_choice()

    async def async_step_broker_choice(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose who sets up the broker."""
        if not self.hass.config_entries.async_loaded_entries(mqtt.DOMAIN):
            return self.async_abort(reason="no_mqtt", description_placeholders={"url": DOCUMENTATION})
        if await app_ready(self.hass):
            return self.async_show_menu(step_id="broker_choice", menu_options=["app", "broker"])
        return await self.async_step_broker()

    # ---------- The Mosquitto app ----------

    async def async_step_app(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Say what is going to change, and ask for the address."""
        if user_input is not None:
            self._host = user_input[CONF_HOST].strip()
            self._task = None
            return await self.async_step_app_work()
        host = self._host
        if not host:
            try:
                host = await async_get_source_ip(self.hass) or ""
            except HomeAssistantError:
                host = ""
        errors = {"base": self._problem} if self._problem else {}
        return self.async_show_form(
            step_id="app",
            data_schema=vol.Schema({vol.Required(CONF_HOST, default=host): str}),
            errors=errors,
            description_placeholders={"url": DOCUMENTATION},
        )

    async def async_step_app_work(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Do it."""
        if self._task is None:
            self._task = self.hass.async_create_task(prepare_app(self.hass, self._host))
        if not self._task.done():
            return self.async_show_progress(step_id="app_work", progress_action="app_work", progress_task=self._task)
        try:
            self._broker = self._task.result()
        except SetupProblem as err:
            self._problem = str(err)
            return self.async_show_progress_done(next_step_id="app")
        return self.async_show_progress_done(next_step_id="code")

    # ---------- Any other broker ----------

    async def async_step_broker(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for what the hub needs, and try it."""
        errors: dict[str, str] = {}
        given = user_input or {}
        if user_input is not None:
            try:
                split_address(user_input[CONF_ADDRESS])
                broker = Broker(
                    user_input[CONF_ADDRESS].strip().rstrip("/"),
                    user_input.get(CONF_USER, "").strip(),
                    user_input.get(CONF_PASSWORD, ""),
                    check_certificate(user_input.get(CONF_CERTIFICATE, "")),
                )
                await log_in(self.hass, broker)
            except SetupProblem as err:
                errors["base"] = str(err)
            else:
                self._broker = broker
                return await self.async_step_code()
        schema = vol.Schema(
            {
                vol.Required(CONF_ADDRESS, default=given.get(CONF_ADDRESS, "mqtts://")): str,
                vol.Optional(CONF_USER, description={"suggested_value": given.get(CONF_USER)}): str,
                vol.Optional(CONF_PASSWORD): SECRET,
                vol.Optional(CONF_CERTIFICATE, description={"suggested_value": given.get(CONF_CERTIFICATE)}): LINES,
            }
        )
        return self.async_show_form(
            step_id="broker", data_schema=schema, errors=errors, description_placeholders={"url": DOCUMENTATION}
        )

    # ---------- The code ----------

    async def async_step_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the code, and wait until a hub took it."""
        assert self._broker is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            problem = None if user_input.get(CONF_LATER) else await self._hub_problem()
            if problem is None:
                return self._finish()
            errors["base"] = problem
        code = make_code(self._key, self._broker)
        schema = vol.Schema(
            {
                vol.Optional(CONF_CODE, description={"suggested_value": code}): LINES,
                vol.Required(CONF_LATER, default=False): bool,
            }
        )
        return self.async_show_form(
            step_id="code", data_schema=schema, errors=errors, description_placeholders={"url": DOCUMENTATION}
        )

    def _finish(self) -> ConfigFlowResult:
        data = {CONF_KEY: self._key}
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_reload_and_abort(self._get_reconfigure_entry(), data=data)
        return self.async_create_entry(title="Move Along", data=data)

    async def _hub_problem(self) -> str | None:
        """Wait for a hub that takes changes with this key. Return what is wrong if none does."""
        hubs = Hubs(self.hass, self._key)
        await hubs.start()
        try:
            problem = "no_hub"
            end = self.hass.loop.time() + HUB_SECONDS
            while self.hass.loop.time() < end:
                await asyncio.sleep(1)
                for hub, about in list(hubs.hubs.items()):
                    if not hubs.online.get(hub, True):
                        continue
                    if not about["local"] or not about["key"]:
                        problem = "still_cloud"
                        continue
                    try:
                        await hubs.check(hub)
                    except Refused as err:
                        problem = "old_code" if err.reason == "wrong_key" else "no_answer"
                    else:
                        return None
            return problem
        finally:
            hubs.stop()
