"""Uruchamianie i zamykanie integracji."""
import asyncio
import logging
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from .clock_check import clock_issue_id
from .const import (
    CONF_COMMAND_CONFIRM_TIMEOUT,
    CONF_KNOWN_ENTITIES,
    DEFAULT_COMMAND_CONFIRM_TIMEOUT,
    DOMAIN,
    PROFILE_STORAGE_VERSION,
    PROFILE_STORES,
)
from .device import (
    SUPPORTED_DEVICE_MODELS,
    detect_supported_device_model,
    entry_title,
    legacy_entry_titles,
)
from .coordinator import SkzpCoordinator, no_data_notification_id
from .profiles import profile_storage_key

_LOGGER = logging.getLogger(__name__)

# Wpisy z trwającą awarią; pamiętane między kolejnymi próbami uruchomienia.
DATA_OUTAGES = f"{DOMAIN}_outages"

PLATFORMS = ["sensor", "binary_sensor", "number", "select", "button", "switch"]

def _migrate_entry_title(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Dopisuje port do automatycznego tytułu starszego wpisu."""
    host = entry.data[CONF_HOST]
    for title in legacy_entry_titles(host):
        if entry.title == title:
            model = title[: -len(f" ({str(host).strip()})")]
            new_title = entry_title(model, host, entry.data[CONF_PORT])
            hass.config_entries.async_update_entry(entry, title=new_title)
            return


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Aktualizuje opcje zapisane przez starszą wersję integracji."""
    if entry.version == 1 and entry.minor_version < 2:
        options = dict(entry.options)
        # Do 0.6.0 zapisywano domyślne 5 s, za krótkie dla ramek co 3 s.
        if options.get(CONF_COMMAND_CONFIRM_TIMEOUT) == 5:
            options[CONF_COMMAND_CONFIRM_TIMEOUT] = DEFAULT_COMMAND_CONFIRM_TIMEOUT
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Konfiguruje integrację na podstawie wpisu konfiguracyjnego."""
    host = entry.data[CONF_HOST]
    port = entry.data[CONF_PORT]
    _migrate_entry_title(hass, entry)

    outages: set[str] = hass.data.setdefault(DATA_OUTAGES, set())
    skzp_client = SkzpCoordinator(
        hass,
        host,
        port,
        entry.entry_id,
        entry.options,
        outage_active=entry.entry_id in outages,
    )
    try:
        await skzp_client.start()
        # Model i pełna ramka danych są wymagane przed utworzeniem encji.
        data_ready = await skzp_client.wait_for_data(
            timeout=skzp_client.no_data_timeout
        )
    except (Exception, asyncio.CancelledError):
        await skzp_client.stop(dismiss_notification=False)
        raise

    dev_type = skzp_client.data.get("DevType")
    if not data_ready or not isinstance(dev_type, str) or not dev_type.strip():
        skzp_client.create_no_data_notification()
        outages.add(entry.entry_id)
        await skzp_client.stop(dismiss_notification=False)
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="initial_data_timeout",
            translation_placeholders={
                "host": host,
                "port": str(port),
                "seconds": f"{skzp_client.no_data_timeout:g}",
            },
        )

    outages.discard(entry.entry_id)
    if detect_supported_device_model(dev_type) not in SUPPORTED_DEVICE_MODELS:
        await skzp_client.stop()
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="unsupported_model",
            translation_placeholders={"model": dev_type},
        )

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = skzp_client

    try:
        if CONF_KNOWN_ENTITIES not in entry.options:
            from .config_entity_selection import build_entity_choices
            from .entity_layout import (
                existing_buffer_sensor_keys,
                initialize_entity_selection,
            )

            choices = build_entity_choices(
                skzp_client.model,
                skzp_client.data,
                existing_buffer_sensor_keys(hass, entry.entry_id),
            )
            initialize_entity_selection(hass, entry, choices)
        skzp_client.platform_device_type = skzp_client.data.get("DevType")
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except (Exception, asyncio.CancelledError):
        hass.data[DOMAIN].pop(entry.entry_id, None)
        await skzp_client.stop()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Wyładowuje integrację i zamyka jej połączenie TCP."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unload_ok:
        return False

    client: "SkzpCoordinator | None" = hass.data.get(DOMAIN, {}).pop(
        entry.entry_id, None
    )
    if client:
        await client.stop()

    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Usuwa zgłoszenia, powiadomienie, pamięć o awarii i profile usuniętego wpisu."""
    persistent_notification.async_dismiss(hass, no_data_notification_id(entry.entry_id))
    hass.data.get(DATA_OUTAGES, set()).discard(entry.entry_id)
    ir.async_delete_issue(hass, DOMAIN, clock_issue_id(entry.entry_id))
    hass.data.get(PROFILE_STORES, {}).pop(entry.entry_id, None)
    await Store(hass, PROFILE_STORAGE_VERSION, profile_storage_key(entry.entry_id)).async_remove()
