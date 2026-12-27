"""Gets a broker ready for a hub: an encrypted connection and a login.

With the Mosquitto app (add-on) of Home Assistant, all of it is done here. Home Assistant may only read the /ssl folder, so an
own certificate goes into /share, together with a small file that Mosquitto reads when its option "customize" is on.
A certificate that somebody set up already is used as it is.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import ipaddress
import os
import re
import secrets
import ssl
import struct
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from homeassistant.core import HomeAssistant

from .signing import Broker

TLS_PORT = 8883
HUB_USER = "movealong-hub"
SSL_FOLDER = Path("/ssl")
SHARE_FOLDER = Path("/share")
OWN_FOLDER = "move_along"
CONF_NAME = "move_along.conf"
MAX_CERTIFICATE = 3000  # what a hub can store
YEARS = 10
START_SECONDS = 60
CERTIFICATE = re.compile(r"-----BEGIN CERTIFICATE-----[^-]+-----END CERTIFICATE-----")
HOST = re.compile(r"[A-Za-z0-9._-]{1,200}")


class SetupProblem(Exception):
    """Something the user has to know or do. The text is a key of the translations."""


def split_address(address: str) -> tuple[str, int]:
    """Return host and port, or raise. The hub has the same rules."""
    try:
        parts = urlsplit(address.strip().rstrip("/"))
        port = parts.port or TLS_PORT
    except ValueError:
        raise SetupProblem("wrong_address") from None
    if parts.scheme != "mqtts":
        raise SetupProblem("not_encrypted")
    if parts.path or parts.query or "@" in parts.netloc or not HOST.fullmatch(parts.hostname or ""):
        raise SetupProblem("wrong_address")
    if parts.hostname == "localhost" or str(parts.hostname).startswith("127."):
        raise SetupProblem("local_address")
    return str(parts.hostname), port


def make_address(host: str, port: int = TLS_PORT) -> str:
    """Return it as the hub wants it."""
    return f"mqtts://{host}" + ("" if port == TLS_PORT else f":{port}")


# ---------- Certificates ----------


def make_certificates(host: str) -> tuple[str, str, str]:
    """Return the certificate of a new authority, the broker's certificate and the broker's key, all in PEM.

    The authority's key is forgotten at once, so nobody can make another certificate that the hub would trust.
    """
    start = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
    end = start + datetime.timedelta(days=365 * YEARS)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Move Along broker {secrets.token_hex(4)}")])

    def usage(*, ca: bool) -> x509.KeyUsage:
        return x509.KeyUsage(
            digital_signature=not ca, key_cert_sign=ca, crl_sign=ca, content_commitment=False, key_encipherment=False,
            data_encipherment=False, key_agreement=False, encipher_only=False, decipher_only=False,
        )  # fmt: skip

    def begin(subject: x509.Name, public: ec.EllipticCurvePublicKey) -> x509.CertificateBuilder:
        return (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca_name)
            .public_key(public)
            .serial_number(x509.random_serial_number())
            .not_valid_before(start)
            .not_valid_after(end)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
        )

    ca = (
        begin(ca_name, ca_key.public_key())
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(usage(ca=True), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    try:
        name: x509.GeneralName = x509.IPAddress(ipaddress.ip_address(host))
    except ValueError:
        name = x509.DNSName(host)
    server = (
        begin(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host[:64])]), key.public_key())
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(usage(ca=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName([name]), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    private = key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return ca.public_bytes(pem).decode(), server.public_bytes(pem).decode(), private.decode()


def _find_certificates(folders: list[Path]) -> list[str]:
    """Return the public certificates in these folders, one by one. Private keys are never returned."""

    def read() -> Iterator[str]:
        for folder in folders:
            with contextlib.suppress(OSError):
                for path in sorted(folder.iterdir()):
                    if path.suffix not in (".crt", ".pem", ".cer") or not path.is_file() or path.stat().st_size > 100_000:
                        continue
                    with contextlib.suppress(OSError, ValueError):
                        yield from CERTIFICATE.findall(path.read_text())

    return list(dict.fromkeys(pem + "\n" for pem in read()))


def _context(certificate: str | None) -> ssl.SSLContext:
    """Check like the hub does. None: accept any, only to see whether something answers."""
    context = ssl.create_default_context(cadata=certificate or None)
    # The hub needs the authority itself, not just the broker's own certificate. But it doesn't ask for everything that
    # newer rules for certificates want.
    context.verify_flags &= ~(ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT)
    if certificate is None:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


# ---------- Connections ----------


@contextlib.asynccontextmanager
async def _connect(hass: HomeAssistant, host: str, port: int, certificate: str | None):
    context = await hass.async_add_executor_job(_context, certificate)
    async with asyncio.timeout(10):
        reader, writer = await asyncio.open_connection(host, port, ssl=context, server_hostname=host)
    try:
        yield reader, writer
    finally:
        writer.close()
        with contextlib.suppress(OSError, TimeoutError):
            async with asyncio.timeout(2):
                await writer.wait_closed()


async def _answers(hass: HomeAssistant, host: str, port: int) -> bool:
    try:
        async with _connect(hass, host, port, None):
            return True
    except (OSError, TimeoutError):
        return False


async def _trusts(hass: HomeAssistant, host: str, port: int, certificate: str) -> bool:
    try:
        async with _connect(hass, host, port, certificate):
            return True
    except (OSError, TimeoutError):
        return False


async def log_in(hass: HomeAssistant, broker: Broker) -> None:
    """Connect just like the hub will, or raise what is wrong."""
    host, port = split_address(broker.address)

    def text(value: str) -> bytes:
        data = value.encode()
        return struct.pack("!H", len(data)) + data

    flags = 0x02 | (0x80 if broker.user else 0) | (0x40 if broker.password else 0)
    body = text("MQTT") + bytes([4, flags, 0, 30]) + text(f"movealong-setup-{secrets.token_hex(4)}")
    body += (text(broker.user) if broker.user else b"") + (text(broker.password) if broker.password else b"")
    length, size = bytearray(), len(body)
    while True:
        size, part = size >> 7, size & 0x7F
        length.append(part | (0x80 if size else 0))
        if not size:
            break
    try:
        async with _connect(hass, host, port, broker.certificate) as (reader, writer):
            writer.write(b"\x10" + bytes(length) + body)
            async with asyncio.timeout(10):
                answer = await reader.readexactly(4)
            writer.write(b"\xe0\x00")
    except ssl.SSLCertVerificationError as err:
        raise SetupProblem("wrong_name" if "match" in err.verify_message else "wrong_certificate") from err
    except ssl.SSLError as err:
        raise SetupProblem("tls_failed") from err
    except (OSError, TimeoutError, asyncio.IncompleteReadError) as err:
        raise SetupProblem("cannot_connect") from err
    if answer[0] != 0x20 or answer[3] != 0:
        raise SetupProblem("wrong_login")


def check_certificate(text: str) -> str:
    """Return the certificate that somebody pasted, or raise."""
    text = text.strip()
    if "PRIVATE KEY" in text:
        raise SetupProblem("private_key")
    if text and not CERTIFICATE.search(text):
        raise SetupProblem("no_certificate")
    if len(text) > MAX_CERTIFICATE:
        raise SetupProblem("long_certificate")
    return text


# ---------- The Mosquitto app ----------


def _write(path: Path, content: str, mode: int) -> None:
    """Replace a file at once, and never leave a key readable for others."""
    fresh = path.with_name(path.name + ".new")
    fresh.unlink(missing_ok=True)
    with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "w") as file:
        file.write(content)
    fresh.replace(path)


def _add_encryption(host: str, folder: str) -> str:
    """Write the certificate and the file that turns encryption on. Return the authority's certificate."""
    own = SHARE_FOLDER / OWN_FOLDER
    own.mkdir(mode=0o700, exist_ok=True)
    (SHARE_FOLDER / folder).mkdir(exist_ok=True)
    ca, server, key = make_certificates(host)
    _write(own / "server.key", key, 0o600)
    _write(own / "server.crt", server, 0o644)
    _write(own / "ca.crt", ca, 0o644)
    # The paths are those of the app, which sees the same folder.
    lines = [
        "# Made by the Move Along integration, so that Move Along Hubs can connect with encryption.",
        "# Delete this file before you give Mosquitto a certificate of your own, because both would use the same port.",
        f"listener {TLS_PORT}",
        "protocol mqtt",
        f"certfile /share/{OWN_FOLDER}/server.crt",
        f"keyfile /share/{OWN_FOLDER}/server.key",
    ]
    _write(SHARE_FOLDER / folder / CONF_NAME, "\n".join(lines) + "\n", 0o644)
    return ca


