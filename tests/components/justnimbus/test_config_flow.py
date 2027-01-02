"""Test the JustNimbus config flow."""

import asyncio
import socket
from unittest.mock import AsyncMock, MagicMock, patch

from justnimbus.exceptions import (
    InvalidClientID,
    JustNimbusConnectionError,
    JustNimbusError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components import dhcp
from homeassistant.components.device_tracker import (
    CONNECTED_DEVICE_REGISTERED,
    ConnectedDeviceData,
)
from homeassistant.components.justnimbus.const import CONF_ZIP_CODE, DOMAIN
from homeassistant.const import CONF_CLIENT_ID, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData, UnknownFlow
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.setup import async_setup_component

from .conftest import (
    FIXTURE_LOCAL_USER_INPUT,
    FIXTURE_OLD_USER_INPUT,
    FIXTURE_UNIQUE_ID,
    FIXTURE_USER_INPUT,
    FakeLocalClient,
)

CLOUD_ERROR_CASES = [
    pytest.param(
        InvalidClientID(client_id="test_id"),
        {"base": "invalid_auth"},
        id="invalid_auth",
    ),
    pytest.param(
        JustNimbusError("api error"),
        {"base": "cannot_connect"},
        id="cannot_connect",
    ),
    pytest.param(
        RuntimeError("unexpected"),
        {"base": "unknown"},
        id="unknown",
    ),
]

LOCAL_ERROR_CASES = [
    pytest.param(
        JustNimbusConnectionError("connection failed"),
        {"base": "cannot_connect"},
        id="connection_error",
    ),
    pytest.param(
        RuntimeError("unexpected"),
        {"base": "unknown"},
        id="unknown",
    ),
]

DHCP_DISCOVERY = DhcpServiceInfo(
    ip="192.168.178.100",
    hostname="justnimbus",
    macaddress="aabbccddeeff",
)
DHCP_UNIQUE_ID = "aa:bb:cc:dd:ee:ff"


def _dhcp_discovery(ip: str = "192.168.178.100") -> DhcpServiceInfo:
    """Build a DHCP discovery info payload for the test controller MAC."""
    return DhcpServiceInfo(
        ip=ip,
        hostname="justnimbus",
        macaddress="aabbccddeeff",
    )


def _addrinfo(
    *ips: str,
) -> list[tuple[socket.AddressFamily, socket.SocketKind, int, str, tuple[str, int]]]:
    """Build a getaddrinfo response tuple list for the given IP strings."""
    return [
        (
            socket.AF_INET6 if ":" in ip else socket.AF_INET,
            socket.SOCK_STREAM,
            6,
            "",
            (ip, 0),
        )
        for ip in ips
    ]


async def _init_menu_step(hass: HomeAssistant, step_id: str) -> str:
    """Start the user menu flow and select a menu option."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"

    result2 = await hass.config_entries.flow.async_configure(
        flow_id=result["flow_id"],
        user_input={"next_step_id": step_id},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == step_id
    assert result2["errors"] == {}
    return result2["flow_id"]


@pytest.mark.usefixtures("mock_cloud_client")
async def test_cloud_form(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test cloud setup flow."""
    flow_id = await _init_menu_step(hass, "cloud")

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "JustNimbus"
    assert result["data"] == FIXTURE_USER_INPUT
    assert result["result"].unique_id == FIXTURE_UNIQUE_ID
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(("side_effect", "errors"), CLOUD_ERROR_CASES)
async def test_cloud_form_errors(
    hass: HomeAssistant,
    mock_cloud_client: MagicMock,
    mock_setup_entry: AsyncMock,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test cloud setup error handling and recovery."""
    flow_id = await _init_menu_step(hass, "cloud")
    mock_cloud_client.get_data.side_effect = side_effect

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_USER_INPUT,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors

    mock_cloud_client.get_data.side_effect = None
    result2 = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "JustNimbus"
    assert result2["data"] == FIXTURE_USER_INPUT
    assert result2["result"].unique_id == FIXTURE_UNIQUE_ID
    assert len(mock_setup_entry.mock_calls) == 1


async def test_cloud_abort_already_configured(
    hass: HomeAssistant, mock_cloud_config_entry: MockConfigEntry
) -> None:
    """Test we abort when the cloud device is already configured."""
    mock_cloud_config_entry.add_to_hass(hass)
    flow_id = await _init_menu_step(hass, "cloud")

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_USER_INPUT,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_flow(hass: HomeAssistant, mock_cloud_client: MagicMock) -> None:
    """Test reauth goes directly to cloud step, handles errors, and updates entry."""
    mock_config = MockConfigEntry(
        domain=DOMAIN, unique_id="test_id", data=FIXTURE_OLD_USER_INPUT
    )
    mock_config.add_to_hass(hass)

    result = await mock_config.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"

    mock_cloud_client.get_data.side_effect = InvalidClientID(client_id="test_id")
    result_err = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        FIXTURE_USER_INPUT,
    )
    assert result_err["type"] is FlowResultType.FORM
    assert result_err["errors"] == {"base": "invalid_auth"}

    mock_cloud_client.get_data.side_effect = None
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        FIXTURE_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reauth_successful"
    assert mock_config.data == FIXTURE_USER_INPUT
    assert mock_config.unique_id == FIXTURE_UNIQUE_ID


@pytest.mark.parametrize(
    ("user_input", "expected_host", "expected_port"),
    [
        pytest.param(
            {CONF_HOST: "  JustNimbus.LOCAL.  "},
            "justnimbus.local",
            1883,
            id="default_port_and_normalized_host",
        ),
        pytest.param(
            {CONF_HOST: "192.168.178.100", CONF_PORT: 1884},
            "192.168.178.100",
            1884,
            id="custom_port",
        ),
    ],
)
@pytest.mark.usefixtures("mock_local_client")
async def test_local_form(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    user_input: dict[str, str | int],
    expected_host: str,
    expected_port: int,
) -> None:
    """Test local MQTT setup flow with default and custom ports."""
    flow_id = await _init_menu_step(hass, "local")

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=user_input,
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"JustNimbus ({expected_host})"
    assert result["data"] == {CONF_HOST: expected_host, CONF_PORT: expected_port}
    assert result["result"].unique_id is None
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(("side_effect", "errors"), LOCAL_ERROR_CASES)
async def test_local_form_errors(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    mock_setup_entry: AsyncMock,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test local setup error handling and recovery."""
    flow_id = await _init_menu_step(hass, "local")
    mock_local_client.validate_connection.side_effect = side_effect

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_LOCAL_USER_INPUT,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "local"
    assert result["errors"] == errors

    mock_local_client.validate_connection.side_effect = None
    result2 = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_LOCAL_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "JustNimbus (192.168.178.100)"
    assert result2["data"] == FIXTURE_LOCAL_USER_INPUT
    assert result2["result"].unique_id is None
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    "invalid_host",
    [
        pytest.param("   ", id="whitespace_only"),
        pytest.param("bad host", id="embedded_space"),
    ],
)
@pytest.mark.usefixtures("mock_local_client")
async def test_local_form_invalid_host(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    invalid_host: str,
) -> None:
    """Test invalid hosts caught by JustNimbusLocalClient constructor validation."""
    flow_id = await _init_menu_step(hass, "local")

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input={CONF_HOST: invalid_host, CONF_PORT: 1883},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "local"
    assert result["errors"] == {"base": "cannot_connect"}

    result2 = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_LOCAL_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["result"].unique_id is None
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    "invalid_port",
    [
        pytest.param(0, id="zero"),
        pytest.param(70000, id="above_max"),
        pytest.param(True, id="bool"),
    ],
)
async def test_local_form_invalid_port_schema(
    hass: HomeAssistant, invalid_port: int | bool
) -> None:
    """Test cv.port rejects out-of-range and boolean ports at schema validation."""
    flow_id = await _init_menu_step(hass, "local")

    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(
            flow_id=flow_id,
            user_input={CONF_HOST: "192.168.178.100", CONF_PORT: invalid_port},
        )


