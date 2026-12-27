"""Let Home Assistant find the integration in this repository."""

import pytest


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    return


@pytest.fixture(name="mock_bluetooth_adapters")
def _no_bluetooth():
    """Nothing here uses Bluetooth, and this keeps its libraries out of the tests."""
    return


@pytest.fixture(name="expected_lingering_timers")
def _mqtt_keeps_a_timer():
    """The one of the MQTT integration, which these tests never stop."""
    return True
