"""Ładuje moduły integracji z minimalnymi atrapami Home Assistanta."""
import sys
import types
from pathlib import Path
from unittest.mock import Mock, AsyncMock
ROOT = Path(__file__).resolve().parents[1] / 'custom_components' / 'skzp_control'
pkg = types.ModuleType('skzp_control'); pkg.__path__ = [str(ROOT)]
sys.modules['skzp_control'] = pkg
class HAError(Exception):
    def __init__(self, **kwargs):
        self.key = kwargs.get('translation_key')
        self.kwargs = kwargs
        super().__init__(self.key)
for name in ('homeassistant', 'homeassistant.components', 'homeassistant.components.persistent_notification', 'homeassistant.config_entries', 'homeassistant.const', 'homeassistant.core', 'homeassistant.exceptions', 'homeassistant.helpers', 'homeassistant.helpers.entity_registry', 'homeassistant.helpers.device_registry', 'homeassistant.helpers.dispatcher', 'homeassistant.helpers.issue_registry', 'homeassistant.helpers.storage', 'homeassistant.helpers.translation', 'homeassistant.util', 'homeassistant.util.dt'):
    mod = types.ModuleType(name); mod.__path__ = []
    sys.modules[name] = mod
    if '.' in name:
        parent, child = name.rsplit('.', 1); setattr(sys.modules[parent], child, mod)
sys.modules['homeassistant.config_entries'].ConfigEntry = object
sys.modules['homeassistant.core'].HomeAssistant = object
sys.modules['homeassistant.core'].callback = lambda function: function
sys.modules['homeassistant.const'].CONF_HOST = 'host'
sys.modules['homeassistant.const'].CONF_PORT = 'port'
for name in ('ConfigEntryError', 'ConfigEntryNotReady', 'HomeAssistantError'):
    setattr(sys.modules['homeassistant.exceptions'], name, HAError)
sys.modules['homeassistant.helpers.device_registry'].DeviceInfo = dict
def _dispatcher_connect(hass, signal, target):
    targets = vars(hass).setdefault('dispatcher', {}).setdefault(signal, [])
    targets.append(target)
    return lambda: targets.remove(target)
def _dispatcher_send(hass, signal, *args):
    for target in list(vars(hass).get('dispatcher', {}).get(signal, [])):
        target(*args)
sys.modules['homeassistant.helpers.dispatcher'].async_dispatcher_connect = _dispatcher_connect
sys.modules['homeassistant.helpers.dispatcher'].async_dispatcher_send = _dispatcher_send
sys.modules['homeassistant.helpers.translation'].async_get_translations = AsyncMock(return_value={})
sys.modules['homeassistant.helpers.translation'].async_get_cached_translations = Mock(return_value={})
sys.modules['homeassistant.components.persistent_notification'].async_create = Mock()
sys.modules['homeassistant.components.persistent_notification'].async_dismiss = Mock()
sys.modules['homeassistant.helpers.issue_registry'].async_create_issue = Mock()
sys.modules['homeassistant.helpers.issue_registry'].async_delete_issue = Mock()
sys.modules['homeassistant.helpers.issue_registry'].IssueSeverity = types.SimpleNamespace(WARNING='warning')
sys.modules['homeassistant.helpers.storage'].Store = Mock(return_value=types.SimpleNamespace(async_remove=AsyncMock()))
from datetime import datetime as _datetime
sys.modules['homeassistant.util.dt'].now = _datetime.now