@pytest.mark.parametrize(
    "duplicate_host",
    [
        pytest.param("192.168.178.100", id="exact"),
        pytest.param("  192.168.178.100.  ", id="whitespace_and_dot"),
    ],
)
async def test_local_abort_already_configured(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    duplicate_host: str,
) -> None:
    """Test we abort when the normalized local host and port are already configured."""
    mock_local_config_entry.add_to_hass(hass)
    flow_id = await _init_menu_step(hass, "local")

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input={CONF_HOST: duplicate_host, CONF_PORT: 1883},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_local_client")
async def test_local_same_host_different_port_allowed(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test configuring the same host on a different port is allowed."""
    mock_local_config_entry.add_to_hass(hass)
    flow_id = await _init_menu_step(hass, "local")

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input={CONF_HOST: "192.168.178.100", CONF_PORT: 1884},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "192.168.178.100", CONF_PORT: 1884}
    assert result["result"].unique_id is None
    mock_setup_entry.assert_any_call(hass, result["result"])


@pytest.mark.parametrize(
    ("initial_title", "new_input", "expected_title", "expected_data"),
    [
        pytest.param(
            "JustNimbus (192.168.178.100)",
            {CONF_HOST: "  192.168.178.200  ", CONF_PORT: 1884},
            "JustNimbus (192.168.178.200)",
            {CONF_HOST: "192.168.178.200", CONF_PORT: 1884},
            id="updates_default_title_and_normalizes_host",
        ),
        pytest.param(
            "Garden Rainwater",
            {CONF_HOST: "192.168.178.200", CONF_PORT: 1884},
            "Garden Rainwater",
            {CONF_HOST: "192.168.178.200", CONF_PORT: 1884},
            id="preserves_custom_title",
        ),
        pytest.param(
            "JustNimbus (192.168.178.100)",
            FIXTURE_LOCAL_USER_INPUT,
            "JustNimbus (192.168.178.100)",
            FIXTURE_LOCAL_USER_INPUT,
            id="unchanged_host_and_port",
        ),
    ],
)
@pytest.mark.usefixtures("mock_local_client", "mock_setup_entry")
async def test_reconfigure_local(
    hass: HomeAssistant,
    initial_title: str,
    new_input: dict[str, str | int],
    expected_title: str,
    expected_data: dict[str, str | int],
) -> None:
    """Test reconfiguring a local entry updates data and respects custom titles."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=initial_title,
        data=FIXTURE_LOCAL_USER_INPUT,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_local"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=new_input,
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"
    assert entry.title == expected_title
    assert entry.data == expected_data


@pytest.mark.parametrize(("side_effect", "errors"), LOCAL_ERROR_CASES)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_local_errors(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test error handling and recovery during local reconfiguration."""
    mock_local_config_entry.add_to_hass(hass)
    result = await mock_local_config_entry.start_reconfigure_flow(hass)

    mock_local_client.validate_connection.side_effect = side_effect
    new_input = {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=new_input,
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "reconfigure_local"
    assert result2["errors"] == errors

    mock_local_client.validate_connection.side_effect = None
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=new_input,
    )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reconfigure_successful"
    assert mock_local_config_entry.data == new_input


@pytest.mark.usefixtures("mock_local_client", "mock_setup_entry")
async def test_reconfigure_local_invalid_host(
    hass: HomeAssistant, mock_local_config_entry: MockConfigEntry
) -> None:
    """Test invalid host rejected by constructor during local reconfiguration."""
    mock_local_config_entry.add_to_hass(hass)
    result = await mock_local_config_entry.start_reconfigure_flow(hass)

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: "bad host", CONF_PORT: 1883},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "reconfigure_local"
    assert result2["errors"] == {"base": "cannot_connect"}

    new_input = {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=new_input,
    )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reconfigure_successful"
    assert mock_local_config_entry.data == new_input


async def test_reconfigure_local_already_configured(
    hass: HomeAssistant, mock_local_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring to another existing local entry aborts."""
    other_input = {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (192.168.178.200)",
        data=other_input,
    )
    mock_local_config_entry.add_to_hass(hass)
    other_entry.add_to_hass(hass)

    result = await mock_local_config_entry.start_reconfigure_flow(hass)
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=other_input,
    )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


async def test_local_form_concurrent_already_configured(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test duplicate entry created during MQTT validation aborts the second flow."""
    flow_id = await _init_menu_step(hass, "local")

    async def _add_concurrent_entry() -> None:
        MockConfigEntry(
            domain=DOMAIN,
            title="JustNimbus (192.168.178.100)",
            data=FIXTURE_LOCAL_USER_INPUT,
        ).add_to_hass(hass)

    mock_local_client.validate_connection.side_effect = _add_concurrent_entry

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_LOCAL_USER_INPUT,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(mock_setup_entry.mock_calls) == 0


@pytest.mark.parametrize(
    ("new_zip", "expected_unique_id"),
    [
        pytest.param("new_zip", "test_idnew_zip", id="changed_zip"),
        pytest.param("test_zip", FIXTURE_UNIQUE_ID, id="unchanged_zip"),
    ],
)
@pytest.mark.usefixtures("mock_cloud_client", "mock_setup_entry")
async def test_reconfigure_cloud(
    hass: HomeAssistant,
    mock_cloud_config_entry: MockConfigEntry,
    new_zip: str,
    expected_unique_id: str,
) -> None:
    """Test reconfiguring a cloud entry updates ZIP code while keeping client ID."""
    mock_cloud_config_entry.add_to_hass(hass)

    result = await mock_cloud_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_cloud"
    assert result["description_placeholders"] == {"client_id": "test_id"}

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_ZIP_CODE: new_zip},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"
    assert mock_cloud_config_entry.data == {
        CONF_CLIENT_ID: "test_id",
        CONF_ZIP_CODE: new_zip,
    }
    assert mock_cloud_config_entry.unique_id == expected_unique_id


@pytest.mark.parametrize(("side_effect", "errors"), CLOUD_ERROR_CASES)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_cloud_errors(
    hass: HomeAssistant,
    mock_cloud_config_entry: MockConfigEntry,
    mock_cloud_client: MagicMock,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test error handling and recovery during cloud reconfiguration."""
    mock_cloud_config_entry.add_to_hass(hass)
    result = await mock_cloud_config_entry.start_reconfigure_flow(hass)

    mock_cloud_client.get_data.side_effect = side_effect
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_ZIP_CODE: "new_zip"},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "reconfigure_cloud"
    assert result2["errors"] == errors

    mock_cloud_client.get_data.side_effect = None
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_ZIP_CODE: "new_zip"},
    )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reconfigure_successful"
    assert mock_cloud_config_entry.data == {
        CONF_CLIENT_ID: "test_id",
        CONF_ZIP_CODE: "new_zip",
    }