def _look(options: dict[str, Any]) -> tuple[str, bool, bool]:
    """Return Mosquitto's folder for more settings, and whether there are other files in it, and an own certificate."""
    folder = str((options.get("customize") or {}).get("folder") or "mosquitto")
    if ".." in Path(folder).parts or Path(folder).is_absolute():
        raise SetupProblem("other_settings")
    found = {path.name for path in (SHARE_FOLDER / folder).glob("*.conf")}
    own = all(options.get(name) and (SSL_FOLDER / str(options[name])).is_file() for name in ("certfile", "keyfile"))
    return folder, bool(found - {CONF_NAME}), own


async def app_ready(hass: HomeAssistant) -> bool:
    """Return whether Home Assistant uses its own Mosquitto app, which can then be set up from here."""
    from homeassistant.components.mqtt.const import CONF_BROKER
    from homeassistant.components.mqtt.const import DOMAIN as MQTT_DOMAIN
    from homeassistant.helpers.hassio import is_hassio

    if not is_hassio(hass):
        return False
    from homeassistant.components.hassio import AddonError, AddonState

    entries = hass.config_entries.async_entries(MQTT_DOMAIN)
    if not entries or entries[0].data.get(CONF_BROKER) != "core-mosquitto":
        return False
    try:
        return (await _manager(hass).async_get_addon_info()).state is AddonState.RUNNING
    except AddonError:
        return False


