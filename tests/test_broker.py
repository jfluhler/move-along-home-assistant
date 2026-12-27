"""Preparing a broker, with a real encrypted connection to a very small one."""

import asyncio
import contextlib
import json
import socket
import ssl
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.move_along import broker as b
from custom_components.move_along.const import DOMAIN

HOST = "mqtt.test"


@pytest.fixture
async def port(tmp_path, socket_enabled):
    """A server that accepts one login. It never says more than CONNACK."""
    ca, certificate, key = b.make_certificates(HOST)
    for name, content in (("ca.crt", ca), ("server.crt", certificate), ("server.key", key)):
        (tmp_path / name).write_text(content)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(tmp_path / "server.crt", tmp_path / "server.key")

    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def serve() -> None:
        while True:
            try:
                plain, _ = listener.accept()
            except OSError:
                return  # The test is over
            with contextlib.suppress(OSError), context.wrap_socket(plain, server_side=True) as client:
                data = client.recv(500)
                client.send(bytes([0x20, 2, 0, 0 if data.endswith(b"\x00\x03hub\x00\x06secret") else 5]))

    thread = threading.Thread(target=serve)
    thread.start()
    connect = asyncio.open_connection
    with patch.object(b.asyncio, "open_connection", lambda _host, _port, **more: connect("127.0.0.1", port, **more)):
        yield SimpleNamespace(ca=ca, certificate=certificate, folder=tmp_path)
    listener.shutdown(socket.SHUT_RDWR)
    listener.close()
    thread.join()


def test_addresses() -> None:
    """The hub has the same rules."""
    assert b.split_address(" mqtts://10.0.0.6/ ") == ("10.0.0.6", 8883)
    assert b.split_address("mqtts://broker.lan:1234") == ("broker.lan", 1234)
    for bad, why in (("mqtt://a", "not_encrypted"), ("10.0.0.6", "not_encrypted"), ("mqtts://", "wrong_address"), ("mqtts://a:99999", "wrong_address"),
                     ("mqtts://u:p@a", "wrong_address"), ("mqtts://a/b", "wrong_address"), ("mqtts://localhost", "local_address"), ("mqtts://127.0.0.1", "local_address")):  # fmt: skip
        with pytest.raises(b.SetupProblem, match=why):
            b.split_address(bad)


async def test_log_in(hass, port) -> None:
    """Everything a hub would stumble over is found here."""
    await b.log_in(hass, b.Broker(f"mqtts://{HOST}", "hub", "secret", port.ca))
    for address, password, certificate, why in (
        (HOST, "wrong", port.ca, "wrong_login"),
        (HOST, "secret", "", "wrong_certificate"),
        (HOST, "secret", port.certificate, "wrong_certificate"),
        ("other.test", "secret", port.ca, "wrong_name"),
    ):
        with pytest.raises(b.SetupProblem, match=why):
            await b.log_in(hass, b.Broker(f"mqtts://{address}", "hub", password, certificate))


class App:
    """The Mosquitto app, as far as the Supervisor tells about it."""

    def __init__(self, **options):
        self.options = {
            "logins": [{"username": "other", "password": "keep"}, {"username": b.HUB_USER, "password": "old"}], "require_certificate": False,
            "certfile": "fullchain.pem", "keyfile": "privkey.pem", "customize": {"active": False, "folder": "mosquitto"}, **options,
        }  # fmt: skip
        self.async_restart_addon = AsyncMock()

    async def async_get_addon_info(self):
        return SimpleNamespace(options=json.loads(json.dumps(self.options)))

    async def async_set_addon_options(self, options):
        self.options = options


async def prepare(hass, tmp_path, app, *, answers=False, existing=None, login=None):
    for name in ("share", "ssl"):
        (tmp_path / name).mkdir(exist_ok=True)
    with (
        patch.object(b, "SHARE_FOLDER", tmp_path / "share"),
        patch.object(b, "SSL_FOLDER", tmp_path / "ssl"),
        patch.object(b, "_manager", return_value=app),
        patch.object(b, "_answers", AsyncMock(return_value=answers)),
        patch.object(b, "_existing_certificate", AsyncMock(return_value=existing)),
        patch.object(b, "log_in", AsyncMock(side_effect=login)),
        patch.object(b, "START_SECONDS", 0),
    ):
        return await b.prepare_app(hass, "10.0.0.6")