@pytest.mark.usefixtures("mock_cloud_client")
async def test_reconfigure_cloud_already_configured(
    hass: HomeAssistant, mock_cloud_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring to another existing cloud entry's ZIP aborts."""
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus",
        data={CONF_CLIENT_ID: "test_id", CONF_ZIP_CODE: "other_zip"},
        unique_id="test_idother_zip",
    )
    mock_cloud_config_entry.add_to_hass(hass)
    other_entry.add_to_hass(hass)

    result = await mock_cloud_config_entry.start_reconfigure_flow(hass)
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_ZIP_CODE: "other_zip"},
    )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


async def test_dhcp_discovery(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test DHCP discovery flow creates a local entry with MAC unique ID."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"] == {"host": "192.168.178.100"}
    assert mock_local_client.host == "192.168.178.100"
    assert mock_local_client.port == 1883

    progress = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(progress) == 1
    assert progress[0]["context"]["title_placeholders"] == {"host": "192.168.178.100"}

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "JustNimbus (192.168.178.100)"
    assert result2["data"] == FIXTURE_LOCAL_USER_INPUT
    assert result2["result"].unique_id == DHCP_UNIQUE_ID
    mock_local_client.validate_connection.assert_awaited_once()
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("initial_title", "expected_title"),
    [
        pytest.param(
            "JustNimbus (192.168.178.100)",
            "JustNimbus (192.168.178.200)",
            id="updates_default_title",
        ),
        pytest.param(
            "Garden Rainwater",
            "Garden Rainwater",
            id="preserves_custom_title",
        ),
    ],
)
async def test_dhcp_discovery_updates_ip(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    initial_title: str,
    expected_title: str,
) -> None:
    """Test DHCP discovery updates host and default title on a MAC-matched entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=initial_title,
        data={CONF_HOST: "192.168.178.100", CONF_PORT: 1884},
        unique_id=DHCP_UNIQUE_ID,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=_dhcp_discovery("192.168.178.200"),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.title == expected_title
    assert entry.data == {CONF_HOST: "192.168.178.200", CONF_PORT: 1884}
    mock_local_client.validate_connection.assert_not_called()


async def test_dhcp_discovery_ignored_entry_unchanged(
    hass: HomeAssistant, mock_local_client: FakeLocalClient
) -> None:
    """Test DHCP rediscovery aborts without mutating an ignored entry."""
    ignored_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Ignored",
        source=config_entries.SOURCE_IGNORE,
        data={},
        unique_id=DHCP_UNIQUE_ID,
    )
    ignored_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert ignored_entry.data == {}
    mock_local_client.validate_connection.assert_not_called()


async def test_dhcp_discovery_already_configured_manually(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
) -> None:
    """Test DHCP discovery aborts if the same host and port are manually configured."""
    mock_local_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_local_client.validate_connection.assert_not_called()


@pytest.mark.parametrize(("side_effect", "errors"), LOCAL_ERROR_CASES)
async def test_dhcp_discovery_errors(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test DHCP discovery aborts when MQTT validation fails."""
    mock_local_client.validate_connection.side_effect = side_effect

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == errors["base"]


