"""Dane diagnostyczne integracji."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .clock_check import clock_offset_seconds
from .const import CONF_DISABLED_ENTITIES, CONF_KNOWN_ENTITIES, DOMAIN
from .value_decoder import get_active_alarms, read_controller_time

TO_REDACT = {"DevId", "DevPin", "Token"}
# Wybór encji to długie listy, które nie pomagają w diagnozie.
_SKIPPED_OPTIONS = {CONF_DISABLED_ENTITIES, CONF_KNOWN_ENTITIES}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Zwraca aktualne dane sterownika do pobrania jako plik diagnostyczny."""
    client = hass.data[DOMAIN][entry.entry_id]
    age = client.last_data_age
    alarms = client.data.get("Alarms")
    controller_time = read_controller_time(client.data.get("TimeStamp"))

    return {
        "model": client.model,
        "connected": client.connected,
        "available": client.available,
        "last_data_age_seconds": None if age is None else round(age, 1),
        "active_alarms": sorted(get_active_alarms(alarms)) if alarms else [],
        "controller_time": controller_time,
        "clock_offset_seconds": None if controller_time is None
        else clock_offset_seconds(controller_time, dt_util.now()),
        "profile_sending": bool(getattr(client, "profile_import_active", False)),
        "panel_connection_indicator": client.panel_ping_enabled,
        "options": {key: value for key, value in entry.options.items() if key not in _SKIPPED_OPTIONS},
        "controller_data": async_redact_data(dict(client.data), TO_REDACT),
    }