async def test_app_without_encryption(hass, tmp_path) -> None:
    """Only what is needed changes."""
    app = App()
    before = json.loads(json.dumps(app.options))
    broker = await prepare(hass, tmp_path, app)
    assert (broker.address, broker.user) == ("mqtts://10.0.0.6", b.HUB_USER)
    assert broker.certificate == (tmp_path / "share/move_along/ca.crt").read_text()
    assert len(broker.certificate) < b.MAX_CERTIFICATE and "PRIVATE" not in broker.certificate
    assert (tmp_path / "share/move_along/server.key").stat().st_mode & 0o777 == 0o600
    assert "listener 8883" in (tmp_path / "share/mosquitto/move_along.conf").read_text()
    logins = [{"username": "other", "password": "keep"}, {"username": b.HUB_USER, "password": broker.password}]
    assert app.options == {**before, "customize": {"active": True, "folder": "mosquitto"}, "logins": logins}
    app.async_restart_addon.assert_awaited_once()


async def test_app_with_encryption(hass, tmp_path) -> None:
    """A certificate that is there stays."""
    app = App()
    assert (await prepare(hass, tmp_path, app, answers=True, existing="")).certificate == ""
    assert app.options["customize"]["active"] is False
    assert not list((tmp_path / "share").iterdir())


async def test_app_undone(hass, tmp_path) -> None:
    """When Mosquitto doesn't come back with encryption, it runs again as before."""
    app = App(customize={"active": True, "folder": "mosquitto"})
    before = json.loads(json.dumps(app.options))
    with pytest.raises(b.SetupProblem, match="app_undone"):
        await prepare(hass, tmp_path, app, login=b.SetupProblem("cannot_connect"))
    assert app.options == before
    assert app.async_restart_addon.await_count == 2
    assert not (tmp_path / "share/mosquitto/move_along.conf").exists()


async def test_app_left_alone(hass, tmp_path) -> None:
    """When it isn't clear what would happen, nothing does."""
    (tmp_path / "share/mosquitto").mkdir(parents=True)
    (tmp_path / "share/mosquitto/acl.conf").write_text("acl_file /share/x")
    (tmp_path / "ssl").mkdir()
    app = App()
    with pytest.raises(b.SetupProblem, match="other_settings"):
        await prepare(hass, tmp_path, app)
    with pytest.raises(b.SetupProblem, match="other_settings"):
        await prepare(hass, tmp_path, App(customize={"active": True, "folder": "../config"}))
    for name in ("fullchain.pem", "privkey.pem"):
        (tmp_path / "ssl" / name).write_text("x")
    with pytest.raises(b.SetupProblem, match="unknown_certificate"):
        await prepare(hass, tmp_path, app, answers=True)
    app.async_restart_addon.assert_not_awaited()
    assert app.options == App().options


async def test_flow_with_any_broker(hass, mqtt_mock) -> None:
    """Without the app, people enter what they have."""
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": "user"})
    assert result["step_id"] == "broker"
    given = {"address": "mqtts://10.0.0.6", "user": "hub", "password": "secret"}
    for change, why in (({"address": "mqtt://10.0.0.6"}, "not_encrypted"), ({"certificate": "-----BEGIN PRIVATE KEY-----"}, "private_key"), ({"certificate": "x"}, "no_certificate")):
        result = await flow.async_configure(result["flow_id"], {**given, **change})
        assert result["errors"] == {"base": why}
    with patch("custom_components.move_along.config_flow.log_in", AsyncMock()):
        result = await flow.async_configure(result["flow_id"], given)
    assert result["step_id"] == "code"
    with patch("custom_components.move_along.config_flow.HUB_SECONDS", 0.1):
        result = await flow.async_configure(result["flow_id"], {"later": False})
    assert result["errors"] == {"base": "no_hub"}
    result = await flow.async_configure(result["flow_id"], {"later": True})
    assert result["type"] == "create_entry"
    assert set(result["data"]) == {"key"}, "the broker's password isn't kept"
    assert (await flow.async_init(DOMAIN, context={"source": "user"}))["reason"] == "single_instance_allowed"


async def test_flow_without_mqtt(hass) -> None:
    """Say what is missing."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["reason"] == "no_mqtt"