@pytest.mark.usefixtures("mock_local_client")
async def test_dhcp_discovery_concurrent_manual_entry(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test confirming DHCP discovery aborts if a manual entry was added meantime."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"

    mock_local_config_entry.add_to_hass(hass)

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={},
    )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"
    assert len(mock_setup_entry.mock_calls) == 0


@pytest.mark.usefixtures("mock_local_client")
async def test_dhcp_discovery_refreshes_pending_flow_on_ip_change(
    hass: HomeAssistant, mock_setup_entry: AsyncMock
) -> None:
    """Test DHCP discovery refreshes a pending discovery when the IP changes."""
    first = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert first["type"] is FlowResultType.FORM
    assert first["step_id"] == "discovery_confirm"

    duplicate = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert duplicate["type"] is FlowResultType.ABORT
    assert duplicate["reason"] == "already_in_progress"

    updated = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=_dhcp_discovery("192.168.178.200"),
    )
    assert updated["type"] is FlowResultType.FORM
    assert updated["step_id"] == "discovery_confirm"
    assert updated["description_placeholders"] == {"host": "192.168.178.200"}

    progress = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(progress) == 1
    assert progress[0]["flow_id"] == updated["flow_id"]
    assert progress[0]["context"]["title_placeholders"] == {"host": "192.168.178.200"}

    created = await hass.config_entries.flow.async_configure(
        updated["flow_id"],
        user_input={},
    )
    await hass.async_block_till_done()

    assert created["type"] is FlowResultType.CREATE_ENTRY
    assert created["title"] == "JustNimbus (192.168.178.200)"
    assert created["data"] == {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}
    assert created["result"].unique_id == DHCP_UNIQUE_ID
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_local_client", "mock_setup_entry")
async def test_reconfigure_local_clears_dhcp_unique_id_on_host_change(
    hass: HomeAssistant,
) -> None:
    """Test reconfiguring a DHCP entry to another host clears MAC association."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (192.168.178.100)",
        data=FIXTURE_LOCAL_USER_INPUT,
        unique_id=DHCP_UNIQUE_ID,
    )
    entry.add_to_hass(hass)

    result_port = await entry.start_reconfigure_flow(hass)
    result_port2 = await hass.config_entries.flow.async_configure(
        result_port["flow_id"],
        user_input={CONF_HOST: "192.168.178.100", CONF_PORT: 1884},
    )
    await hass.async_block_till_done()
    assert result_port2["type"] is FlowResultType.ABORT
    assert result_port2["reason"] == "reconfigure_successful"
    assert entry.unique_id == DHCP_UNIQUE_ID

    # Changing the host clears the MAC association so the old controller cannot
    # overwrite the reconfigured entry via DHCP.
    result_host = await entry.start_reconfigure_flow(hass)
    result_host2 = await hass.config_entries.flow.async_configure(
        result_host["flow_id"],
        user_input={CONF_HOST: "192.168.178.200", CONF_PORT: 1883},
    )
    await hass.async_block_till_done()
    assert result_host2["type"] is FlowResultType.ABORT
    assert result_host2["reason"] == "reconfigure_successful"
    assert entry.unique_id is None
    assert entry.data == {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}

    rediscovered = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert rediscovered["type"] is FlowResultType.FORM
    assert rediscovered["step_id"] == "discovery_confirm"
    assert entry.data == {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}


async def test_dhcp_discovery_matches_resolved_hostname_entry(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    mock_cloud_config_entry: MockConfigEntry,
) -> None:
    """Test DHCP discovery aborts if a manual hostname entry resolves to the IP."""
    mock_cloud_config_entry.add_to_hass(hass)
    other_ip_entry = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (192.168.178.200)",
        data={CONF_HOST: "192.168.178.200", CONF_PORT: 1883},
    )
    other_ip_entry.add_to_hass(hass)
    hostname_entry = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (justnimbus.local)",
        data={CONF_HOST: "justnimbus.local", CONF_PORT: 1883},
    )
    hostname_entry.add_to_hass(hass)

    mock_getaddrinfo = AsyncMock(
        return_value=_addrinfo("fe80::1%eth0", "::ffff:192.168.178.100")
    )
    with patch.object(hass.loop, "getaddrinfo", mock_getaddrinfo):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DHCP_DISCOVERY,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hostname_entry.data == {CONF_HOST: "justnimbus.local", CONF_PORT: 1883}
    mock_getaddrinfo.assert_awaited_once_with(
        "justnimbus.local", None, type=socket.SOCK_STREAM
    )
    mock_local_client.validate_connection.assert_not_called()


@pytest.mark.usefixtures("mock_local_client")
async def test_dhcp_discovery_ignores_custom_port_entries(
    hass: HomeAssistant,
) -> None:
    """Test manual IP and hostname entries on non-default ports do not block DHCP."""
    MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (192.168.178.100)",
        data={CONF_HOST: "192.168.178.100", CONF_PORT: 1884},
    ).add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (justnimbus.local)",
        data={CONF_HOST: "justnimbus.local", CONF_PORT: 1884},
    ).add_to_hass(hass)

    mock_getaddrinfo = AsyncMock(return_value=_addrinfo("192.168.178.100"))
    with patch.object(hass.loop, "getaddrinfo", mock_getaddrinfo):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DHCP_DISCOVERY,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    mock_getaddrinfo.assert_not_awaited()


@pytest.mark.parametrize(
    "getaddrinfo_effect",
    [
        pytest.param(
            AsyncMock(return_value=_addrinfo("192.168.178.200")),
            id="different_ip",
        ),
        pytest.param(AsyncMock(side_effect=OSError("dns failed")), id="dns_error"),
        pytest.param(AsyncMock(side_effect=TimeoutError), id="dns_timeout"),
        pytest.param(
            AsyncMock(side_effect=UnicodeError("bad idna")), id="dns_unicode_error"
        ),
    ],
)
@pytest.mark.usefixtures("mock_local_client")
async def test_dhcp_discovery_ignores_non_matching_hostname_entries(
    hass: HomeAssistant,
    getaddrinfo_effect: AsyncMock,
) -> None:
    """Test DHCP discovery continues if existing hostnames do not resolve to IP."""
    hostname_entry = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (other.local)",
        data={CONF_HOST: "other.local", CONF_PORT: 1883},
    )
    hostname_entry.add_to_hass(hass)

    with patch.object(hass.loop, "getaddrinfo", getaddrinfo_effect):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DHCP_DISCOVERY,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"


@pytest.mark.usefixtures("mock_local_client")
async def test_dhcp_discovery_confirm_aborts_on_concurrent_hostname_entry(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test confirmation aborts if a manual hostname entry resolves to the IP."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"

    hostname_entry = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (justnimbus.local)",
        data={CONF_HOST: "justnimbus.local", CONF_PORT: 1883},
    )
    hostname_entry.add_to_hass(hass)

    addrinfo = [
        (
            socket.AF_INET,
            socket.SOCK_STREAM,
            6,
            "",
            ("192.168.178.100", 0),
        )
    ]
    with patch.object(hass.loop, "getaddrinfo", AsyncMock(return_value=addrinfo)):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={},
        )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"
    assert hostname_entry.data == {CONF_HOST: "justnimbus.local", CONF_PORT: 1883}
    assert len(mock_setup_entry.mock_calls) == 0


@pytest.mark.parametrize(
    "first_to_finish",
    [
        pytest.param("old", id="old_probe_finishes_first"),
        pytest.param("new", id="new_probe_finishes_first"),
    ],
)
async def test_dhcp_discovery_overlapping_probes_latest_wins(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    mock_setup_entry: AsyncMock,
    first_to_finish: str,
) -> None:
    """Test overlapping DHCP probes for the same MAC always keep the latest IP."""
    old_started = asyncio.Event()
    new_started = asyncio.Event()
    release_old = asyncio.Event()
    release_new = asyncio.Event()

    async def _validate_gate() -> None:
        if not old_started.is_set():
            old_started.set()
            await release_old.wait()
        else:
            new_started.set()
            await release_new.wait()

    mock_local_client.validate_connection.side_effect = _validate_gate

    old_task = asyncio.create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DHCP_DISCOVERY,
        )
    )
    await old_started.wait()

    new_task = asyncio.create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip="192.168.178.200",
                hostname="justnimbus",
                macaddress="aabbccddeeff",
            ),
        )
    )
    await new_started.wait()

    if first_to_finish == "old":
        release_old.set()
        old_result = await old_task
        release_new.set()
        new_result = await new_task
    else:
        release_new.set()
        new_result = await new_task
        release_old.set()
        old_result = await old_task

    assert old_result["type"] is FlowResultType.ABORT
    assert old_result["reason"] == "already_in_progress"
    assert new_result["type"] is FlowResultType.FORM
    assert new_result["step_id"] == "discovery_confirm"
    assert new_result["description_placeholders"] == {"host": "192.168.178.200"}

    progress = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(progress) == 1
    assert progress[0]["flow_id"] == new_result["flow_id"]

    created = await hass.config_entries.flow.async_configure(
        new_result["flow_id"],
        user_input={},
    )
    await hass.async_block_till_done()

    assert created["type"] is FlowResultType.CREATE_ENTRY
    assert created["data"] == {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}
    assert created["result"].unique_id == DHCP_UNIQUE_ID
    assert len(mock_setup_entry.mock_calls) == 1


async def test_dhcp_discovery_updates_entry_confirmed_during_new_probe(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test confirming an old discovery during a new probe updates the entry host."""
    old_flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert old_flow["type"] is FlowResultType.FORM

    probe_started = asyncio.Event()
    release_probe = asyncio.Event()

    async def _probe_gate() -> None:
        probe_started.set()
        await release_probe.wait()

    mock_local_client.validate_connection.side_effect = _probe_gate

    new_task = asyncio.create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip="192.168.178.200",
                hostname="justnimbus",
                macaddress="aabbccddeeff",
            ),
        )
    )
    await probe_started.wait()

    confirmed = await hass.config_entries.flow.async_configure(
        old_flow["flow_id"],
        user_input={},
    )
    await hass.async_block_till_done()
    assert confirmed["type"] is FlowResultType.CREATE_ENTRY
    entry = confirmed["result"]
    assert entry.data == FIXTURE_LOCAL_USER_INPUT
    assert len(mock_setup_entry.mock_calls) == 1

    release_probe.set()
    new_result = await new_task
    await hass.async_block_till_done()

    assert new_result["type"] is FlowResultType.ABORT
    assert new_result["reason"] == "already_configured"
    assert entry.data == {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}