def _manager(hass: HomeAssistant) -> Any:
    from homeassistant.components.mqtt.addon import get_addon_manager

    return get_addon_manager(hass)


async def prepare_app(hass: HomeAssistant, host: str) -> Broker:
    """Give Mosquitto encryption, if it has none, and a login for the hubs. Return what a hub needs."""
    from homeassistant.components.hassio import AddonError

    split_address(make_address(host))
    manager = _manager(hass)
    try:
        options = (await manager.async_get_addon_info()).options
        folder, others, own = await hass.async_add_executor_job(_look, options)
        certificate = await _existing_certificate(hass, host) if await _answers(hass, host, TLS_PORT) else None
        change: dict[str, Any] = {}
        if certificate is None and own:
            # Theirs has the port. Ours would keep Mosquitto from starting.
            raise SetupProblem("client_certificate" if options.get("require_certificate") else "unknown_certificate")
        if certificate is None:
            customize = options.get("customize") or {}
            if not customize.get("active") and others:
                raise SetupProblem("other_settings")  # Files that somebody turned off would start to count
            certificate = await hass.async_add_executor_job(_add_encryption, host, folder)
            change["customize"] = {**customize, "active": True, "folder": folder}
    except AddonError as err:
        raise SetupProblem("app_failed") from err
    except OSError as err:
        raise SetupProblem("no_files") from err

    # Another password each time, so a hub or a code that got lost can be locked out.
    password = secrets.token_urlsafe(24)
    logins = [login for login in options.get("logins") or [] if login.get("username") != HUB_USER]
    change["logins"] = [*logins, {"username": HUB_USER, "password": password}]
    broker = Broker(make_address(host), HUB_USER, password, certificate)
    try:
        await manager.async_set_addon_options({**options, **change})
        await manager.async_restart_addon()
        await _wait_for_login(hass, broker)
    except (AddonError, SetupProblem) as err:
        # Everything else in the house may need Mosquitto, so it has to run again as before.
        if "customize" in change:
            await hass.async_add_executor_job((SHARE_FOLDER / folder / CONF_NAME).unlink, True)
        with contextlib.suppress(AddonError):
            await manager.async_set_addon_options(options)
            await manager.async_restart_addon()
        raise SetupProblem("app_undone") from err
    return broker


async def _wait_for_login(hass: HomeAssistant, broker: Broker) -> None:
    """Return when the login works, or raise why it still doesn't after a while."""
    end = hass.loop.time() + START_SECONDS
    while True:
        try:
            return await log_in(hass, broker)
        except SetupProblem:
            if hass.loop.time() > end:
                raise
            await asyncio.sleep(1)


async def _existing_certificate(hass: HomeAssistant, host: str) -> str | None:
    """Find what the hub has to trust for the encryption that is there. Empty: a well-known authority signed it."""
    if await _trusts(hass, host, TLS_PORT, ""):
        return ""
    folders = [SHARE_FOLDER / OWN_FOLDER, SSL_FOLDER]
    for certificate in await hass.async_add_executor_job(_find_certificates, folders):
        if len(certificate) <= MAX_CERTIFICATE and await _trusts(hass, host, TLS_PORT, certificate):
            return certificate
    return None
