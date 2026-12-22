import ast
import asyncio
import logging
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from support import ROOT as root, HAError
from skzp_control.client.command_manager import CommandManager
from skzp_control.coordinator import SkzpCoordinator
from skzp_control.pending_change import PendingChangeMixin
from helpers import Bus, load_function


LIFECYCLE_CLASSES = (
    ('binary_sensor.py', 'DevStatusBinarySensor'),
    ('button.py', 'SkzpCommandButton'),
    ('number.py', 'SkzpNumber'),
    ('select.py', 'SkzpModeSelect'),
    ('sensor.py', 'SkzpSensor'),
    ('switch.py', 'SkzpSwitchBase'),
)


class LifecycleEntity:
    """Atrapa metod HA używanych przy dodawaniu i zmianie identyfikatora."""

    def __init__(self):
        self.added_count = 0
        self.id_changes = []
        self.remove_callbacks = []

    async def async_added_to_hass(self):
        self.added_count += 1

    def async_entity_id_changed(self, old_entity_id):
        self.id_changes.append((old_entity_id, self.entity_id))

    def async_on_remove(self, callback):
        self.remove_callbacks.append(callback)


def lifecycle_entity(filename, class_name):
    """Ładuje rzeczywiste metody cyklu życia z atrapą bazowej klasy HA."""
    tree = ast.parse((root / filename).read_text(encoding='utf-8-sig'))
    node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    methods = {'async_added_to_hass', 'async_entity_id_changed'}
    node.body = [n for n in node.body
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in methods]
    if {n.name for n in node.body} != methods:
        raise AssertionError(f'{class_name}: brak obsługi zmiany entity_id')
    env = {base.id: LifecycleEntity for base in node.bases}
    env.update(PendingChangeMixin=PendingChangeMixin, callback=lambda function: function)
    future = ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)
    module = ast.fix_missing_locations(ast.Module(body=[future, node], type_ignores=[]))
    exec(compile(module, filename, 'exec'), env)
    entity = env[class_name]()
    bus = Bus()
    entity._client = SimpleNamespace(
        hass=SimpleNamespace(bus=bus), update_event='controller_update', data={},
    )
    entity.entity_id = f'{filename[:-3]}.original'
    entity._attr_unique_id = 'entry_parameter'
    entity._handle_data_update = Mock()
    entity.async_get_last_number_data = AsyncMock(return_value=None)
    return entity, bus

class FakeEntity(PendingChangeMixin, SimpleNamespace):
    pass

class EntityRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_entity_id_change_preserves_listener_and_identity_all_platforms(self):
        for filename, class_name in LIFECYCLE_CLASSES:
            with self.subTest(platform=filename):
                entity, bus = lifecycle_entity(filename, class_name)
                await entity.async_added_to_hass()
                handler = entity._handle_data_update
                handler.assert_called_once_with(None)

                for index in range(2):
                    old_id = entity.entity_id
                    entity.entity_id = f'{filename[:-3]}.renamed_{index}'
                    entity.async_entity_id_changed(old_id)
                    self.assertEqual(entity.id_changes[-1], (old_id, entity.entity_id))
                    self.assertEqual(entity.added_count, 1)
                    self.assertEqual(entity._attr_unique_id, 'entry_parameter')
                    self.assertEqual(bus.listeners, [handler])
                    self.assertEqual(len(entity.remove_callbacks), 1)
                    bus.fire()
                    self.assertEqual(handler.call_count, index + 2)

                for remove in entity.remove_callbacks:
                    remove()
                self.assertFalse(bus.listeners)

    async def test_entity_id_change_preserves_pending_confirmation(self):
        for filename, class_name in LIFECYCLE_CLASSES:
            if filename not in {'number.py', 'select.py', 'switch.py'}:
                continue
            with self.subTest(platform=filename):
                entity, bus = lifecycle_entity(filename, class_name)
                entity._init_pending_change()
                entity._handle_data_update = Mock(side_effect=lambda _event:
                    entity._confirm_pending_change(entity._client.data.get('value')))
                await entity.async_added_to_hass()
                generation, confirmation = entity._begin_pending_change(42, 5)
                old_id = entity.entity_id
                entity.entity_id = f'{filename[:-3]}.renamed'
                entity.async_entity_id_changed(old_id)

                self.assertIs(entity._confirmation_event, confirmation)
                self.assertEqual(entity._send_generation, generation)
                self.assertIn(id(entity), entity._client.pending_entities)
                self.assertFalse(confirmation.is_set())
                entity._client.data['value'] = 42
                bus.fire()
                self.assertTrue(confirmation.is_set())
                entity._clear_pending_change()
                self.assertFalse(entity._client.pending_entities)
                for remove in entity.remove_callbacks:
                    remove()
                self.assertFalse(bus.listeners)

    async def test_one_sent_or_resent_log_per_successful_write_all_platforms(self):
        cases = (
            ('number.py', 'async_set_native_value', 10, dict(
                _confirmed_value=1, _attr_native_value=1, _number_send_delay=0, _key='x',
                _last_controller_value=None, _validate_min_max_pair=lambda _: None,
                _command_value=lambda value: value, _round=lambda value: value,
                _format_value=str)),
            ('select.py', 'async_select_option', 'active', dict(
                _modes={'active': 1}, _confirmed_option='off', _attr_current_option='off',
                _data_key='x', _last_controller_option=None)),
            ('switch.py', '_send_optimistic_command', True, dict(
                _confirmed_state=False, _attr_is_on=False, _last_controller_state=None)),
        )
        for filename, method, value, attrs in cases:
            logger = logging.getLogger('skzp_control.' + filename[:-3])
            operation = load_function(filename, method, dict(
                asyncio=asyncio, HomeAssistantError=HAError, _LOGGER=logger,
                resolve_parameter_write_key=lambda *_args: 'x', DOMAIN='skzp_control'))
            for outcome in ('first', 'retry', 'failed_write', 'unconfirmed'):
                with self.subTest(platform=filename, outcome=outcome):
                    client = SimpleNamespace(
                        command_manager=CommandManager(), command_retry_delay=0,
                        command_retry_count=1, command_pending_timeout=11,
                        data={}, host='host', port=1, translate=lambda key, **_kwargs: key,
                        send_command=AsyncMock())
                    client.log_command_sent = SkzpCoordinator.log_command_sent.__get__(client)
                    entity = FakeEntity(**attrs, _client=client, _attr_translation_key='sample', name='Sample',
                        _attr_translation_placeholders={},
                        async_write_ha_state=lambda: None, _apply_optimistic_state=lambda _: None)
                    entity._init_pending_change()
                    entity._async_wait_for_confirmation = AsyncMock(
                        side_effect=[True] if outcome == 'first' else
                        [False, False] if outcome == 'unconfirmed' else [False, True])
                    if outcome == 'failed_write':
                        client.send_command.side_effect = HAError(translation_key='not_connected')
                    for name in ('_restore_controller_value', '_restore_controller_option', '_restore_controller_state'):
                        setattr(entity, name, Mock())
                    args = (entity, value, {'x': '1'}) if filename == 'switch.py' else (entity, value)
                    if outcome == 'failed_write':
                        with self.assertNoLogs('skzp_control', level='DEBUG'):
                            with self.assertRaises(HAError):
                                await operation(*args)
                        messages, records = [], []
                    elif outcome == 'unconfirmed':
                        with self.assertLogs('skzp_control', level='DEBUG') as logs:
                            with self.assertRaises(HAError):
                                await operation(*args)
                        warnings = [record.getMessage() for record in logs.records
                                    if record.levelname == 'WARNING']
                        platform = filename[:-3]
                        self.assertEqual(len(warnings), 1)
                        self.assertIn(f'Change not confirmed: entity.{platform}.sample.name = ', warnings[0])
                        self.assertIsNone(entity._confirmation_event)
                        continue
                    else:
                        with self.assertLogs('skzp_control', level='DEBUG') as logs:
                            await operation(*args)
                        records = logs.records
                        messages = [record.getMessage() for record in records]
                    self.assertEqual(sum('Command sent:' in text for text in messages),
                                     0 if outcome == 'failed_write' else 1)
                    self.assertEqual(sum('Command resent:' in text for text in messages),
                                     1 if outcome == 'retry' else 0)
                    self.assertTrue(all(record.levelname == 'DEBUG' for record in records))
                    self.assertIsNone(entity._confirmation_event)
                    self.assertFalse(client.pending_entities)

    async def test_error_and_cancel_restore_all_platforms(self):
        # Sprawdź obsługę błędu i anulowania na metodach rzeczywistych encji.
        for filename, method, argument, attrs in (
            ('number.py', 'async_set_native_value', 10, dict(_confirmed_value=1, _attr_native_value=1, _number_send_delay=0, _key='x', _validate_min_max_pair=lambda _:None, _command_value=lambda x:x, _round=lambda x:x)),
            ('select.py', 'async_select_option', 'on', dict(_modes={'on':1}, _confirmed_option='off', _attr_current_option='off', _data_key='x')),
            ('switch.py', '_send_optimistic_command', True, dict(_confirmed_state=False, _attr_is_on=False)),
        ):
            tree = ast.parse((root / filename).read_text(encoding='utf-8'))
            node = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == method)
            scope = dict(asyncio=asyncio, time=time, HomeAssistantError=HAError, resolve_parameter_write_key=lambda *_:'x')
            exec(compile(ast.Module(body=[node], type_ignores=[]), filename, 'exec'), scope)
            for cancellation in (False, True):
                async def send(_):
                    if cancellation: raise asyncio.CancelledError()
                    raise HAError(translation_key='command_send_timeout')
                entity = FakeEntity(**attrs, _send_generation=0, _confirmation_event=None,
                    _client=SimpleNamespace(command_manager=CommandManager(), command_retry_delay=0, command_pending_timeout=11, command_retry_count=1, data={}, send_command=send),
                    async_write_ha_state=lambda:None)
                restored = []
                for name in ('_restore_controller_value', '_restore_controller_option', '_restore_controller_state'):
                    setattr(entity, name, lambda x:restored.append(x))
                entity._apply_optimistic_state = lambda _:None
                args = (entity, argument, {'x':1}) if filename == 'switch.py' else (entity, argument)
                try: await scope[method](*args)
                except (HAError, asyncio.CancelledError): pass
                else: raise AssertionError('missing exception')
                assert len(restored) == 1 and entity._confirmation_event is None and entity._pending_target is None