@pytest.mark.usefixtures("mock_local_client")
async def test_dhcp_confirm_updates_existing_mac_entry_added_during_dns(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test confirmation updates an existing MAC entry added during DNS check."""
    other_hostname = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (other.local)",
        data={CONF_HOST: "other.local", CONF_PORT: 1883},
    )
    other_hostname.add_to_hass(hass)

    other_addr = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.178.250", 0))]
    with patch.object(hass.loop, "getaddrinfo", AsyncMock(return_value=other_addr)):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip="192.168.178.200",
                hostname="justnimbus",
                macaddress="aabbccddeeff",
            ),
        )
    assert result["type"] is FlowResultType.FORM

    existing_mac_entry = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (192.168.178.100)",
        data=FIXTURE_LOCAL_USER_INPUT,
        unique_id=DHCP_UNIQUE_ID,
    )

    async def _add_mac_entry_during_dns(*_args: object, **_kwargs: object) -> list:
        if not hass.config_entries.async_get_entry(existing_mac_entry.entry_id):
            existing_mac_entry.add_to_hass(hass)
        return other_addr

    with patch.object(hass.loop, "getaddrinfo", side_effect=_add_mac_entry_during_dns):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={},
        )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"
    assert existing_mac_entry.data == {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}
    assert len(mock_setup_entry.mock_calls) == 0


@pytest.mark.parametrize(
    "concurrent_host",
    [
        pytest.param("192.168.178.100", id="ip_entry_added_during_dns"),
        pytest.param("justnimbus.local", id="hostname_entry_added_during_dns"),
    ],
)
@pytest.mark.usefixtures("mock_local_client")
async def test_dhcp_confirm_rechecks_duplicates_added_during_dns(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    concurrent_host: str,
) -> None:
    """Test IP or hostname entries added during an unrelated DNS lookup abort."""
    other_hostname = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (other.local)",
        data={CONF_HOST: "other.local", CONF_PORT: 1883},
    )
    other_hostname.add_to_hass(hass)

    other_addr = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.178.250", 0))]
    match_addr = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.178.100", 0))]

    with patch.object(hass.loop, "getaddrinfo", AsyncMock(return_value=other_addr)):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DHCP_DISCOVERY,
        )
    assert result["type"] is FlowResultType.FORM

    added = False

    async def _dns_with_concurrent_entry(
        host: str, *_args: object, **_kwargs: object
    ) -> list:
        nonlocal added
        if host == "other.local" and not added:
            added = True
            MockConfigEntry(
                domain=DOMAIN,
                title=f"JustNimbus ({concurrent_host})",
                data={CONF_HOST: concurrent_host, CONF_PORT: 1883},
            ).add_to_hass(hass)
            return other_addr
        return match_addr

    with patch.object(hass.loop, "getaddrinfo", side_effect=_dns_with_concurrent_entry):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={},
        )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"
    assert len(mock_setup_entry.mock_calls) == 0


@pytest.mark.parametrize(
    "newest_ip",
    [
        pytest.param("192.168.178.250", id="newer_ip_update"),
        pytest.param("192.168.178.100", id="fresh_same_ip_announcement"),
    ],
)
async def test_dhcp_configured_entry_announcement_invalidates_stale_probe(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    mock_setup_entry: AsyncMock,
    newest_ip: str,
) -> None:
    """Test a newer configured-entry announcement invalidates a pending probe."""
    old_flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert old_flow["type"] is FlowResultType.FORM

    probe_started = asyncio.Event()
    release_probe = asyncio.Event()

    async def _probe_gate() -> None:
        probe_started.set()
        await release_probe.wait()

    mock_local_client.validate_connection.side_effect = _probe_gate

    stale_probe_task = asyncio.create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip="192.168.178.200",
                hostname="justnimbus",
                macaddress="aabbccddeeff",
            ),
        )
    )
    await probe_started.wait()

    confirmed = await hass.config_entries.flow.async_configure(
        old_flow["flow_id"],
        user_input={},
    )
    await hass.async_block_till_done()
    assert confirmed["type"] is FlowResultType.CREATE_ENTRY
    entry = confirmed["result"]
    assert len(mock_setup_entry.mock_calls) == 1

    newest_result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip=newest_ip,
            hostname="justnimbus",
            macaddress="aabbccddeeff",
        ),
    )
    assert newest_result["type"] is FlowResultType.ABORT
    assert newest_result["reason"] == "already_configured"
    assert entry.data == {CONF_HOST: newest_ip, CONF_PORT: 1883}

    release_probe.set()
    stale_result = await stale_probe_task
    await hass.async_block_till_done()

    assert stale_result["type"] is FlowResultType.ABORT
    assert stale_result["reason"] == "already_in_progress"
    assert entry.data == {CONF_HOST: newest_ip, CONF_PORT: 1883}


async def test_dhcp_discovery_retries_new_ip_after_failed_probe(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test a failed new-IP probe does not block a later retry for that IP."""
    old_flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert old_flow["type"] is FlowResultType.FORM

    new_discovery = DhcpServiceInfo(
        ip="192.168.178.200",
        hostname="justnimbus",
        macaddress="aabbccddeeff",
    )

    mock_local_client.validate_connection.side_effect = JustNimbusConnectionError(
        "offline"
    )
    failed = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=new_discovery,
    )
    assert failed["type"] is FlowResultType.ABORT
    assert failed["reason"] == "cannot_connect"

    # Original pending confirmation stays intact and deduplicates same-IP renewals.
    progress_after_fail = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(progress_after_fail) == 1
    assert progress_after_fail[0]["flow_id"] == old_flow["flow_id"]

    mock_local_client.validate_connection.side_effect = None
    duplicate_old = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert duplicate_old["type"] is FlowResultType.ABORT
    assert duplicate_old["reason"] == "already_in_progress"

    retried = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=new_discovery,
    )
    assert retried["type"] is FlowResultType.FORM
    assert retried["step_id"] == "discovery_confirm"
    assert retried["description_placeholders"] == {"host": "192.168.178.200"}

    progress = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(progress) == 1
    assert progress[0]["flow_id"] == retried["flow_id"]

    created = await hass.config_entries.flow.async_configure(
        retried["flow_id"],
        user_input={},
    )
    await hass.async_block_till_done()
    assert created["type"] is FlowResultType.CREATE_ENTRY
    assert created["data"] == {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_local_client")
async def test_dhcp_confirm_aborted_during_dns_does_not_overwrite_newer_entry(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test an old confirmation aborted during DNS cannot overwrite a newer entry."""
    other_hostname = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (other.local)",
        data={CONF_HOST: "other.local", CONF_PORT: 1883},
    )
    other_hostname.add_to_hass(hass)

    other_addr = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.178.250", 0))]
    with patch.object(hass.loop, "getaddrinfo", AsyncMock(return_value=other_addr)):
        old_flow = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DHCP_DISCOVERY,
        )
    assert old_flow["type"] is FlowResultType.FORM

    dns_started = asyncio.Event()
    release_dns = asyncio.Event()

    async def _slow_dns(*_args: object, **_kwargs: object) -> list:
        if not dns_started.is_set():
            dns_started.set()
            await release_dns.wait()
        return other_addr

    with patch.object(hass.loop, "getaddrinfo", side_effect=_slow_dns):
        old_confirm_task = asyncio.create_task(
            hass.config_entries.flow.async_configure(
                old_flow["flow_id"],
                user_input={},
            )
        )
        await dns_started.wait()

        new_flow = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=_dhcp_discovery("192.168.178.200"),
        )
        assert new_flow["type"] is FlowResultType.FORM

        new_confirmed = await hass.config_entries.flow.async_configure(
            new_flow["flow_id"],
            user_input={},
        )
        await hass.async_block_till_done()
        assert new_confirmed["type"] is FlowResultType.CREATE_ENTRY
        entry = new_confirmed["result"]
        assert entry.data == {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}

        release_dns.set()
        with pytest.raises(UnknownFlow):
            await old_confirm_task

    assert entry.data == {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2
    mock_setup_entry.assert_any_call(hass, entry)


async def test_dhcp_discovery_deduplicates_same_ip_mid_probe(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
) -> None:
    """Test a duplicate same-IP announcement during an active probe aborts."""
    probe_started = asyncio.Event()
    release_probe = asyncio.Event()

    async def _probe_gate() -> None:
        probe_started.set()
        await release_probe.wait()

    mock_local_client.validate_connection.side_effect = _probe_gate

    first_task = asyncio.create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DHCP_DISCOVERY,
        )
    )
    await probe_started.wait()

    duplicate = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert duplicate["type"] is FlowResultType.ABORT
    assert duplicate["reason"] == "already_in_progress"

    release_probe.set()
    first = await first_task
    assert first["type"] is FlowResultType.FORM
    assert first["step_id"] == "discovery_confirm"
    mock_local_client.validate_connection.assert_awaited_once()


async def test_dhcp_discovery_aborts_if_manual_entry_added_during_probe(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    mock_local_config_entry: MockConfigEntry,
) -> None:
    """Test a manual entry added during MQTT probing aborts DHCP discovery."""

    async def _add_manual_entry_during_probe() -> None:
        mock_local_config_entry.add_to_hass(hass)

    mock_local_client.validate_connection.side_effect = _add_manual_entry_during_probe

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []


@pytest.mark.parametrize(
    "mutation",
    [
        pytest.param("remove", id="entry_removed_during_dns"),
        pytest.param("port", id="entry_port_changed_during_dns"),
        pytest.param("host", id="entry_host_changed_during_dns"),
    ],
)
@pytest.mark.usefixtures("mock_local_client")
async def test_dhcp_discovery_ignores_stale_dns_match_after_entry_changes(
    hass: HomeAssistant,
    mutation: str,
) -> None:
    """Test a matching DNS reply does not abort if the entry changed mid-lookup."""
    hostname_entry = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (justnimbus.local)",
        data={CONF_HOST: "justnimbus.local", CONF_PORT: 1883},
    )
    hostname_entry.add_to_hass(hass)

    mutated = False

    async def _dns_with_mutation(host: str, *_args: object, **_kwargs: object) -> list:
        nonlocal mutated
        if host == "justnimbus.local" and not mutated:
            mutated = True
            if mutation == "remove":
                await hass.config_entries.async_remove(hostname_entry.entry_id)
            elif mutation == "port":
                hass.config_entries.async_update_entry(
                    hostname_entry,
                    data={CONF_HOST: "justnimbus.local", CONF_PORT: 1884},
                )
            else:
                hass.config_entries.async_update_entry(
                    hostname_entry,
                    data={CONF_HOST: "other.local", CONF_PORT: 1883},
                )
            return _addrinfo("192.168.178.100")
        return _addrinfo("192.168.178.250")

    with patch.object(hass.loop, "getaddrinfo", side_effect=_dns_with_mutation):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DHCP_DISCOVERY,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"


async def test_dhcp_discovery_keeps_newest_marker_when_probe_updates_confirmed_entry(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test a newer probe updating a confirmed entry invalidates an older probe."""
    old_flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert old_flow["type"] is FlowResultType.FORM

    probe_150_started = asyncio.Event()
    probe_200_started = asyncio.Event()
    release_150 = asyncio.Event()
    release_200 = asyncio.Event()

    async def _probe_gate() -> None:
        if not probe_150_started.is_set():
            probe_150_started.set()
            await release_150.wait()
        else:
            probe_200_started.set()
            await release_200.wait()

    mock_local_client.validate_connection.side_effect = _probe_gate

    probe_150_task = asyncio.create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=_dhcp_discovery("192.168.178.150"),
        )
    )
    await probe_150_started.wait()

    probe_200_task = asyncio.create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=_dhcp_discovery("192.168.178.200"),
        )
    )
    await probe_200_started.wait()

    confirmed = await hass.config_entries.flow.async_configure(
        old_flow["flow_id"],
        user_input={},
    )
    await hass.async_block_till_done()
    assert confirmed["type"] is FlowResultType.CREATE_ENTRY
    entry = confirmed["result"]
    assert len(mock_setup_entry.mock_calls) == 1

    release_200.set()
    result_200 = await probe_200_task
    await hass.async_block_till_done()
    assert result_200["type"] is FlowResultType.ABORT
    assert result_200["reason"] == "already_configured"
    assert entry.data == {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}

    release_150.set()
    result_150 = await probe_150_task
    await hass.async_block_till_done()
    assert result_150["type"] is FlowResultType.ABORT
    assert result_150["reason"] == "already_in_progress"
    assert entry.data == {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}


