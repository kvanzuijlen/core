"""Diagnostics support for JustNimbus."""

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_CLIENT_ID, CONF_HOST
from homeassistant.core import HomeAssistant

from .const import CONF_ZIP_CODE
from .coordinator import JustNimbusConfigEntry, JustNimbusLocalCoordinator

TO_REDACT = {CONF_CLIENT_ID, CONF_HOST, CONF_ZIP_CODE}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: JustNimbusConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    return {
        "entry_data": async_redact_data(entry.data, TO_REDACT),
        "connection_type": (
            "local" if isinstance(coordinator, JustNimbusLocalCoordinator) else "cloud"
        ),
        "data": asdict(coordinator.data),
    }
