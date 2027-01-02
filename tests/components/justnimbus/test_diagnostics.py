"""Tests for JustNimbus diagnostics."""

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.core import HomeAssistant

from .conftest import LOCAL_MODEL_DATA, FakeLocalClient, setup_integration


@pytest.mark.usefixtures("mock_cloud_client")
async def test_cloud_entry_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_cloud_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test config entry diagnostics for a cloud entry redact credentials."""
    await setup_integration(hass, mock_cloud_config_entry)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_cloud_config_entry
    )
    assert result == snapshot


async def test_local_entry_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
    snapshot: SnapshotAssertion,
) -> None:
    """Test config entry diagnostics for a local MQTT entry."""
    await setup_integration(hass, mock_local_config_entry)
    mock_local_client.push_state(LOCAL_MODEL_DATA)
    await hass.async_block_till_done()

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_local_config_entry
    )
    assert result == snapshot