async def test_dhcp_discovery_bounce_back_via_dispatcher_keeps_original_ip(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test a controller bouncing .100 -> .200 -> .100 keeps the .100 confirmation."""
    assert await async_setup_component(hass, dhcp.DOMAIN, {})

    # Register an unrelated MAC so _latest_dhcp_host scans past non-matches.
    async_dispatcher_send(
        hass,
        CONNECTED_DEVICE_REGISTERED,
        ConnectedDeviceData(
            ip="192.168.178.99",
            mac="11:22:33:44:55:66",
            host_name="other-device",
        ),
    )
    async_dispatcher_send(
        hass,
        CONNECTED_DEVICE_REGISTERED,
        ConnectedDeviceData(
            ip="192.168.178.100",
            mac="AA:BB:CC:DD:EE:FF",
            host_name="justnimbus",
        ),
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    progress = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(progress) == 1
    flow_100_id = progress[0]["flow_id"]
    assert progress[0]["context"]["title_placeholders"] == {"host": "192.168.178.100"}

    probe_200_started = asyncio.Event()
    release_200 = asyncio.Event()

    async def _probe_200() -> None:
        probe_200_started.set()
        await release_200.wait()

    mock_local_client.validate_connection.side_effect = _probe_200

    async_dispatcher_send(
        hass,
        CONNECTED_DEVICE_REGISTERED,
        ConnectedDeviceData(
            ip="192.168.178.200",
            mac="AA:BB:CC:DD:EE:FF",
            host_name="justnimbus",
        ),
    )
    await probe_200_started.wait()

    # Controller moves back to .100: dhcp updates its cache and discovery_flow
    # drops the duplicate init because flow_100_id is still open for .100.
    async_dispatcher_send(
        hass,
        CONNECTED_DEVICE_REGISTERED,
        ConnectedDeviceData(
            ip="192.168.178.100",
            mac="AA:BB:CC:DD:EE:FF",
            host_name="justnimbus",
        ),
    )

    release_200.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    progress_after = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(progress_after) == 1
    assert progress_after[0]["flow_id"] == flow_100_id
    assert progress_after[0]["context"]["title_placeholders"] == {
        "host": "192.168.178.100"
    }

    created = await hass.config_entries.flow.async_configure(
        flow_100_id,
        user_input={},
    )
    await hass.async_block_till_done()
    assert created["type"] is FlowResultType.CREATE_ENTRY
    assert created["data"] == FIXTURE_LOCAL_USER_INPUT
    assert len(mock_setup_entry.mock_calls) == 1

    mock_local_client.validate_connection.side_effect = None
    unknown_mac = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip="192.168.178.210",
            hostname="justnimbus",
            macaddress="001122334455",
        ),
    )
    assert unknown_mac["type"] is FlowResultType.FORM
    assert unknown_mac["step_id"] == "discovery_confirm"
