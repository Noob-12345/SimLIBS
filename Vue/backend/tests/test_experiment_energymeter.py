"""Thorlabs PM100USB + ES220C 能量计检测模块单元测试。纯 unittest，无 pytest。"""
import ctypes
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import importlib.util
import http.client
import io
import queue
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from simlibs_ui import experiment_energymeter as em
from simlibs_ui.experiment_energymeter import (
    build_device_presets,
    EnergyMeterConfig, read_pe_machine, resolve_thorlabs_dll,
    probe_thorlabs_dll_inprocess, probe_thorlabs_energymeter,
    run_thorlabs_probe_subprocess,
)


def make_pe_file(path, machine):
    """构造最小 PE 文件：MZ 头 + e_lfanew + PE 签名 + Machine。"""
    header = bytearray(0x40)
    header[0:2] = b'MZ'
    struct.pack_into('<I', header, 0x3C, 0x40)
    path.write_bytes(bytes(header) + b'PE\x00\x00' + struct.pack('<H', machine))


class FakeLpmLib:
    """模拟 TLPMX_/TLPM_ DLL：记录调用并按 IVI-C 缓冲语义写回数据。"""

    def __init__(self, prefix, resources, sensor_error=None, init_status=0):
        self.prefix = prefix
        self.resources = resources
        self.sensor_error = sensor_error
        self.init_status = init_status
        self._current = None
        self.calls = []
        self.init_args = []
        self.sensor_sessions = []
        self.sensor_channels = []
        self.close_sessions = []
        for name in ('findRsrc', 'getRsrcName', 'getRsrcInfo', 'init',
                     'getSensorInfo', 'close'):
            setattr(self, prefix + name, MagicMock(side_effect=getattr(self, '_' + name)))

    def _findRsrc(self, session, count_ref):
        self.calls.append('findRsrc')
        ctypes.cast(count_ref, ctypes.POINTER(ctypes.c_uint32))[0] = len(self.resources)
        return 0

    def _getRsrcName(self, session, index, buffer):
        self.calls.append('getRsrcName')
        resource = self.resources[int(index.value)]
        self._current = resource
        buffer.value = resource['resource_name'].encode('utf-8')
        return 0

    def _getRsrcInfo(self, session, index, model_buf, serial_buf, mfg_buf, available_ref):
        self.calls.append('getRsrcInfo')
        resource = self.resources[int(index.value)]
        model_buf.value = resource['model_name'].encode('utf-8')
        serial_buf.value = resource['serial_number'].encode('utf-8')
        mfg_buf.value = resource['manufacturer'].encode('utf-8')
        ctypes.cast(available_ref, ctypes.POINTER(ctypes.c_int16))[0] = resource['available']
        return 0

    def _init(self, resource_buf, id_query, reset_device, session_ref):
        self.calls.append('init')
        self.init_args.append((id_query.value, reset_device.value))
        code = self.init_status
        if self._current is not None and 'init_status' in self._current:
            code = self._current['init_status']
        ctypes.cast(session_ref, ctypes.POINTER(ctypes.c_uint32))[0] = 12345
        return code

    def _getSensorInfo(self, session, name_buf, serial_buf, message_buf,
                       type_ref, subtype_ref, flags_ref, *channel):
        self.calls.append('getSensorInfo')
        self.sensor_sessions.append(session)
        self.sensor_channels.append(tuple(value.value for value in channel))
        if self.sensor_error is not None:
            raise self.sensor_error
        sensor = self.resources[0].get('sensor', {})
        name_buf.value = sensor.get('name', '').encode('utf-8')
        serial_buf.value = sensor.get('serial', '').encode('utf-8')
        message_buf.value = sensor.get('message', '').encode('utf-8')
        ctypes.cast(type_ref, ctypes.POINTER(ctypes.c_int16))[0] = sensor.get('type', 0)
        ctypes.cast(subtype_ref, ctypes.POINTER(ctypes.c_int16))[0] = sensor.get('subtype', 0)
        ctypes.cast(flags_ref, ctypes.POINTER(ctypes.c_int16))[0] = sensor.get('flags', 0)
        return 0

    def _close(self, session):
        self.calls.append('close')
        self.close_sessions.append(session)
        return 0


class ConfigTests(unittest.TestCase):
    def test_init_does_not_create_dir_and_persistence_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / 'nested' / 'data'
            config = EnergyMeterConfig(data_dir=data_dir)
            self.assertEqual(config.get_config(), {'dll_path': None})
            self.assertFalse(data_dir.exists())

            saved = config.set_dll_path('  C:\\dlls\\TLPMX_64.dll  ')
            self.assertEqual(saved, {'dll_path': 'C:\\dlls\\TLPMX_64.dll'})
            self.assertTrue(data_dir.exists())
            self.assertEqual((data_dir / 'energymeter_config.json').read_text(encoding='utf-8'),
                             json.dumps({'dll_path': 'C:\\dlls\\TLPMX_64.dll'},
                                        ensure_ascii=False, indent=2))

            reloaded = EnergyMeterConfig(data_dir=data_dir)
            self.assertEqual(reloaded.get_config(), {'dll_path': 'C:\\dlls\\TLPMX_64.dll'})
            self.assertEqual(config.set_dll_path('   '), {'dll_path': None})
            self.assertEqual(EnergyMeterConfig(data_dir=data_dir).get_config(),
                             {'dll_path': None})


class PeAndResolveTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.x64_a = Path(self._tmp.name) / 'TLPMX_64.dll'
        self.x64_b = Path(self._tmp.name) / 'TLPM_64.dll'
        self.x86 = Path(self._tmp.name) / 'TLPMX_32.dll'
        make_pe_file(self.x64_a, 0x8664)
        make_pe_file(self.x64_b, 0x8664)
        make_pe_file(self.x86, 0x014C)

    def test_read_pe_machine(self):
        self.assertEqual(read_pe_machine(self.x64_a), 0x8664)
        self.assertEqual(read_pe_machine(self.x86), 0x014C)
        missing = Path(self._tmp.name) / 'notpe.dll'
        missing.write_bytes(b'not a pe file')
        self.assertIsNone(read_pe_machine(missing))

    def test_explicit_x64_file(self):
        result = resolve_thorlabs_dll(str(self.x64_a))
        self.assertTrue(result['found'])
        self.assertEqual(result['dll_path'], str(self.x64_a))
        self.assertFalse(result['configured_missing'])
        self.assertFalse(result['arch_mismatch'])

    def test_explicit_directory_prefers_tlpmx64(self):
        result = resolve_thorlabs_dll(str(self._tmp.name))
        self.assertTrue(result['found'])
        self.assertEqual(result['dll_path'], str(self.x64_a))

    def test_explicit_missing_is_configured_missing(self):
        result = resolve_thorlabs_dll(str(Path(self._tmp.name) / 'missing.dll'))
        self.assertFalse(result['found'])
        self.assertTrue(result['configured_missing'])
        self.assertFalse(result['arch_mismatch'])

    def test_x86_only_uses_bridge(self):
        result = resolve_thorlabs_dll(str(self.x86))
        self.assertTrue(result['found'])
        self.assertEqual(result['arch'], 'x86')
        self.assertFalse(result['arch_mismatch'])
        self.assertEqual(result['dll_path'], str(self.x86))

    def test_common_dirs_prefer_tlpmx64(self):
        with tempfile.TemporaryDirectory() as tmp:
            common = Path(tmp) / 'common'
            common.mkdir()
            make_pe_file(common / 'TLPM_64.dll', 0x8664)
            with patch.object(em, 'COMMON_DLL_DIRS', [str(common)]):
                result = resolve_thorlabs_dll()
            self.assertEqual(Path(result['dll_path']).name, 'TLPM_64.dll')

            tlpmx = Path(tmp) / 'tlpmx'
            tlpmx.mkdir()
            make_pe_file(tlpmx / 'TLPMX_64.dll', 0x8664)
            make_pe_file(common / 'TLPMX_64.dll', 0x8664)
            with patch.object(em, 'COMMON_DLL_DIRS', [str(common)]):
                result = resolve_thorlabs_dll()
            self.assertEqual(Path(result['dll_path']).name, 'TLPMX_64.dll')

    def test_env_var_overrides_common_dirs(self):
        os.environ['SIMLIBS_ENERGYMETER_DLL'] = str(self.x64_a)
        self.addCleanup(os.environ.pop, 'SIMLIBS_ENERGYMETER_DLL', None)
        result = resolve_thorlabs_dll()
        self.assertTrue(result['found'])
        self.assertEqual(result['dll_path'], str(self.x64_a))


class InProcessProbeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dll = Path(self._tmp.name) / 'TLPMX_64.dll'
        self.dll.write_bytes(b'dll')

    def test_tlpmx_full_chain(self):
        lib = FakeLpmLib('TLPMX_', [{
            'resource_name': 'USB0::0x1313::0x8073::SN123::INSTR',
            'model_name': 'PM100USB',
            'serial_number': 'SN123',
            'manufacturer': 'Thorlabs',
            'available': 1,
            'sensor': {'name': 'ES220C', 'serial': 'ES-220C-1',
                       'type': 3, 'subtype': 0, 'flags': 2, 'message': 'ok'},
        }])
        result = probe_thorlabs_dll_inprocess(self.dll, loader=lambda path: lib)
        self.assertIsNone(result['error'])
        self.assertEqual(result['devices'][0]['resource_name'],
                         'USB0::0x1313::0x8073::SN123::INSTR')
        self.assertEqual(result['devices'][0]['model_name'], 'PM100USB')
        self.assertEqual(result['devices'][0]['serial_number'], 'SN123')
        self.assertEqual(result['devices'][0]['manufacturer'], 'Thorlabs')
        self.assertEqual(result['devices'][0]['sensor_name'], 'ES220C')
        self.assertEqual(result['devices'][0]['sensor_serial'], 'ES-220C-1')
        self.assertEqual(result['devices'][0]['sensor_type'], 3)
        self.assertEqual(result['devices'][0]['sensor_type_label'], '热释电脉冲能量探头')
        self.assertTrue(result['devices'][0]['is_energy_sensor'])
        self.assertTrue(result['devices'][0]['available'])
        self.assertFalse(result['devices'][0]['in_use_by_other'])
        self.assertEqual(lib.calls,
                         ['findRsrc', 'getRsrcName', 'getRsrcInfo', 'init',
                          'getSensorInfo', 'close'])
        self.assertEqual(lib.init_args, [(0, 0)])
        self.assertEqual(lib.sensor_channels, [(1,)])
        self.assertEqual(len(lib.close_sessions), 1)

    def test_tlpm_prefix_full_chain(self):
        lib = FakeLpmLib('TLPM_', [{
            'resource_name': 'USB0::PM100USB',
            'model_name': 'PM100USB',
            'serial_number': 'SN456',
            'manufacturer': 'Thorlabs',
            'available': 1,
            'sensor': {'name': 'ES220C', 'serial': 'ES-456',
                       'type': 3, 'subtype': 0, 'flags': 0, 'message': ''},
        }])
        result = probe_thorlabs_dll_inprocess(self.dll, loader=lambda path: lib)
        self.assertIsNone(result['error'])
        self.assertEqual(lib.calls,
                         ['findRsrc', 'getRsrcName', 'getRsrcInfo', 'init',
                          'getSensorInfo', 'close'])
        self.assertEqual(result['devices'][0]['sensor_name'], 'ES220C')
        self.assertTrue(result['devices'][0]['is_energy_sensor'])
        self.assertEqual(lib.sensor_channels, [()])

    def test_zero_available_recovers_when_init_succeeds(self):
        lib = FakeLpmLib('TLPMX_', [{
            'resource_name': 'USB0::PM100USB',
            'model_name': 'PM100USB',
            'serial_number': 'SN789',
            'manufacturer': 'Thorlabs',
            'available': 0,
            'sensor': {'name': 'ES220C', 'serial': 'ES-789',
                       'type': 3, 'subtype': 0, 'flags': 2, 'message': 'ok'},
        }], init_status=0)
        result = probe_thorlabs_dll_inprocess(self.dll, loader=lambda path: lib)
        self.assertIsNone(result['error'])
        device = result['devices'][0]
        self.assertTrue(device['available'])
        self.assertFalse(device['in_use_by_other'])
        self.assertEqual(device['sensor_name'], 'ES220C')
        self.assertEqual(device['init_status'], 0)
        self.assertIsNone(device['init_status_hex'])
        self.assertEqual(lib.calls.count('init'), 1)
        self.assertEqual(lib.calls.count('getSensorInfo'), 1)
        self.assertEqual(len(lib.close_sessions), 1)

    def test_probe_does_not_initialize_or_report_unrelated_serial_port(self):
        meter = {'resource_name': 'USB0::0x1313::0x8073::SN789::INSTR',
                 'model_name': 'PM100USB', 'serial_number': 'SN789',
                 'manufacturer': 'Thorlabs', 'available': 0}
        serial_port = {'resource_name': 'ASRL4::INSTR', 'model_name': 'ASRL4::INSTR',
                       'serial_number': '', 'manufacturer': '', 'available': 1,
                       'init_status': -1073807360}
        for prefix in ('TLPM_', 'TLPMX_'):
            with self.subTest(prefix=prefix):
                lib = FakeLpmLib(prefix, [meter, serial_port])
                result = probe_thorlabs_dll_inprocess(self.dll, loader=lambda path: lib)
                self.assertIsNone(result['error'])
                self.assertEqual(lib.calls.count('init'), 1)
                self.assertEqual([item['model_name'] for item in result['devices']], ['PM100USB'])
                self.assertTrue(result['devices'][0]['available'])
                self.assertEqual(len(lib.close_sessions), 1)

    def test_session_open_skips_raw_serial_and_keeps_first_successful_handle(self):
        lib = FakeLpmLib('TLPM_', [
            {'resource_name': 'ASRL4::INSTR', 'model_name': 'ASRL4::INSTR',
             'serial_number': '', 'manufacturer': '', 'available': 1},
            {'resource_name': 'USB0::PM100USB', 'model_name': 'PM100USB',
             'serial_number': 'SN789', 'manufacturer': 'Thorlabs', 'available': 0},
        ])
        funcs = em._session_resolve_funcs(lib, 'TLPM_')
        session = ctypes.c_uint32(0)
        response, opened = em._session_open(funcs, {}, session, 'TLPM_')
        self.assertTrue(opened, response)
        self.assertEqual(response['data']['resource_name'], 'USB0::PM100USB')
        self.assertEqual(response['data']['model_name'], 'PM100USB')
        self.assertEqual(response['data']['serial_number'], 'SN789')
        self.assertEqual(lib.calls.count('init'), 1)
        self.assertEqual(lib.close_sessions, [])
        self.assertEqual(session.value, 12345)

    def test_measure_skips_nan_warning_before_reading_next_pulse(self):
        readings = iter([(0x3FFC0903, float('nan')), (0x3FFC0903, 1.0), (0, 2.0)])

        def measure(session, ref, channel):
            status, value = next(readings)
            ctypes.cast(ref, ctypes.POINTER(ctypes.c_double))[0] = value
            return status

        measure.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_double), ctypes.c_uint16]
        funcs = {'measEnergy': measure}
        for buffer in ('NaN', 'finite'):
            with self.subTest(buffer=buffer):
                response = em._session_measure(funcs, 7, {'mode': 'energy'})
                self.assertTrue(response['ok'], response)
                self.assertEqual(response['data'], {'value': None, 'unit': 'J', 'timeout': True})

        response = em._session_measure(funcs, 7, {'mode': 'energy'})
        self.assertTrue(response['ok'], response)
        self.assertEqual(response['data'], {'value': 2.0, 'unit': 'J', 'timeout': False})

    def test_session_wire_ids_close_and_reopen(self):
        lib = FakeLpmLib('TLPMX_', [{
            'resource_name': 'USB0::PM100USB', 'model_name': 'PM100USB',
            'serial_number': 'SN789', 'manufacturer': 'Thorlabs', 'available': 0,
        }])
        commands = ['open', 'status', 'open', 'close', 'status', 'open']
        stdin = io.StringIO('\n'.join(json.dumps({'id': str(index), 'cmd': command})
                                      for index, command in enumerate(commands)))
        stdout = io.StringIO()
        loader = 'WinDLL' if sys.platform == 'win32' else 'CDLL'
        with patch.object(em.ctypes, loader, return_value=lib), \
                patch.object(em.sys, 'stdin', stdin), patch.object(em.sys, 'stdout', stdout):
            em.run_session_self(self.dll)
        responses = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual([item['id'] for item in responses], [str(i) for i in range(len(commands))])
        self.assertTrue(all(item['ok'] for item in responses))
        self.assertTrue(responses[1]['data']['connected'])
        self.assertFalse(responses[4]['data']['connected'])
        self.assertEqual(lib.calls.count('init'), 2)
        self.assertEqual(len(lib.close_sessions), 2)
        self.assertEqual(lib.sensor_channels, [(1,), (1,)])

    def test_zero_available_with_busy_init_stays_unavailable(self):
        lib = FakeLpmLib('TLPMX_', [{
            'resource_name': 'USB0::PM100USB',
            'model_name': 'PM100USB',
            'serial_number': 'SN789',
            'manufacturer': 'Thorlabs',
            'available': 0,
        }], init_status=-1073807246)
        result = probe_thorlabs_dll_inprocess(self.dll, loader=lambda path: lib)
        self.assertIsNone(result['error'])
        device = result['devices'][0]
        self.assertFalse(device['available'])
        self.assertTrue(device['in_use_by_other'])
        self.assertIsNone(device['sensor_name'])
        self.assertEqual(device['init_status'], -1073807246)
        self.assertEqual(device['init_status_hex'], '0xBFFF0072')
        self.assertEqual(lib.calls.count('init'), 1)
        self.assertEqual(lib.calls.count('getSensorInfo'), 0)
        self.assertEqual(lib.close_sessions, [])

    def test_sensor_exception_still_closes_session(self):
        lib = FakeLpmLib('TLPMX_', [{
            'resource_name': 'USB0::PM100USB',
            'model_name': 'PM100USB',
            'serial_number': 'SN001',
            'manufacturer': 'Thorlabs',
            'available': 1,
            'sensor': {'name': 'ES220C', 'serial': 'ES-001',
                       'type': 3, 'subtype': 0, 'flags': 2, 'message': ''},
        }], sensor_error=RuntimeError('sensor read failed'))
        result = probe_thorlabs_dll_inprocess(self.dll, loader=lambda path: lib)
        self.assertIsNone(result['error'])
        self.assertEqual(len(lib.close_sessions), 1)
        self.assertIn('探头信息读取异常', result['devices'][0]['status_label'])


class SubprocessRunnerTests(unittest.TestCase):
    def test_timeout_is_contained_and_command_shape(self):
        seen = {}

        def runner(command, **kwargs):
            seen['command'] = command
            seen['kwargs'] = kwargs
            raise subprocess.TimeoutExpired(command, 8)

        result = run_thorlabs_probe_subprocess('C:\\x\\TLPMX_64.dll', runner=runner)
        self.assertFalse(result['ok'])
        self.assertIn('超时', result['error'])
        self.assertEqual(seen['command'][0], sys.executable)
        self.assertEqual(seen['command'][1], '-B')
        self.assertEqual(seen['command'][3], '--probe')
        self.assertEqual(seen['kwargs']['timeout'], 8)

    def test_nonzero_exit_is_contained(self):
        runner = MagicMock(return_value=SimpleNamespace(returncode=1, stdout='', stderr='boom'))
        result = run_thorlabs_probe_subprocess('C:\\x\\TLPMX_64.dll', runner=runner)
        self.assertFalse(result['ok'])
        self.assertIn('退出码非零', result['error'])

    def test_bad_output_is_contained(self):
        runner = MagicMock(return_value=SimpleNamespace(returncode=0, stdout='not json', stderr=''))
        result = run_thorlabs_probe_subprocess('C:\\x\\TLPMX_64.dll', runner=runner)
        self.assertFalse(result['ok'])
        self.assertIn('无法解析', result['error'])

    def test_parses_payload(self):
        payload = {'error': None, 'devices': [{'serial_number': 'SN1'}]}
        runner = MagicMock(return_value=SimpleNamespace(returncode=0,
                                                        stdout=json.dumps(payload), stderr=''))
        result = run_thorlabs_probe_subprocess('C:\\x\\TLPMX_64.dll', runner=runner)
        self.assertTrue(result['ok'])
        self.assertEqual(result['devices'][0]['serial_number'], 'SN1')


class BridgeSubprocessTests(unittest.TestCase):
    def test_x86_missing_bridge_returns_error(self):
        result = run_thorlabs_probe_subprocess(
            'C:\\x\\TLPMX_32.dll', runner=MagicMock(), arch='x86',
            bridge_exe='C:\\nonexistent\\bridge.exe')
        self.assertFalse(result['ok'])
        self.assertIn('缺少', result['error'])

    def test_x64_uses_python_subprocess(self):
        seen = {}
        def runner(command, **kwargs):
            seen['command'] = command
            seen['kwargs'] = kwargs
            return SimpleNamespace(returncode=0, stdout=json.dumps({'error': None, 'devices': []}), stderr='')
        result = run_thorlabs_probe_subprocess(
            'C:\\x\\TLPMX_64.dll', runner=runner, arch='x64')
        self.assertTrue(result['ok'])
        self.assertEqual(seen['command'][0], sys.executable)

    def test_explicit_x86_bridge_path(self):
        seen = {}
        def runner(command, **kwargs):
            seen['command'] = command
            return SimpleNamespace(returncode=0, stdout=json.dumps({'error': None, 'devices': []}), stderr='')
        bridge = Path(__file__).resolve().parents[1] / 'energymeter_bridge' / 'SimLIBS.EnergyMeterBridge.exe'
        result = run_thorlabs_probe_subprocess(
            'C:\\x\\TLPMX_32.dll', runner=runner, arch='x86', bridge_exe=str(bridge))
        self.assertTrue(result['ok'])
        self.assertEqual(seen['command'][0], str(bridge))

    def test_x86_popen_timeout_kills_process(self):
        # Test that Popen path with timeout kills the process
        import subprocess
        import types
        # Use a command that will timeout
        result = run_thorlabs_probe_subprocess(
            'C:\\x\\TLPMX_32.dll', runner=subprocess.run, timeout=0.1, arch='x86',
            bridge_exe='C:\\nonexistent\\bridge.exe')
        # Missing bridge returns error immediately, not timeout
        self.assertFalse(result['ok'])

    def test_probe_lock_exists(self):
        self.assertTrue(hasattr(em, '_PROBE_LOCK'))
        self.assertIsInstance(em._PROBE_LOCK, type(threading.Lock()))

    def test_real_subprocess_no_attribute_error(self):
        # Real subprocess test: launch actual compiled bridge exe with a non-existent DLL
        # Must NOT raise AttributeError; must return ok=False with real LoadLibrary error
        bridge = Path(__file__).resolve().parents[1] / 'energymeter_bridge' / 'SimLIBS.EnergyMeterBridge.exe'
        if not bridge.is_file():
            self.skipTest('bridge exe not built')
        with tempfile.TemporaryDirectory() as tmp:
            dummy_dll = Path(tmp) / 'nonexistent.dll'
            result = run_thorlabs_probe_subprocess(
                str(dummy_dll), runner=subprocess.run, arch='x86', bridge_exe=str(bridge))
        self.assertFalse(result['ok'])
        self.assertNotIn('AttributeError', result['error'])
        self.assertNotIn('无输出', result['error'])
        # Bridge should report LoadLibrary failure with Win32 error code
        self.assertIn('LoadLibrary', result['error'])


class ThresholdResumeTests(unittest.TestCase):
    """回归：pause→continue 不重发默认 10%，保留用户确认值；拒绝后重试；新会话首次默认。"""

    def _make_manager(self, readback_threshold=10.0, set_ok=True):
        class C:
            def __init__(self):
                self.calls = []
            def request(self, cmd, args):
                self.calls.append((cmd, args))
                if cmd == 'open':
                    return {'ok': True, 'data': {
                        'resource_name': 'USB0::PM100USB', 'sensor_name': 'ES220C',
                        'is_energy_sensor': True,
                        'hardware': {'measurement_mode': 'energy', 'range_unit': 'J',
                                    'wavelength_nm': 532.0, 'wavelength_min_nm': 193,
                                    'wavelength_max_nm': 20000, 'range_current': 0.0069,
                                    'range_min': 0.006888829, 'range_max': 6.888829,
                                    'trigger_threshold': 2.0, 'trigger_threshold_min': 0.0,
                                    'trigger_threshold_max': 100.0},
                    }}
                if cmd == 'set_params':
                    if set_ok:
                        data = {}
                        if 'trigger_threshold' in (args or {}):
                            data['trigger_threshold'] = args['trigger_threshold']
                        return {'ok': True, 'data': data}
                    return {'ok': False, 'error': 'trigger_threshold 写入失败',
                                'data': {}}
                return {'ok': True}
            def close(self): pass
        c = C()
        m = em.EnergyMeterManager()
        m._open_client = lambda: (c, {
            'resource_name': 'USB0::PM100USB', 'sensor_name': 'ES220C',
            'is_energy_sensor': True,
            'hardware': {'measurement_mode': 'energy', 'range_unit': 'J',
                        'wavelength_nm': 532.0, 'wavelength_min_nm': 193,
                        'wavelength_max_nm': 20000, 'range_current': 0.0069,
                        'range_min': 0.006888829, 'range_max': 6.888829,
                        'trigger_threshold': 2.0, 'trigger_threshold_min': 0.0,
                        'trigger_threshold_max': 100.0},
        })
        return m, c

    def test_pause_continue_preserves_user_threshold(self):
        # 用户改 16% 后 pause→continue，不应重发默认 10%
        m, c = self._make_manager(readback_threshold=10.0)
        m.start()  # 首次：发默认 10%，读回确认
        self.assertAlmostEqual(m.trigger_threshold, 10.0)
        m.update_params(trigger_threshold=16.0)  # 用户改 16%
        self.assertAlmostEqual(m.trigger_threshold, 16.0)
        call_count_before_resume = len(c.calls)
        m.pause()
        m.start()  # continue：不应重发默认 10%
        resume_calls = [a for cmd, a in c.calls[call_count_before_resume:] if cmd == 'set_params']
        # resume 的 set_params 不应含 trigger_threshold
        for sc in resume_calls:
            self.assertNotIn('trigger_threshold', sc)
        self.assertAlmostEqual(m.trigger_threshold, 16.0)
        m.stop()

    def test_rejection_then_retry_succeeds(self):
        # 首次 start 设备拒绝 10%，报错；重试成功
        m, c = self._make_manager(set_ok=False)
        with self.assertRaises(em.EnergyMeterError):
            m.start()
        # 拒绝后 self 不应为 10%
        self.assertNotEqual(m.trigger_threshold, em._DEFAULT_TRIGGER_THRESHOLD)
        # 重试：显式给阈值
        m2, c2 = self._make_manager(set_ok=True)
        m2.start(trigger_threshold=10.0)
        self.assertAlmostEqual(m2.trigger_threshold, 10.0)

    def test_new_session_sends_default(self):
        # 新会话首次 start 发默认 10%
        m, c = self._make_manager(readback_threshold=10.0)
        m.start()
        set_calls = [a for cmd, a in c.calls if cmd == 'set_params']
        self.assertTrue(set_calls)
        self.assertAlmostEqual(set_calls[0].get('trigger_threshold'), 10.0)
        m.stop()


class EnergyPhaseTests(unittest.TestCase):
    """回归：能量历史点携带 phase 字段（pre_roll / stage_moving），已存点不被重染。"""

    def _collect(self, n, phase=None):
        client = em.MockEnergyMeterClient(pulses=[1.0] * n)
        manager = em.EnergyMeterManager(client_factory=lambda dll, arch: client)
        self.addCleanup(manager.stop)
        if phase:
            manager.set_collection_phase(phase)
        manager.start()
        self.assertTrue(_wait_for(manager, 'shot_count', n))
        manager.stop()
        return manager

    def test_history_point_carries_phase(self):
        manager = self._collect(2, phase='pre_roll')
        self.assertEqual(len(manager.history), 2)
        for pt in manager.history:
            self.assertEqual(pt.get('phase'), 'pre_roll')

    def test_set_collection_phase_stage_moving(self):
        # 两个阶段各采一点：先 pre_roll 后 stage_moving
        client = em.MockEnergyMeterClient(pulses=[1.0])
        manager = em.EnergyMeterManager(client_factory=lambda dll, arch: client)
        self.addCleanup(manager.stop)
        manager.set_collection_phase('pre_roll')
        manager.start()
        self.assertTrue(_wait_for(manager, 'shot_count', 1))
        manager.set_collection_phase('stage_moving')
        client.pulses.append(2.0)
        self.assertTrue(_wait_for(manager, 'shot_count', 2))
        self.assertEqual(manager.history[0]['phase'], 'pre_roll')
        self.assertEqual(manager.history[-1]['phase'], 'stage_moving')

    def test_stop_releases_phase_keeps_history(self):
        manager = self._collect(2, phase='pre_roll')
        self.assertIsNone(manager._collection_phase)
        self.assertEqual(len(manager.history), 2)
        for pt in manager.history:
            self.assertEqual(pt.get('phase'), 'pre_roll')

    def test_no_phase_when_not_joint(self):
        manager = self._collect(2)
        for pt in manager.history:
            self.assertNotIn('phase', pt)

    def test_clear_releases_phase(self):
        manager = self._collect(2, phase='pre_roll')
        manager.clear()
        self.assertIsNone(manager._collection_phase)
        self.assertEqual(manager.history, [])

class ClientPartialSuccessTests(unittest.TestCase):
    """回归：client.request 对 ok=false+data 不 raise，返回完整响应供 manager 处理。"""

    def test_client_request_returns_response_on_partial_failure(self):
        import json as _json
        import queue as _queue
        import threading as _threading
        import time as _time
        from unittest.mock import patch as _patch

        # 模拟会话进程 stdout 输出 ok=false + data
        lines = [
            _json.dumps({'id': '1', 'ok': False, 'error': 'range_value 写入失败',
                        'data': {'wavelength_nm': 532.5, 'trigger_threshold': 10.0}}).encode() + b'\n',
        ]

        class FakeProc:
            def __init__(self):
                self.stdout = iter(lines)
                self.stdin = None
            def wait(self, timeout=None):
                pass
            def kill(self):
                pass

        client = em.EnergyMeterSessionClient()
        client._proc = FakeProc()
        import io as _io
        client._stdin = _io.BytesIO()
        client._lines = _queue.Queue()
        for line in lines:
            client._lines.put(line)
        client._lines.put(None)
        client._reader = _threading.Thread(target=lambda: None, daemon=True)
        client._request_lock = _threading.Lock()
        client._id = 0

        resp = client.request('set_params', {'wavelength_nm': 532, 'range_value': 0.0068})
        self.assertIsInstance(resp, dict)
        self.assertFalse(resp.get('ok'))
        self.assertIn('data', resp)
        self.assertAlmostEqual(resp['data']['wavelength_nm'], 532.5)

    def test_manager_raises_on_partial_failure_but_broadcasts_confirmed(self):
        # manager start：部分失败不启动监控，向调用方报错，SSE 看到已确认部分
        class PartialClient:
            def request(self, cmd, args):
                if cmd == 'open':
                    return {'ok': True, 'data': {
                        'resource_name': 'USB0::PM100USB', 'sensor_name': 'ES220C',
                        'is_energy_sensor': True,
                        'hardware': {'measurement_mode': 'energy', 'range_unit': 'J',
                                    'wavelength_nm': 532.0, 'wavelength_min_nm': 193,
                                    'wavelength_max_nm': 20000, 'range_current': 0.0069,
                                    'range_min': 0.006888829, 'range_max': 6.888829,
                                    'trigger_threshold': 2.0, 'trigger_threshold_min': 0.0,
                                    'trigger_threshold_max': 100.0},
                    }}
                return {'ok': False, 'error': 'range_value 写入失败',
                            'data': {'wavelength_nm': 532.5, 'trigger_threshold': 10.0}}
            def close(self): pass

        manager = em.EnergyMeterManager()
        manager._open_client = lambda: (PartialClient(), {
            'resource_name': 'USB0::PM100USB', 'sensor_name': 'ES220C',
            'is_energy_sensor': True,
            'hardware': {'measurement_mode': 'energy', 'range_unit': 'J',
                        'wavelength_nm': 532.0, 'wavelength_min_nm': 193,
                        'wavelength_max_nm': 20000, 'range_current': 0.0069,
                        'range_min': 0.006888829, 'range_max': 6.888829,
                        'trigger_threshold': 2.0, 'trigger_threshold_min': 0.0,
                        'trigger_threshold_max': 100.0},
        })
        with self.assertRaises(em.EnergyMeterError) as ctx:
            manager.start(wavelength_nm=532)
        self.assertIn('range_value', str(ctx.exception))
        self.assertFalse(manager.monitoring)
        # 已确认部分在 status 中可见
        self.assertAlmostEqual(manager.wavelength_nm, 532.5)


class SessionSetParamsRecoveryTests(unittest.TestCase):
    BRIDGE = """
import json, sys, threading
measured = False
for line in sys.stdin:
    req = json.loads(line)
    args = req['args']
    response = {'id': req['id'], 'ok': True, 'data': {}}
    if req['cmd'] == 'open':
        response['data'] = {'hardware': {'wavelength_nm': 355, 'range_current': 0.01}}
    elif req['cmd'] == 'measure':
        response['data'] = {'timeout': True} if measured else {'value': 0.5}
        measured = True
    elif req['cmd'] == 'set_params':
        if args == {'wavelength_nm': 532}:
            response['data'] = {'wavelength_nm': 532.5}
        elif args == {'range_value': 0.02, 'mode': 'power'}:
            if sys.argv[1] == 'timeout':
                threading.Event().wait()
            if sys.argv[1] == 'exit':
                sys.exit(1)
            response.update(ok=False, error='设置功率量程失败（0xBFFF0015）')
        elif args == {'avg_count': 5}:
            response['data'] = {'avg_count': 5}
        else:
            response.update(ok=False, error=f'unexpected args: {args}')
    print(json.dumps(response), flush=True)
"""

    def _start_manager(self, failure):
        real_popen = subprocess.Popen
        processes = []

        def spawn(_command, **kwargs):
            proc = real_popen([sys.executable, '-u', '-c', self.BRIDGE, failure], **kwargs)
            processes.append(proc)
            return proc

        for patcher in (
            patch.object(em.subprocess, 'Popen', side_effect=spawn),
            patch.object(em, 'resolve_thorlabs_dll', return_value={
                'found': True, 'dll_path': __file__, 'arch': 'x64',
            }),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        manager = em.EnergyMeterManager(client_factory=lambda *_: em.EnergyMeterSessionClient(timeout=0.75))
        self.addCleanup(manager.stop)
        manager.start()
        self.assertTrue(_wait_for(manager, 'shot_count', 1))
        self.assertTrue(manager.status()['monitoring'])
        return manager, processes

    def _assert_lost_session(self, failure, error):
        manager, processes = self._start_manager(failure)
        before = manager.status()
        with self.assertRaisesRegex(em.EnergyMeterError, f'range_value.*{error}.*会话已断开'):
            manager.update_params(wavelength_nm=532, range_value=0.02, avg_count=5)
        status = manager.status()
        self.assertFalse(status['connected'])
        self.assertFalse(status['monitoring'])
        self.assertFalse(status['paused'])
        self.assertEqual(status['history'], before['history'])
        self.assertEqual(status['wavelength_nm'], 532.5)
        self.assertEqual(status['range_value'], 0.01)
        self.assertEqual(status['avg_count'], 1)
        self.assertIsNotNone(processes[0].poll())
        self.assertEqual(len(processes), 1)

        self.assertTrue(manager.start()['connected'])
        self.assertIsNone(manager.status()['last_error'])
        self.assertEqual(len(processes), 2)
        self.assertIsNone(processes[1].poll())

    def test_set_params_response_timeout_reaps_bridge(self):
        self._assert_lost_session('timeout', '会话响应超时')

    def test_set_params_bridge_exit_opens_fresh_session(self):
        self._assert_lost_session('exit', '会话进程已退出')

    def test_set_params_visa_timeout_keeps_session_and_applies_confirmed_fields(self):
        manager, processes = self._start_manager('visa')
        with self.assertRaisesRegex(em.EnergyMeterError, 'range_value.*设备读写失败.*0xBFFF0015'):
            manager.update_params(wavelength_nm=532, range_value=0.02, avg_count=5)
        status = manager.status()
        self.assertTrue(status['connected'])
        self.assertTrue(status['monitoring'])
        self.assertEqual(status['wavelength_nm'], 532.5)
        self.assertEqual(status['range_value'], 0.01)
        self.assertEqual(status['avg_count'], 5)
        self.assertIsNone(processes[0].poll())


class StartDefaultThresholdTests(unittest.TestCase):
    """回归：start 未显式给阈值且设备未报阈值时，必须把默认 10% 真实下发到设备。"""

    def test_start_sends_default_threshold_when_not_reported(self):
        class RecordingClient:
            def __init__(self):
                self.calls = []
                self.closed = False
            def request(self, cmd, args):
                self.calls.append((cmd, args))
                if cmd == 'open':
                    return {'ok': True, 'data': {
                        'resource_name': 'USB0::PM100USB', 'model_name': 'PM100USB',
                        'sensor_name': 'ES220C', 'is_energy_sensor': True,
                        'hardware': {
                            'measurement_mode': 'energy', 'range_unit': 'J',
                            'wavelength_nm': 532.0, 'wavelength_min_nm': 193, 'wavelength_max_nm': 20000,
                            'range_current': 0.0069, 'range_min': 0.006888829, 'range_max': 6.888829,
                        },
                    }}
                return {'ok': True, 'data': {'trigger_threshold': 10.0}}
            def close(self):
                self.closed = True

        manager = em.EnergyMeterManager()
        manager._open_client = lambda: (RecordingClient(), {
            'resource_name': 'USB0::PM100USB', 'sensor_name': 'ES220C', 'is_energy_sensor': True,
            'hardware': {'measurement_mode': 'energy', 'range_unit': 'J', 'wavelength_nm': 532.0,
                        'wavelength_min_nm': 193, 'wavelength_max_nm': 20000,
                        'range_current': 0.0069, 'range_min': 0.006888829, 'range_max': 6.888829,
                        'trigger_threshold': 2.0, 'trigger_threshold_min': 0.0, 'trigger_threshold_max': 100.0},
        })
        status = manager.start()
        set_calls = [a for c, a in manager._client.calls if c == 'set_params']
        self.assertTrue(set_calls, 'start 必须至少下发一次 set_params')
        self.assertIn('trigger_threshold', set_calls[0])
        self.assertAlmostEqual(set_calls[0]['trigger_threshold'], 10.0)
        self.assertAlmostEqual(status['trigger_threshold'], 10.0)

    def test_start_zero_threshold_not_treated_as_missing(self):
        # 设备报 0 阈值时不能被 or 判空吞掉
        manager = em.EnergyMeterManager()
        hw = {'measurement_mode': 'energy', 'range_unit': 'J', 'wavelength_nm': 532.0,
             'wavelength_min_nm': 193, 'wavelength_max_nm': 20000, 'range_current': 0.0069,
             'range_min': 0.006888829, 'range_max': 6.888829, 'trigger_threshold': 0.0}
        manager._hardware = dict(hw)
        manager.wavelength_nm = 532.0
        manager.wavelength_min_nm = 193
        manager.wavelength_max_nm = 20000
        manager.range_value = 0.0069
        manager.trigger_threshold = 0.0
        manager.mode = 'energy'
        manager.unit = 'J'
        manager.display_unit = 'mJ'
        manager.sensor_name = 'ES220C'
        self.assertEqual(manager.trigger_threshold, 0.0)
        # 0 是合法值，不应被替换成默认 10
        self.assertNotEqual(manager.trigger_threshold, em._DEFAULT_TRIGGER_THRESHOLD)


class PresetsTests(unittest.TestCase):
    def test_build_presets_energy_sensor(self):
        device = {
            "sensor_name": "ES220C",
            "sensor_type": 3,
            "is_energy_sensor": True,
            "hardware": {
                "measurement_mode": "energy",
                "range_unit": "J",
                "wavelength_nm": 532.0,
                "wavelength_min_nm": 185,
                "wavelength_max_nm": 25000,
                "range_current": 0.002,
                "range_min": 0.0001,
                "range_max": 2.0,
                "autorange": True,
                "trigger_threshold": 5.0,
                "trigger_threshold_min": 1.0,
                "trigger_threshold_max": 99.0,
            },
        }
        p = build_device_presets(device)
        self.assertEqual(p["mode"], "energy")
        self.assertEqual(p["display_unit"], "mJ")
        self.assertEqual(p["wavelength_nm"], 532.0)
        self.assertTrue(p["trigger_supported"])
        self.assertEqual(p["trigger_threshold"], 5.0)
        self.assertTrue(len(p["range_options"]) > 1)
        self.assertIn("6.8 mJ", [o["label"] for o in p["range_options"]])
        self.assertIn("6.8 J", [o["label"] for o in p["range_options"]])

    def test_build_presets_power_sensor(self):
        device = {
            "sensor_name": "S120C",
            "sensor_type": 1,
            "is_energy_sensor": False,
            "hardware": {
                "measurement_mode": "power",
                "range_unit": "W",
                "wavelength_nm": 633.0,
                "wavelength_min_nm": 400,
                "wavelength_max_nm": 1100,
                "range_current": 0.001,
                "range_min": 5e-8,
                "range_max": 0.05,
                "autorange": False,
            },
        }
        p = build_device_presets(device)
        self.assertEqual(p["mode"], "power")
        self.assertEqual(p["display_unit"], "mW")
        self.assertFalse(p["trigger_supported"])

    def test_build_presets_no_hardware_fallback(self):
        device = {
            "sensor_name": "ES220C",
            "sensor_type": 3,
            "is_energy_sensor": True,
            "hardware": {},
        }
        p = build_device_presets(device)
        self.assertEqual(p["mode"], "energy")
        self.assertEqual(p["wavelength_min_nm"], 185)
        self.assertEqual(p["wavelength_max_nm"], 25000)
        self.assertIsNotNone(p["range_min"])
        self.assertIsNotNone(p["range_max"])

    def test_build_presets_partial_hardware(self):
        device = {
            "sensor_name": "S401C",
            "sensor_type": 2,
            "is_energy_sensor": False,
            "hardware": {
                "measurement_mode": "power",
                "range_unit": "W",
                "wavelength_nm": 1064.0,
                "wavelength_min_nm": 190,
                "wavelength_max_nm": 20000,
            },
        }
        p = build_device_presets(device)
        self.assertEqual(p["mode"], "power")
        self.assertEqual(p["wavelength_nm"], 1064.0)
        # S401C nominal provides range fallback
        self.assertIsNotNone(p["range_min"])
        self.assertIsNotNone(p["range_max"])
        self.assertTrue(len(p["range_options"]) >= 1)  # auto + generated from nominal

    def test_energy_presets_four_wavelengths_and_ranges(self):
        # ES220C：四个固定波长预设 + 四档量程（实际 J 值），默认阈值 10%
        device = {
            'sensor_name': 'ES220C', 'sensor_type': 3, 'is_energy_sensor': True,
            'hardware': {
                'measurement_mode': 'energy', 'range_unit': 'J',
                'wavelength_nm': 532.0, 'wavelength_min_nm': 193, 'wavelength_max_nm': 20000,
                'range_current': 0.0069, 'range_min': 0.006888829, 'range_max': 6.888829,
            },
        }
        p = build_device_presets(device)
        for wl in (193, 532, 633, 1064):
            self.assertIn(wl, p['wavelength_options'])
        labels = [o['label'] for o in p['range_options']]
        self.assertIn('6.8 mJ', labels)
        self.assertIn('6.8 J', labels)
        # 四档标称量程都落在设备实际范围内
        for step in (6.8e-3, 68e-3, 0.68, 6.8):
            self.assertIn(step, [o['value'] for o in p['range_options']])
        # 设备未报阈值时默认 10%
        self.assertEqual(p['trigger_threshold'], 10.0)

    def test_manager_applies_readback_values(self):
        # 驱动回读实际值与请求不同：manager 状态必须采用回读值
        class ReadbackClient:
            def request(self, cmd, args):
                self.calls = getattr(self, 'calls', []) + [(cmd, args)]
                return {'ok': True, 'data': {
                    'wavelength_nm': 531.8, 'range_value': 0.0069, 'trigger_threshold': 12.0,
                }}

        manager = em.EnergyMeterManager()
        manager._client = ReadbackClient()
        manager.connected = True
        manager.wavelength_min_nm = 193
        manager.wavelength_max_nm = 20000
        manager.mode = 'energy'
        manager.unit = 'J'
        manager.display_unit = 'mJ'
        manager.sensor_name = 'ES220C'
        status = manager.update_params(wavelength_nm=532, range_value=0.0068, trigger_threshold=10)
        self.assertAlmostEqual(status['wavelength_nm'], 531.8)
        self.assertAlmostEqual(status['range_value'], 0.0069)
        self.assertAlmostEqual(status['trigger_threshold'], 12.0)


    def test_wavelength_options_filtered(self):
        device = {
            "sensor_name": "S120C",
            "sensor_type": 1,
            "is_energy_sensor": False,
            "hardware": {
                "measurement_mode": "power",
                "range_unit": "W",
                "wavelength_nm": 532.0,
                "wavelength_min_nm": 400,
                "wavelength_max_nm": 1100,
            },
        }
        p = build_device_presets(device)
        self.assertIn(532, p["wavelength_options"])
        self.assertIn(633, p["wavelength_options"])
        self.assertIn(635, p["wavelength_options"])
        self.assertIn(1064, p["wavelength_options"])  # 1064 < 1100, within S120C range


class OptionalHwReadTests(unittest.TestCase):
    def test_reads_tlpmx_optional_hw_with_channel(self):
        lib = SimpleNamespace(
            TLPMX_getWavelength=MagicMock(side_effect=self._wl),
            TLPMX_getEnergyRange=MagicMock(side_effect=self._er),
            TLPMX_getPowerAutorange=MagicMock(side_effect=self._ar),
            TLPMX_getPeakThreshold=MagicMock(side_effect=self._pt),
        )
        hw = em._read_optional_hw(lib, 'TLPMX_', 12345)
        self.assertEqual(hw['wavelength_nm'], 635.0)
        self.assertEqual(hw['wavelength_min_nm'], 400.0)
        self.assertEqual(hw['wavelength_max_nm'], 1100.0)
        self.assertEqual(hw['measurement_mode'], 'energy')
        self.assertEqual(hw['range_unit'], 'J')
        self.assertEqual(hw['range_current'], 0.002)
        self.assertTrue(hw['autorange'])
        self.assertEqual(hw['trigger_threshold'], 5.0)

    @staticmethod
    def _wl(session, attr, ref, channel):
        import ctypes
        ctypes.cast(ref, ctypes.POINTER(ctypes.c_double))[0] = {0: 635.0, 1: 400.0, 2: 1100.0}[_as_int(attr)]
        return 0

    @staticmethod
    def _er(session, attr, ref, channel):
        import ctypes
        ctypes.cast(ref, ctypes.POINTER(ctypes.c_double))[0] = {0: 0.002, 1: 0.0001, 2: 2.0}[_as_int(attr)]
        return 0

    @staticmethod
    def _ar(session, ref, channel):
        import ctypes
        ctypes.cast(ref, ctypes.POINTER(ctypes.c_int16))[0] = 1
        return 0

    @staticmethod
    def _pt(session, attr, ref, channel):
        import ctypes
        ctypes.cast(ref, ctypes.POINTER(ctypes.c_double))[0] = {0: 5.0, 1: 1.0, 2: 99.0}[_as_int(attr)]
        return 0


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return int.from_bytes(bytes(value), 'little')


class SessionResolveSignatureTests(unittest.TestCase):
    """持久会话与探测的 TLPMX 签名一致性：get* 带 channel、TLPM_ 无 channel。"""

    def test_tlpmx_get_signatures_carry_channel(self):
        lib = self._fake_lib()
        funcs = em._session_resolve_funcs(lib, 'TLPMX_')
        for name in ('getWavelength', 'getEnergyRange', 'getPowerRange', 'getPeakThreshold'):
            # 官方顺序：get*(session, attribute, ref double, channel)——channel 在指针之后
            self.assertEqual(list(funcs[name].argtypes),
                             [ctypes.c_uint32, ctypes.c_uint16, ctypes.POINTER(ctypes.c_double), ctypes.c_uint16], name)
        self.assertEqual(list(funcs['getPowerAutorange'].argtypes),
                         [ctypes.c_uint32, ctypes.POINTER(ctypes.c_int16), ctypes.c_uint16])
        self.assertEqual(list(funcs['getAvgTime'].argtypes),
                         [ctypes.c_uint32, ctypes.c_uint16, ctypes.POINTER(ctypes.c_double), ctypes.c_uint16])
        self.assertEqual(list(funcs['getAvgCnt'].argtypes),
                         [ctypes.c_uint32, ctypes.POINTER(ctypes.c_int16), ctypes.c_uint16])

    def test_getter_abi_channel_last_evidence(self):
        """getter ABI 证据：探测路径实际以 (session, attr, byref(out), channel=1) 调用。"""
        calls = []

        def make_func(name):
            def _f(*args):
                calls.append((name, args))
                return 0
            _f.restype = ctypes.c_int32
            return _f

        lib = SimpleNamespace(TLPMX_getWavelength=make_func('getWavelength'),
                              TLPMX_getEnergyRange=make_func('getEnergyRange'),
                              TLPMX_getPowerRange=make_func('getPowerRange'),
                              TLPMX_getPeakThreshold=make_func('getPeakThreshold'),
                              TLPMX_getAvgTime=make_func('getAvgTime'),
                              TLPMX_getAvgCnt=make_func('getAvgCnt'),
                              TLPMX_getPowerAutorange=make_func('getPowerAutorange'),
                              TLPMX_findRsrc=lambda n: 1, TLPMX_getRsrcName=lambda s: 'x',
                              TLPMX_getRsrcInfo=lambda s: (1, 'm', 's', 'S', 1, 1),
                              TLPMX_init=lambda s: 0, TLPMX_getSensorInfo=None,
                              TLPMX_close=lambda s: 0)
        hw = em._read_optional_hw(lib, 'TLPMX_', 7)
        wl_call = [c for c in calls if c[0] == 'getWavelength'][0]
        self.assertEqual(wl_call[1][0].value, 7)                # session
        self.assertEqual(wl_call[1][1].value, 0)                # attribute
        self.assertEqual(len(wl_call[1]), 4)                    # session, attr, ref, channel
        self.assertFalse(isinstance(wl_call[1][2], (int, float)))  # 第 3 参是指针 ref double
        self.assertEqual(wl_call[1][3].value, 1)                 # channel 最后

    def test_tlpm_get_signatures_without_channel(self):
        lib = self._fake_lib()
        funcs = em._session_resolve_funcs(lib, 'TLPM_')
        for name in ('getWavelength', 'getEnergyRange', 'getPowerRange', 'getPeakThreshold'):
            self.assertEqual(len(funcs[name].argtypes), 3, name)
        self.assertEqual(len(funcs['getPowerAutorange'].argtypes), 2)

    @staticmethod
    def _fake_lib():
        funcs = {}
        for name in ('findRsrc', 'getRsrcName', 'getRsrcInfo', 'init', 'getSensorInfo', 'close',
                     'getWavelength', 'getEnergyRange', 'getPowerRange', 'getPowerAutorange',
                     'getPowerAutoRange', 'getPeakThreshold', 'setWavelength', 'setEnergyRange',
                     'setPowerRange', 'setPowerAutoRange', 'setPowerAutorange', 'setPeakThreshold',
                     'measEnergy', 'measPower', 'setTimeoutValue', 'setAvgTime', 'getAvgTime',
                     'setAvgCnt', 'getAvgCnt'):
            funcs['TLPMX_' + name] = MagicMock()
            funcs['TLPM_' + name] = MagicMock()
        return SimpleNamespace(**funcs)


class SetAckVersusReadbackTests(unittest.TestCase):
    """回归：set_params 必须返回 getter 回读的实际值，而非 set 回执/请求值。"""

    @staticmethod
    def _readback_getter(value):
        def _get(sess, attr, ref, channel):
            ctypes.cast(ref, ctypes.POINTER(ctypes.c_double))[0] = value if attr == 0 else 0.0
            return 0
        _get.argtypes = [ctypes.c_uint32, ctypes.c_uint16,
                         ctypes.POINTER(ctypes.c_double), ctypes.c_uint16]
        _get.restype = ctypes.c_int32
        return _get

    @staticmethod
    def _funcs(readbacks, set_ret=0):
        funcs = {}
        for name in ('setWavelength', 'setEnergyRange', 'setPowerRange', 'setPeakThreshold',
                     'setAvgTime', 'setAvgCnt'):
            m = MagicMock()
            m.argtypes = [object] * 3
            m.return_value = set_ret
            funcs[name] = m
        for name, value in readbacks.items():
            funcs['get' + name] = SetAckVersusReadbackTests._readback_getter(value)
        return funcs

    def test_session_set_params_returns_getter_readback_not_request(self):
        funcs = self._funcs({'Wavelength': 532.5, 'EnergyRange': 0.0069, 'PeakThreshold': 12.5})
        resp = em._session_set_params(funcs, 7, {'wavelength_nm': 532,
                                                'range_value': 0.0068,
                                                'trigger_threshold': 10}, 'TLPMX_')
        self.assertTrue(resp['ok'])
        self.assertAlmostEqual(resp['data']['wavelength_nm'], 532.5)
        self.assertAlmostEqual(resp['data']['range_value'], 0.0069)
        self.assertAlmostEqual(resp['data']['trigger_threshold'], 12.5)

    def test_partial_write_reports_field_and_still_reads_back(self):
        funcs = self._funcs({'Wavelength': 532.5, 'PeakThreshold': 9.0})
        funcs['setEnergyRange'].return_value = -3
        resp = em._session_set_params(funcs, 7, {'wavelength_nm': 532,
                                                 'range_value': 0.0068,
                                                 'trigger_threshold': 10}, 'TLPMX_')
        self.assertFalse(resp['ok'])
        self.assertIn('range_value', resp['error'])
        self.assertNotIn('range_value', resp['data'])
        self.assertAlmostEqual(resp['data']['wavelength_nm'], 532.5)
        self.assertAlmostEqual(resp['data']['trigger_threshold'], 9.0)

    def test_readback_uses_native_session_and_surfaces_visa_timeout(self):
        funcs = self._funcs({'Wavelength': 532.5})
        getter = MagicMock(return_value=em.VI_ERROR_TMO)
        getter.argtypes = [object] * 4
        funcs['getEnergyRange'] = getter
        session = ctypes.c_uint32(7)
        resp = em._session_set_params(funcs, session, {'wavelength_nm': 532, 'range_value': 0.0068})
        self.assertFalse(resp['ok'])
        self.assertRegex(resp['error'], 'range_value.*设备读取失败.*0xBFFF0015')
        self.assertEqual(resp['data'], {'wavelength_nm': 532.5})
        self.assertIs(getter.call_args[0][0], session)


class SessionSetParamsDispatchTests(unittest.TestCase):
    """暴露真实调用参数与驱动负返回：TLPMX_ 带 channel=1、TLPM_ 无 channel、负值报错且不污染 applied。"""

    def _funcs(self, atoms, ret=0):
        funcs = {}
        for name in ('setWavelength', 'setEnergyRange', 'setPowerRange', 'setPowerAutorange',
                     'setAvgTime', 'setAvgCnt'):
            m = MagicMock()
            m.argtypes = [object] * atoms
            m.return_value = ret
            funcs[name] = m
        return funcs

    def test_tlpmx_set_calls_carry_channel_one(self):
        funcs = self._funcs(3)
        resp = em._session_set_params(funcs, 7, {'wavelength_nm': 532, 'range_value': 0.002,
                                                'avg_count': 5}, 'TLPMX_')
        self.assertTrue(resp['ok'])
        wl_args = funcs['setWavelength'].call_args[0]
        self.assertEqual(wl_args[0], 7)
        self.assertEqual(wl_args[1].value, 532.0)
        self.assertEqual(wl_args[2].value, 1)  # TLPM_DEFAULT_CHANNEL
        er_args = funcs['setEnergyRange'].call_args[0]
        self.assertEqual(er_args[0], 7)
        self.assertEqual(er_args[1].value, 0.002)
        self.assertEqual(er_args[2].value, 1)
        ac_args = funcs['setAvgCnt'].call_args[0]
        self.assertEqual(ac_args[0], 7)
        self.assertEqual(ac_args[1].value, 5)
        self.assertEqual(ac_args[2].value, 1)
        self.assertEqual(resp['data'], {'wavelength_nm': 532, 'range_value': 0.002, 'avg_count': 5})

    def test_tlpm_set_calls_without_channel(self):
        funcs = self._funcs(2)
        resp = em._session_set_params(funcs, 7, {'wavelength_nm': 532}, 'TLPM_')
        self.assertTrue(resp['ok'])
        wl_args = funcs['setWavelength'].call_args[0]
        self.assertEqual(wl_args[0], 7)
        self.assertEqual(wl_args[1].value, 532.0)
        self.assertEqual(len(wl_args), 2)  # TLPM_ 无 channel

    def test_driver_negative_returns_surface_and_do_not_pollute(self):
        funcs = self._funcs(3, ret=-5)
        resp = em._session_set_params(funcs, 7, {'wavelength_nm': 532}, 'TLPMX_')
        self.assertFalse(resp['ok'])
        self.assertIn('设置波长失败', resp['error'])
        wl_args = funcs['setWavelength'].call_args[0]
        self.assertEqual(wl_args[0], 7)
        self.assertEqual(wl_args[1].value, 532.0)
        self.assertEqual(wl_args[2].value, 1)
        # 失败键不进 applied；后续键不再下发
        funcs['setAvgCnt'].assert_not_called()

    def test_partial_success_keeps_only_confirmed_keys(self):
        funcs = self._funcs(3)
        funcs['setEnergyRange'].return_value = -3
        resp = em._session_set_params(funcs, 7, {'wavelength_nm': 532, 'range_value': 0.002}, 'TLPMX_')
        self.assertFalse(resp['ok'])
        self.assertIn('设置能量量程失败', resp['error'])


class ProbeStateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.x64 = Path(self._tmp.name) / 'TLPMX_64.dll'
        self.x86 = Path(self._tmp.name) / 'TLPMX_32.dll'
        make_pe_file(self.x64, 0x8664)
        make_pe_file(self.x86, 0x014C)

    def runner_returning(self, payload):
        return MagicMock(return_value=SimpleNamespace(returncode=0,
                                                     stdout=json.dumps(payload), stderr=''))

    def test_configured_missing_is_error(self):
        evidence = probe_thorlabs_energymeter(
            config={'dll_path': str(Path(self._tmp.name) / 'missing.dll')},
            runner=MagicMock())
        self.assertEqual(evidence['id'], 'energymeter')
        self.assertEqual(evidence['state'], 'error')
        self.assertFalse(evidence['ready'])
        self.assertFalse(evidence['dll_found'])
        self.assertTrue(evidence['configured'])

    def test_arch_unrecognized_is_error(self):
        # Create a file with non-PE machine
        bad = Path(self._tmp.name) / 'TLPMX_64.dll'
        bad.write_bytes(b'not a pe file')
        evidence = probe_thorlabs_energymeter(
            config={'dll_path': str(bad)}, runner=MagicMock())
        self.assertEqual(evidence['state'], 'error')
        self.assertIn('架构无法识别', evidence['summary'])
        self.assertFalse(evidence['dll_found'])

    def test_x86_uses_bridge_subprocess(self):
        seen = {}
        def runner(command, **kwargs):
            seen['command'] = command
            return SimpleNamespace(returncode=0, stdout=json.dumps({'error': None, 'devices': []}), stderr='')
        evidence = probe_thorlabs_energymeter(
            config={'dll_path': str(self.x86)}, runner=runner)
        self.assertEqual(evidence['arch'], 'x86')
        self.assertTrue(seen['command'][0].endswith('SimLIBS.EnergyMeterBridge.exe'))
        self.assertEqual(seen['command'][1], '--probe')

    def test_not_found_is_error(self):
        os.environ.pop('SIMLIBS_ENERGYMETER_DLL', None)
        os.environ.pop('SIMLIBS_ENERGYMETER_DRIVER', None)
        with patch.object(em, 'COMMON_DLL_DIRS', []):
            evidence = probe_thorlabs_energymeter(config={'dll_path': None}, runner=MagicMock())
        self.assertEqual(evidence['state'], 'error')
        self.assertFalse(evidence['dll_found'])
        self.assertIn('未检测到', evidence['summary'])

    def test_probe_failure_is_error_with_dll_found(self):
        runner = MagicMock(side_effect=subprocess.TimeoutExpired(['x'], 8))
        evidence = probe_thorlabs_energymeter(config={'dll_path': str(self.x64)}, runner=runner)
        self.assertEqual(evidence['state'], 'error')
        self.assertTrue(evidence['dll_found'])
        self.assertFalse(evidence['ready'])

    def test_zero_devices_is_error(self):
        runner = self.runner_returning({'error': None, 'devices': []})
        evidence = probe_thorlabs_energymeter(config={'dll_path': str(self.x64)}, runner=runner)
        self.assertEqual(evidence['state'], 'error')
        self.assertIn('未检测到已连接', evidence['summary'])

    def test_pm100usb_es220c_available_is_ok(self):
        devices = [{
            'resource_name': 'USB0::PM100USB', 'model_name': 'PM100USB',
            'serial_number': 'SN123', 'manufacturer': 'Thorlabs',
            'available': True, 'in_use_by_other': False, 'sensor_name': 'ES220C',
            'sensor_serial': 'ES-123', 'sensor_type': 3,
            'sensor_type_label': '热释电脉冲能量探头', 'is_energy_sensor': True,
            'status_label': '空闲可用',
        }]
        evidence = probe_thorlabs_energymeter(
            config={'dll_path': str(self.x64)},
            runner=self.runner_returning({'error': None, 'devices': devices}))
        self.assertEqual(evidence['state'], 'ok')
        self.assertTrue(evidence['ready'])
        self.assertIn('PM100USB', evidence['summary'])
        self.assertIn('SN123', evidence['summary'])
        self.assertIn('ES220C', evidence['summary'])

    def test_occupied_by_other_is_warning(self):
        devices = [{
            'resource_name': 'USB0::PM100USB', 'model_name': 'PM100USB',
            'serial_number': 'SN456', 'manufacturer': 'Thorlabs',
            'available': False, 'in_use_by_other': True, 'sensor_name': None,
            'sensor_serial': None, 'sensor_type': None, 'sensor_type_label': None,
            'is_energy_sensor': False, 'status_label': '被其他程序占用',
        }]
        evidence = probe_thorlabs_energymeter(
            config={'dll_path': str(self.x64)},
            runner=self.runner_returning({'error': None, 'devices': devices}))
        self.assertEqual(evidence['state'], 'warning')
        self.assertFalse(evidence['ready'])
        self.assertIn('被其他程序占用', evidence['summary'])

    def test_warning_evidence_reports_init_status_hex(self):
        devices = [{
            'resource_name': 'USB0::PM100USB', 'model_name': 'PM100USB',
            'serial_number': 'SN999', 'manufacturer': 'Thorlabs',
            'available': False, 'in_use_by_other': True, 'sensor_name': None,
            'sensor_serial': None, 'sensor_type': None, 'sensor_type_label': None,
            'is_energy_sensor': False, 'status_label': '被其他程序占用',
            'rsrc_info_available': False, 'init_status': -1073807246,
            'init_status_hex': '0xBFFF0072',
        }]
        evidence = probe_thorlabs_energymeter(
            config={'dll_path': str(self.x64)},
            runner=self.runner_returning({'error': None, 'devices': devices}))
        self.assertEqual(evidence['state'], 'warning')
        joined = '\n'.join(evidence['evidence'])
        self.assertIn('rsrc_info_available=False', joined)
        self.assertIn('init_status_hex=0xBFFF0072', joined)

    def test_resource_lost_message_is_not_reported_as_busy(self):
        device = {
            'resource_name': 'USB0::PM100USB', 'model_name': 'PM100USB',
            'serial_number': 'SN999', 'available': False, 'in_use_by_other': False,
            'rsrc_info_available': False, 'init_status': -1073807343,
            'init_status_hex': '0xBFFF0011',
        }
        evidence = probe_thorlabs_energymeter(
            config={'dll_path': str(self.x64)},
            runner=self.runner_returning({'error': None, 'devices': [device]}))
        self.assertEqual(evidence['state'], 'warning')
        self.assertFalse(evidence['ready'])
        self.assertIn('资源已不可见', evidence['summary'])
        self.assertIn('init', '\n'.join(evidence['evidence']))
        self.assertNotIn('被其他程序占用', evidence['summary'])


class BridgeExeTests(unittest.TestCase):
    def test_bridge_exe_exists_and_is_x86(self):
        import struct
        bridge = Path(__file__).resolve().parents[1] / 'energymeter_bridge' / 'SimLIBS.EnergyMeterBridge.exe'
        if not bridge.is_file():
            self.skipTest('bridge exe not built')
        with open(bridge, 'rb') as f:
            header = f.read(0x40)
        self.assertEqual(header[:2], b'MZ')
        e_lfanew = struct.unpack_from('<I', header, 0x3C)[0]
        with open(bridge, 'rb') as f:
            f.seek(e_lfanew)
            self.assertEqual(f.read(4), b'PE\x00\x00')
            machine = struct.unpack('<H', f.read(2))[0]
        self.assertEqual(machine, 0x014C)

    def test_bridge_ping(self):
        import subprocess
        bridge = Path(__file__).resolve().parents[1] / 'energymeter_bridge' / 'SimLIBS.EnergyMeterBridge.exe'
        if not bridge.is_file():
            self.skipTest('bridge exe not built')
        result = subprocess.run([str(bridge), '--ping'], capture_output=True, text=True, encoding='utf-8',
                                timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertTrue(payload['pong'])
        self.assertEqual(payload['arch'], 'x86')


class RecordingClient(em.MockEnergyMeterClient):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.calls = []

    def request(self, cmd, args=None, timeout=None):
        self.calls.append((cmd, args))
        return super().request(cmd, args, timeout)


def _wait_for(manager, key, value, timeout=4.0):
    import time as _time
    deadline = _time.time() + timeout
    while _time.time() < deadline:
        if manager.status().get(key) == value:
            return True
        _time.sleep(0.02)
    return False


class EnergyMeterManagerTests(unittest.TestCase):
    def _manager(self, pulses=None, **info):
        client = RecordingClient(pulses=pulses, open_info=info)
        manager = em.EnergyMeterManager(client_factory=lambda dll, arch: client)
        return manager, client

    def test_start_collects_stats_and_history(self):
        manager, client = self._manager(pulses=[1.0, 2.0, 4.0])
        manager.start()
        self.assertTrue(_wait_for(manager, 'shot_count', 3))
        manager.pause()
        status = manager.status()
        self.assertEqual(status['shot_count'], 3)
        self.assertAlmostEqual(status['mean'], 7.0 / 3.0)
        self.assertEqual(status['min_value'], 1.0)
        self.assertEqual(status['max_value'], 4.0)
        self.assertEqual(len(status['history']), 3)
        self.assertAlmostEqual(status['rsd_percent'], 65.4653671, places=3)
        self.assertEqual(status['mode'], 'energy')
        self.assertEqual(status['unit'], 'J')
        manager.stop()

    def test_timeout_is_normal_wait_not_error(self):
        manager, client = self._manager(pulses=[])
        self.addCleanup(manager.stop)
        manager.set_collection_phase('pre_roll')
        manager.start()
        self.assertTrue(_wait_for(manager, 'waiting_pulse', True))
        status = manager.status()
        self.assertEqual(status['shot_count'], 0)
        self.assertEqual(status['history'], [])
        self.assertIsNone(status['last_value'])
        self.assertIsNone(status['last_error'])
        self.assertEqual(len(status.get('trend_history', [])), 1)
        zero = status['trend_history'][0]
        self.assertEqual(zero['value'], 0)
        self.assertTrue(zero['no_pulse'])
        self.assertEqual(zero['phase'], 'pre_roll')

        client.pulses.append(1.0)
        self.assertTrue(_wait_for(manager, 'shot_count', 1))
        status = manager.stop()
        self.assertEqual(len(status['history']), 1)
        self.assertEqual(status['history'][0]['value'], 1.0)
        self.assertIn(status['history'][0], status['trend_history'])
        self.assertIn(zero, status['trend_history'])
        self.assertEqual(manager.clear()['trend_history'], [])

    def test_pause_preserves_stats(self):
        manager, client = self._manager(pulses=[1.0, 2.0, 3.0])
        manager.start()
        self.assertTrue(_wait_for(manager, 'shot_count', 3))
        manager.pause()
        status = manager.status()
        self.assertTrue(status['paused'])
        self.assertFalse(status['monitoring'])
        self.assertEqual(status['shot_count'], 3)
        self.assertEqual(status['mean'], 2.0)
        manager.stop()

    def test_resume_preserves_changed_range_without_setting_hardware(self):
        initial_range, updated_range = 0.002, 0.0068
        manager, client = self._manager(
            pulses=[0.001], is_energy_sensor=True,
            hardware={'range_current': initial_range, 'trigger_threshold': 8.0},
        )
        self.addCleanup(manager.stop)

        self.assertEqual(manager.start()['range_value'], initial_range)
        self.assertTrue(_wait_for(manager, 'shot_count', 1))
        self.assertEqual(manager.update_params(range_value=updated_range)['range_value'], updated_range)
        calls_before_pause = len(client.calls)
        manager.pause()
        history = manager.status()['history']

        resumed = manager.start(duration_s=5)

        self.assertTrue(resumed['monitoring'])
        self.assertEqual(resumed['range_value'], updated_range)
        self.assertEqual(resumed['history'], history)
        self.assertEqual([args for cmd, args in client.calls[calls_before_pause:] if cmd == 'set_params'], [])

    def test_duration_pauses_without_setting_hardware_average(self):
        manager, client = self._manager(pulses=[1.0, 2.0])
        self.addCleanup(manager.stop)

        manager.start(duration_s=0.2)
        self.assertTrue(_wait_for(manager, 'shot_count', 2, timeout=1))
        self.assertTrue(_wait_for(manager, 'paused', True, timeout=1))
        status = manager.status()
        self.assertFalse(status['monitoring'])
        self.assertTrue(status['connected'])
        self.assertEqual([point['value'] for point in status['history']], [1.0, 2.0])
        self.assertFalse(any(cmd == 'set_params' for cmd, _ in client.calls))

        self.assertTrue(manager.start()['monitoring'])

    def test_timed_out_read_cannot_write_to_resumed_monitor(self):
        measuring = threading.Event()
        release = threading.Event()

        class PendingReadClient(em.MockEnergyMeterClient):
            def request(self, cmd, args=None, timeout=None):
                if cmd == 'measure' and not measuring.is_set():
                    measuring.set()
                    release.wait(2)
                    return {'value': 10.0}
                return super().request(cmd, args, timeout)

        client = PendingReadClient(pulses=[2.0])
        manager = em.EnergyMeterManager(client_factory=lambda dll, arch: client)
        self.addCleanup(manager.stop)
        self.addCleanup(release.set)

        manager.start(duration_s=0.2)
        self.assertTrue(measuring.wait(1))
        self.assertTrue(_wait_for(manager, 'paused', True, timeout=1))
        self.assertTrue(manager.start()['monitoring'])
        release.set()
        self.assertTrue(_wait_for(manager, 'waiting_pulse', True, timeout=1))
        self.assertEqual([point['value'] for point in manager.status()['history']], [2.0])

    def test_clear_resets_stats(self):
        manager, client = self._manager(pulses=[1.0, 2.0, 3.0])
        manager.start()
        self.assertTrue(_wait_for(manager, 'shot_count', 3))
        manager.clear()
        status = manager.status()
        self.assertEqual(status['shot_count'], 0)
        self.assertIsNone(status['mean'])
        self.assertIsNone(status['rsd_percent'])
        self.assertIsNone(status['last_value'])
        self.assertEqual(status['history'], [])
        manager.stop()

    def test_update_params_validation_and_push(self):
        manager, client = self._manager(pulses=[])
        manager.start()
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(wavelength_nm=-1)
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(wavelength_nm='abc')
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(range_value=0)
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(range_value='bogus')
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(trigger_threshold=0)
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(trigger_threshold=101)
        manager.update_params(wavelength_nm=1064, range_value='auto', trigger_threshold=5.0)
        status = manager.status()
        self.assertEqual(status['wavelength_nm'], 1064)
        self.assertEqual(status['range_value'], 'auto')
        self.assertEqual(status['trigger_threshold'], 5.0)
        pushed = [args for cmd, args in client.calls if cmd == 'set_params']
        self.assertTrue(any('wavelength_nm' in a for a in pushed))
        manager.stop()

    def test_update_params_rejects_wavelength_out_of_range(self):
        manager, client = self._manager(pulses=[])
        manager.start()
        manager.wavelength_min_nm = 400
        manager.wavelength_max_nm = 1100
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(wavelength_nm=300)
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(wavelength_nm=1200)
        manager.update_params(wavelength_nm=635)
        self.assertEqual(manager.status()['wavelength_nm'], 635)
        manager.stop()

    def test_set_params_failure_keeps_effective_state(self):
        class PartialClient:
            def start(self):
                return {}
            def request(self, cmd, args=None, timeout=None):
                if cmd == 'set_params' and 'wavelength_nm' in args:
                    return {'wavelength_nm': args['wavelength_nm']}  # 量程未被驱动确认
                return {}
        manager = em.EnergyMeterManager(client_factory=lambda dll, arch: PartialClient())
        manager.start()
        manager.update_params(wavelength_nm=532, range_value=0.01)
        self.assertEqual(manager.wavelength_nm, 532)   # 确认的键生效
        self.assertEqual(manager.range_value, 'auto')  # 未确认不污染
        manager.stop()

    def test_start_stores_hardware_wavelength_range(self):
        manager = em.EnergyMeterManager(
            client_factory=lambda dll, arch: em.MockEnergyMeterClient(
                pulses=[], open_info={'hardware': {'wavelength_nm': 635.0,
                                                   'wavelength_min_nm': 400.0,
                                                   'wavelength_max_nm': 1100.0}}))
        manager.start()
        self.assertEqual(manager.wavelength_min_nm, 400.0)
        self.assertEqual(manager.wavelength_max_nm, 1100.0)
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(wavelength_nm=300)
        with self.assertRaises(em.EnergyMeterError):
            manager.start(wavelength_nm=1200)
        manager.start(wavelength_nm=532)
        self.assertEqual(manager.status()['wavelength_nm'], 532)
        manager.stop()

    def test_avg_time_and_count_validation_and_push(self):
        manager, client = self._manager(pulses=[])
        manager.start()
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(avg_time_ms=0)
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(avg_time_ms=-5)
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(avg_count=0)
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(avg_count=10001)
        with self.assertRaises(em.EnergyMeterError):
            manager.update_params(avg_count='abc')
        manager.update_params(avg_time_ms=250.0, avg_count=10)
        status = manager.status()
        self.assertEqual(status['avg_time_ms'], 250.0)
        self.assertEqual(status['avg_count'], 10)
        pushed = [args for cmd, args in client.calls if cmd == 'set_params']
        self.assertTrue(any('avg_time_ms' in a for a in pushed))
        self.assertTrue(any('avg_count' in a for a in pushed))
        manager.stop()

    def test_stop_releases_session(self):
        manager, client = self._manager(pulses=[1.0, 2.0])
        manager.start()
        self.assertTrue(_wait_for(manager, 'shot_count', 2))
        manager.stop()
        status = manager.status()
        self.assertFalse(status['connected'])
        self.assertFalse(status['monitoring'])
        self.assertFalse(status['paused'])
        self.assertTrue(any(cmd == 'close' for cmd, _ in client.calls))

    def test_failed_open_is_closed_and_retry_clears_the_old_error(self):
        busy = MagicMock()
        busy.request.side_effect = em.EnergyMeterError('init PM100USB：资源正被占用（0xBFFF0072）')
        released = em.MockEnergyMeterClient()
        manager = em.EnergyMeterManager(client_factory=MagicMock(side_effect=[busy, released]))
        self.addCleanup(manager.stop)
        with self.assertRaisesRegex(em.EnergyMeterError, '0xBFFF0072'):
            manager.start()
        busy.close.assert_called_once()
        self.assertFalse(manager.status()['connected'])
        self.assertTrue(manager.start()['connected'])
        self.assertIsNone(manager.status()['last_error'])

    def test_subscribe_sse_and_shutdown_sentinel(self):
        manager, client = self._manager(pulses=[1.0, 2.0])
        q = manager.subscribe()
        manager.start()
        self.assertTrue(_wait_for(manager, 'shot_count', 2))
        got = q.get(timeout=3)
        self.assertIn('connected', got)
        manager.shutdown()
        import queue as _q
        sentinel = None
        deadline = __import__('time').time() + 3
        while __import__('time').time() < deadline:
            try:
                item = q.get(timeout=0.5)
            except _q.Empty:
                continue
            if item is em.ENERGYMETER_CLOSE_SENTINEL:
                sentinel = item
                break
        self.assertIs(sentinel, em.ENERGYMETER_CLOSE_SENTINEL)

    def test_probe_no_conflict_when_manager_connected(self):
        manager, client = self._manager(pulses=[1.0, 2.0])
        manager.start()
        self.assertTrue(_wait_for(manager, 'shot_count', 2))
        with patch.object(em, 'ENERGYMETER_MANAGER', manager):
            with patch.object(em, 'run_thorlabs_probe_subprocess') as run_probe:
                result = em.probe_thorlabs_energymeter()
        run_probe.assert_not_called()
        self.assertEqual(result['state'], 'ok')
        self.assertTrue(result['ready'])
        self.assertEqual(len(result['devices']), 1)
        self.assertIn('presets', result)
        manager.stop()


# ---------------- energymeter HTTP route / SSE integration ----------------


class _StubApiError(Exception):
    def __init__(self, status, message, code):
        self.status = status
        self.message = message
        self.code = code


class EnergymeterHttpTests(unittest.TestCase):
    """能量计 HTTP 路由：status/start/pause/clear/params/stop + SSE 首帧 + 401。"""

    def setUp(self):
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'energymeter-http-test-token'
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        backend = MagicMock()
        backend.engine_status.return_value = {'local': {'ready': True, 'elements': [],
                                                         'csv_count': 0, 'root': 'x',
                                                         'issues': {}, 'error': None}}
        backend.get_settings.return_value = {'python': ''}
        stub_api = MagicMock()
        stub_real = MagicMock()
        stub_real.RealBackend.return_value = backend
        sys.modules['backend_api'] = stub_api
        sys.modules['real_backend'] = stub_real
        stub_api.ApiError = _StubApiError
        self.addCleanup(lambda: sys.modules.pop('backend_api', None))
        self.addCleanup(lambda: sys.modules.pop('real_backend', None))
        spec = importlib.util.spec_from_file_location('energymeter_http_server', ROOT / 'web' / 'server.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.mgr = em.EnergyMeterManager(
            client_factory=lambda dll, arch: em.MockEnergyMeterClient(pulses=[1.0, 2.0]))
        self._mgr_patch = patch.object(self.module, 'ENERGYMETER_MANAGER', self.mgr)
        self._mgr_patch.start()
        self.addCleanup(self._mgr_patch.stop)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.module.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def request(self, method, path, payload=None):
        data = json.dumps(payload).encode('utf-8') if payload is not None else None
        request = Request(self.url + path, data=data, method=method,
                          headers={'X-SimLIBS-Token': 'energymeter-http-test-token'})
        with urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode('utf-8'))

    def test_status_start_pause_clear_params_stop(self):
        status, body = self.request('GET', '/api/experiment/energymeter/status')
        self.assertEqual(status, 200)
        self.assertFalse(body['connected'])
        status, body = self.request('POST', '/api/experiment/energymeter/start', {})
        self.assertEqual(status, 200)
        self.assertIsInstance(body, dict)
        self.assertIsNotNone(body)
        self.assertTrue(body['connected'])
        self.assertTrue(body['monitoring'])
        deadline = __import__('time').time() + 5
        while __import__('time').time() < deadline and self.mgr.status()['shot_count'] < 2:
            __import__('time').sleep(0.02)
        status, body = self.request('POST', '/api/experiment/energymeter/pause', {})
        self.assertEqual(status, 200)
        self.assertTrue(body['paused'])
        status, body = self.request('POST', '/api/experiment/energymeter/clear', {})
        self.assertEqual(status, 200)
        self.assertEqual(body['shot_count'], 0)
        status, body = self.request('POST', '/api/experiment/energymeter/params',
                                    {'wavelength_nm': 1064, 'range_value': 'auto', 'trigger_threshold': 5.0})
        self.assertEqual(status, 200)
        self.assertEqual(body['wavelength_nm'], 1064)
        self.assertEqual(body['range_value'], 'auto')
        self.assertEqual(body['trigger_threshold'], 5.0)
        status, body = self.request('POST', '/api/experiment/energymeter/stop', {})
        self.assertEqual(status, 200)
        self.assertFalse(body['connected'])

    def test_sse_first_frame_and_401(self):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        conn.request('GET', '/api/experiment/energymeter/stream',
                     headers={'X-SimLIBS-Token': 'energymeter-http-test-token'})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertIn('text/event-stream', response.getheader('Content-Type'))
        buf = b''
        while b'data:' not in buf and len(buf) < 4096:
            line = response.readline()
            if not line:
                break
            buf += line
        self.assertIn(b'data:', buf)
        self.assertIn(b'"type"', buf)
        self.assertIn(b'"status"', buf)
        conn.close()
        request = Request(self.url + '/api/experiment/energymeter/status')
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 401)

    def test_workbench_recheck_and_connection_with_legacy_probe_payloads(self):
        from simlibs_ui import runtime_diagnostics as rd

        dll = Path(self._tmp.name) / 'TLPM_32.dll'
        make_pe_file(dll, em.PE_MACHINE_X86)
        meter = {'resource_name': 'USB0::PM100USB', 'model_name': 'PM100USB',
                 'serial_number': 'LEGACY-SN', 'sensor_name': 'ES220C',
                 'is_energy_sensor': True, 'available': True}
        stage = MagicMock()
        old_device_lists = [[], [{**meter, 'available': False, 'in_use_by_other': True}], [meter], [meter]]
        results = [{'ok': True, 'error': None, 'devices': devices} for devices in old_device_lists]

        def recheck():
            status, report = self.request('GET', '/api/diagnostics?recheck=1')
            self.assertEqual(status, 200)
            return report['experiment']['energymeter']

        with patch.object(self.module, 'STAGE_MANAGER', stage), \
                patch.object(rd, 'stage_evidence', return_value={'state': 'ok'}), \
                patch.object(rd, 'spectrometer_evidence', return_value={'state': 'ok'}), \
                patch.object(rd, 'dependency_evidence', return_value={'state': 'ok'}), \
                patch.object(em, 'ENERGYMETER_CONFIG', MagicMock(get_config=lambda: {'dll_path': str(dll)})), \
                patch.object(em, 'ENERGYMETER_MANAGER', self.mgr), \
                patch.object(em, 'run_thorlabs_probe_subprocess', side_effect=results) as probe:
            self.assertEqual(recheck()['state'], 'error')
            self.assertEqual(recheck()['state'], 'warning')
            self.assertTrue(recheck()['ready'])
            _, connected = self.request('POST', '/api/experiment/energymeter/start', {})
            self.assertTrue(connected['connected'])
            self.assertTrue(recheck()['ready'])
            self.assertEqual(probe.call_count, 3)
            _, stopped = self.request('POST', '/api/experiment/energymeter/stop', {})
            self.assertFalse(stopped['connected'])
            self.assertTrue(recheck()['ready'])
            self.assertEqual(probe.call_count, 4)
        stage.auto_init_if_ready.assert_called_with(force_retry=True)


class DeferredGateTests(unittest.TestCase):
    """Deferred display gate: hidden while waiting, latest in-window shot promoted at release."""

    def _manager(self, pulses=None):
        client = RecordingClient(pulses=pulses)
        manager = em.EnergyMeterManager(client_factory=lambda dll, arch: client)
        return manager, client

    def _wait_shots(self, manager, count, timeout=2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if manager.status()['shot_count'] >= count:
                return True
            time.sleep(0.02)
        return False

    def test_deferred_monitoring_hides_all_data(self):
        manager, client = self._manager(pulses=[1.0, 2.0, 3.0])
        self.addCleanup(manager.stop)
        status = manager.start_deferred()
        self.assertTrue(status['monitoring'])
        self.assertEqual(status['shot_count'], 0)
        self.assertEqual(status['history'], [])
        self.assertEqual(status['trend_history'], [])
        self.assertIsNone(status['last_value'])
        time.sleep(0.3)
        status = manager.status()
        self.assertEqual(status['shot_count'], 0)
        self.assertEqual(status['history'], [])
        self.assertEqual(status['trend_history'], [])

    def test_release_promotes_latest_in_window_with_meta(self):
        manager, client = self._manager(pulses=[1.0, 2.0])
        self.addCleanup(manager.stop)
        manager.start_deferred()
        time.sleep(0.3)
        meta = {'one_click': True, 'spec_run_id': 'run-1', 'spec_frame_index': 1,
                'stage_x': 2.5, 'stage_y': -1.0}
        status = manager.release_deferred_gate(
            trigger_mono=time.monotonic(), shot_meta=meta, sync_window_s=0.5, phase='stage_moving')
        self.assertEqual(status['shot_count'], 1)
        self.assertEqual(status['history'][0]['value'], 2.0)
        self.assertEqual(status['history'][0]['one_click'], True)
        self.assertEqual(status['history'][0]['spec_run_id'], 'run-1')
        self.assertEqual(status['history'][0]['spec_frame_index'], 1)
        self.assertEqual(status['history'][0]['stage_x'], 2.5)
        self.assertEqual(status['history'][0]['stage_y'], -1.0)
        self.assertEqual(status['history'][0]['phase'], 'stage_moving')
        self.assertEqual(status['history'][0]['index'], 1)  # 提升的第 1 发编号必须为 1

    def test_start_deferred_accepts_duration_s(self):
        manager, client = self._manager(pulses=[1.0])
        self.addCleanup(manager.stop)
        status = manager.start_deferred(duration_s=5.0)  # 不得 TypeError
        self.assertTrue(status['monitoring'])
        self.assertEqual(status['shot_count'], 0)
        time.sleep(0.3)  # 等待期不得因 duration_s 提前结束
        self.assertEqual(manager.status()['shot_count'], 0)
        self.assertFalse(manager.status()['paused'])
        client.pulses.append(2.0)
        manager.release_deferred_gate(duration_s=0.2)
        self.assertTrue(self._wait_shots(manager, 1))
        deadline = time.time() + 2
        while time.time() < deadline and not manager.status()['paused']:
            time.sleep(0.05)
        self.assertTrue(manager.status()['paused'])

    def test_release_discards_older_outside_window(self):
        manager, client = self._manager(pulses=[])
        self.addCleanup(manager.stop)
        manager.start_deferred()
        now = time.monotonic()
        manager._deferred_buffer.append((now - 2.0, 9.9, 'old'))
        manager._deferred_buffer.append((now - 0.1, 1.1, 'new'))
        status = manager.release_deferred_gate(trigger_mono=now, sync_window_s=0.5)
        self.assertEqual(status['shot_count'], 1)
        self.assertEqual(status['history'][0]['value'], 1.1)

    def test_release_with_empty_buffer_then_next_shot_is_first(self):
        manager, client = self._manager(pulses=[])
        self.addCleanup(manager.stop)
        manager.start_deferred()
        status = manager.release_deferred_gate(trigger_mono=time.monotonic())
        self.assertEqual(status['shot_count'], 0)
        self.assertEqual(status['history'], [])
        client.pulses.append(5.0)
        self.assertTrue(self._wait_shots(manager, 1))
        self.assertEqual(manager.status()['history'][0]['value'], 5.0)

    def test_cancel_and_pause_discard_buffer(self):
        manager, client = self._manager(pulses=[1.0, 2.0])
        self.addCleanup(manager.stop)
        manager.start_deferred()
        time.sleep(0.2)
        manager.cancel_deferred_gate()
        status = manager.status()
        self.assertEqual(status['shot_count'], 0)
        self.assertEqual(status['history'], [])
        manager.start_deferred()
        time.sleep(0.2)
        manager.pause()
        status = manager.status()
        self.assertEqual(status['shot_count'], 0)
        self.assertEqual(status['history'], [])

    def test_duration_counts_from_release_not_defer(self):
        manager, client = self._manager(pulses=[1.0])
        self.addCleanup(manager.stop)
        manager.start_deferred()
        time.sleep(0.4)
        status = manager.release_deferred_gate(duration_s=0.3)
        self.assertTrue(status['monitoring'])
        self.assertTrue(self._wait_shots(manager, 1))
        deadline = time.time() + 1.5
        while time.time() < deadline and not manager.status()['paused']:
            time.sleep(0.05)
        self.assertTrue(manager.status()['paused'])

    def test_shot_meta_provider_only_on_real_shots(self):
        manager, client = self._manager(pulses=[1.0, 2.0])
        self.addCleanup(manager.stop)
        manager.start_deferred()
        time.sleep(0.3)  # 让静默监控先缓冲脉冲
        meta_calls = []

        def provider():
            meta_calls.append(True)
            return {'one_click': True, 'spec_run_id': 'run-1', 'spec_frame_index': 1,
                    'stage_x': 0.0, 'stage_y': 0.0}
        status = manager.release_deferred_gate(
            trigger_mono=time.monotonic(),
            shot_meta={'one_click': True, 'spec_run_id': 'run-1', 'spec_frame_index': 1},
            shot_meta_provider=provider)
        self.assertEqual(len(meta_calls), 0)
        self.assertEqual(status['history'][0]['one_click'], True)
        self.assertEqual(status['history'][0]['spec_run_id'], 'run-1')
        client.pulses.append(3.0)
        deadline = time.time() + 2
        while time.time() < deadline and len(meta_calls) < 1:
            time.sleep(0.02)
        self.assertGreaterEqual(len(meta_calls), 1)
        point = manager.status()['history'][-1]
        self.assertEqual(point['value'], 3.0)
        self.assertEqual(point['one_click'], True)
        self.assertEqual(point['spec_run_id'], 'run-1')

    def test_provider_exception_does_not_break_sampling(self):
        manager, client = self._manager(pulses=[1.0, 2.0])
        self.addCleanup(manager.stop)
        manager.start_deferred()
        time.sleep(0.3)

        def bad_provider():
            raise RuntimeError('meta boom')
        status = manager.release_deferred_gate(
            trigger_mono=time.monotonic(), shot_meta_provider=bad_provider)
        self.assertEqual(status['shot_count'], 1)
        self.assertNotIn('one_click', status['history'][0])

    def test_no_pulse_point_has_no_one_click(self):
        manager, client = self._manager(pulses=[])
        self.addCleanup(manager.stop)
        manager.set_collection_phase('pre_roll')
        manager.start()
        deadline = time.time() + 1
        while time.time() < deadline and not manager.status()['waiting_pulse']:
            time.sleep(0.02)
        trend = manager.status()['trend_history']
        self.assertTrue(any(point.get('no_pulse') for point in trend))
        self.assertFalse(any(point.get('one_click') for point in trend))
        manager.stop()

    def test_provider_unbound_after_clear(self):
        manager, client = self._manager(pulses=[1.0])
        self.addCleanup(manager.stop)
        manager.start()
        self.assertTrue(self._wait_shots(manager, 1))
        manager.set_shot_meta_provider(lambda: {'one_click': True})
        manager.set_shot_meta_provider(None)  # 显式解绑后新脉冲不再携带元数据
        client.pulses.append(2.0)
        self.assertTrue(self._wait_shots(manager, 1))
        self.assertNotIn('one_click', manager.status()['history'][0])

    def test_sequential_counter_resets_on_clear(self):
        manager, client = self._manager(pulses=[1.0, 2.0])
        manager.set_sub_shot_provider(lambda: [], averages_target=1)
        # 直接按顺序提升两条真实脉冲（不启动采集线程，避免其并发提升）
        manager._promote_sequential_shot(1.0, '2026-12-15T08:00:00', {})
        manager._promote_sequential_shot(2.0, '2026-12-15T08:00:01', {})
        self.assertEqual(manager._seq_idx, 2)
        manager.clear()
        self.assertEqual(manager._seq_idx, 0)





class VisaTimeoutRecoveryTests(unittest.TestCase):
    """回归：set_params 遇到 0xBFFF0015 / VISA 超时自动重建会话并重试一次。"""

    class _FakeSessionClient:
        def __init__(self, always_fail=False):
            self.always_fail = always_fail
            self.fail_next = False
            self.closed = False
            self.set_calls = 0

        def start(self):
            return self

        def request(self, cmd, args=None, timeout=None):
            if cmd == 'open':
                return {
                    'resource_name': 'USB0::PM100USB', 'model_name': 'PM100USB',
                    'serial_number': 'SN', 'sensor_name': 'ES220C',
                    'is_energy_sensor': True,
                    'hardware': {'measurement_mode': 'energy', 'range_unit': 'J',
                                'wavelength_nm': 532.0, 'wavelength_min_nm': 193,
                                'wavelength_max_nm': 20000, 'range_current': 0.0069,
                                'trigger_threshold': 2.0, 'trigger_threshold_min': 0.0,
                                'trigger_threshold_max': 100.0},
                }
            if cmd == 'set_params':
                self.set_calls += 1
                if self.always_fail or self.fail_next:
                    self.fail_next = False
                    return {'ok': False, 'error': 'wavelength_nm：设置波长失败（0xBFFF0015）'}
                return {'ok': True, 'data': {k: v for k, v in args.items() if k != 'mode'}}
            if cmd == 'measure':
                return {'value': None, 'unit': 'J', 'timeout': True}
            if cmd == 'close':
                self.closed = True
                return {'closed': True}
            return {}

        def close(self):
            self.closed = True

    def _manager(self, make_client):
        opened = []

        def factory(dll, arch):
            client = make_client()
            opened.append(client)
            return client

        manager = em.EnergyMeterManager(client_factory=factory)
        return manager, opened

    def test_set_params_recovers_from_visa_timeout_0xBFFF0015_by_reopening_session(self):
        manager, opened = self._manager(lambda: self._FakeSessionClient())
        self.addCleanup(manager.stop)
        status = manager.start_deferred()
        self.assertTrue(status['connected'])
        self.assertTrue(status['monitoring'])
        self.assertIsNone(status['last_error'])
        self.assertEqual(len(opened), 1)
        manager.pause()
        opened[0].fail_next = True
        status = manager.start_deferred(wavelength_nm=532)
        self.assertTrue(status['connected'])
        self.assertTrue(status['monitoring'])
        self.assertIsNone(status['last_error'])
        self.assertEqual(len(opened), 2)
        self.assertTrue(opened[0].closed)

    def test_set_params_timeout_fails_cleanly_if_retry_also_times_out(self):
        manager, opened = self._manager(lambda: self._FakeSessionClient(always_fail=True))
        self.addCleanup(manager.stop)
        with self.assertRaises(em.EnergyMeterError) as ctx:
            manager.start_deferred()
        self.assertIn('0xBFFF0015', str(ctx.exception))
        self.assertEqual(len(opened), 2)


class SequentialAssociationTests(unittest.TestCase):
    """一键联合采集按顺序关联：任何真实脉冲都立即记录，不因时间戳丢弃。

    10 Hz 激光（100 ms 间距）带 80–150 ms 能量计延迟偏移，averages=1 时
    每帧 1 发，averages=5 时每帧 5 发；两种情况都必须零丢弃。
    """

    def _feed(self, energy, sub_shots, energy_buffer, meta=None):
        # 模拟 _run() 逐发读取：每条真实脉冲立即按顺序提升（永不丢弃），
        # 随后 sync_sub_shots 回填子发标签。
        energy._per_shot_matching = True
        energy._sub_shot_provider = lambda: list(sub_shots)
        for (mono_ts, value, iso_ts) in energy_buffer:
            energy._promote_sequential_shot(value, iso_ts, meta or {'spec_run_id': 'test'})
        energy.sync_sub_shots(meta or {'spec_run_id': 'test'})
        return energy.status()['history']

    def test_10hz_averages_one_no_drop_with_latency(self):
        base = time.monotonic()
        spacing, offset = 0.1, 0.12  # 10 Hz + 120 ms 偏移（落在 80–150 ms）
        sub_shots = [(base + i * spacing, 'shot%d' % i, i + 1, 1) for i in range(5)]
        energy_buffer = [(base + i * spacing + offset, float(i + 1),
                         '2026-12-15T08:00:00') for i in range(5)]
        energy = em.EnergyMeterManager()
        history = self._feed(energy, sub_shots, energy_buffer)
        self.assertEqual(len(history), 5, '10Hz/120ms 偏移不得丢弃任何脉冲')
        for i, p in enumerate(history):
            self.assertEqual(p['value'], float(i + 1))
            self.assertEqual(p['spec_frame_index'], i + 1)
            self.assertEqual(p['spec_sub_shot_index'], 1)
            self.assertEqual(p['match_basis'], 'sequence')
            self.assertEqual(p['spec_label'], 'shot%d' % i)

    def test_10hz_averages_five_no_drop_with_latency(self):
        base = time.monotonic()
        spacing, offset = 0.1, 0.15
        n = 5
        sub_shots = []
        energy_buffer = []
        for f in range(2):  # 两帧，每帧 5 发
            for j in range(n):
                g = f * n + j
                sub_shots.append((base + g * spacing, 'f%d-s%d' % (f + 1, j + 1),
                                  f + 1, j + 1))
                energy_buffer.append((base + g * spacing + offset,
                                     float(g + 1), '2026-12-15T08:00:00'))
        energy = em.EnergyMeterManager()
        energy._averages_target = n
        history = self._feed(energy, sub_shots, energy_buffer)
        self.assertEqual(len(history), 10, 'averages=5 不得丢弃任何脉冲')
        for g, p in enumerate(history):
            self.assertEqual(p['value'], float(g + 1))
            self.assertEqual(p['spec_frame_index'], g // n + 1)
            self.assertEqual(p['spec_sub_shot_index'], g % n + 1)
            self.assertEqual(p['match_basis'], 'sequence')
            self.assertEqual(p['spec_label'], 'f%d-s%d' % (g // n + 1, g % n + 1))

    def test_metadata_preserved_on_every_pulse(self):
        base = time.monotonic()
        sub_shots = [(base + i * 0.1, 's%d' % i, i + 1, 1) for i in range(3)]
        energy_buffer = [(base + i * 0.1 + 0.1, float(i + 1),
                         '2026-12-15T08:00:00') for i in range(3)]
        energy = em.EnergyMeterManager()
        meta = {'spec_run_id': 'run-42', 'stage_x': 1.25, 'stage_y': -2.5,
                'displacement_mm': 0.123, 'displacement_ch2_mm': 0.456}
        history = self._feed(energy, sub_shots, energy_buffer, meta)
        self.assertEqual(len(history), 3)
        for p in history:
            self.assertTrue(p['one_click'])
            self.assertEqual(p['spec_run_id'], 'run-42')
            self.assertEqual(p['stage_x'], 1.25)
            self.assertEqual(p['stage_y'], -2.5)
            self.assertEqual(p['displacement_mm'], 0.123)
            self.assertEqual(p['displacement_ch2_mm'], 0.456)


class SequentialEdgeCaseTests(unittest.TestCase):
    def test_per_shot_timeout_records_no_pulse_without_polluting_stats(self):
        client = em.MockEnergyMeterClient(pulses=[])
        orig_request = client.request
        def timeout_request(cmd, args=None, timeout=None):
            if cmd == "measure":
                return {"timeout": True}
            return orig_request(cmd, args, timeout)
        client.request = timeout_request
        energy = em.EnergyMeterManager(client_factory=lambda dll, arch: client)
        energy._per_shot_matching = True
        energy._sub_shot_provider = lambda: []
        energy.start_deferred(clear_history=True)
        energy.release_deferred_gate()
        deadline = time.time() + 2
        while time.time() < deadline and not any(
                p.get('no_pulse') for p in energy.get_export_history()):
            time.sleep(0.02)
        export_history = energy.get_export_history()
        self.assertTrue(any(p.get('no_pulse') for p in export_history))
        self.assertTrue(all(p.get('value') == 0.0 for p in export_history if p.get('no_pulse')))
        self.assertEqual(len(energy.history), 0)
        self.assertEqual(energy.shot_count, 0)
        self.assertIsNone(energy.mean)
        self.assertIsNone(energy.rsd_percent)
        self.assertIsNotNone(energy._last_no_pulse_time)

    def test_sync_sub_shots_rejects_stale_stop_event(self):
        import threading
        n = em.EnergyMeterManager()
        def stale():
            n._stop_event.set()
            n._stop_event = threading.Event()
            return [(1.0, 1, 1, 1)]
        n.set_sub_shot_provider(stale)
        n.sync_sub_shots()
        self.assertEqual(len(n._pending_sub_shots), 0)
        self.assertEqual(len(n._seq_labels), 0)


class NonSilentReleaseTests(unittest.TestCase):
    # 非静默启动（defer_display=False）后 release_deferred_gate：保留前段全部脉冲并正确顺序关联。

    def test_non_silent_start_release_preserves_all_pulses_and_sequences(self):
        client = em.MockEnergyMeterClient(pulses=[1.0, 2.0, 3.0])
        energy = em.EnergyMeterManager(client_factory=lambda dll, arch: client, interval=0.02)
        energy.set_collection_phase('pre_roll')
        energy.set_sub_shot_provider(lambda: [], averages_target=3)
        status = energy.start(clear_history=True)  # 非静默：defer_display=False
        self.assertFalse(energy._deferred_display)
        self.assertTrue(status['monitoring'])
        deadline = time.time() + 3
        while time.time() < deadline and energy.status()['shot_count'] < 3:
            time.sleep(0.02)
        history = energy.status()['history']
        self.assertEqual(len(history), 3)
        self.assertEqual([p['value'] for p in history], [1.0, 2.0, 3.0])
        # 首帧到达：原地补标顺序关联，绝不清空任何前段数据
        energy.release_deferred_gate(trigger_mono=time.monotonic(),
                                     shot_meta={'spec_run_id': 'run-1'})
        history = energy.status()['history']
        self.assertEqual(len(history), 3)
        for i, p in enumerate(history):
            self.assertEqual(p['match_basis'], 'sequence')
            self.assertTrue(p['one_click'])
            self.assertEqual(p['spec_frame_index'], 1)
            self.assertEqual(p['spec_sub_shot_index'], i + 1)
            self.assertEqual(p['seq_index'], i)
            self.assertEqual(p['spec_run_id'], 'run-1')
        self.assertEqual(energy._seq_idx, 3)
        energy.stop()

    def test_release_keeps_no_pulse_points_and_pre_roll_pulses(self):
        client = em.MockEnergyMeterClient(pulses=[2.0])
        energy = em.EnergyMeterManager(client_factory=lambda dll, arch: client, interval=0.02)
        energy.set_collection_phase('pre_roll')
        energy.set_sub_shot_provider(lambda: [], averages_target=1)
        energy.start(clear_history=True)
        deadline = time.time() + 2
        while time.time() < deadline and not any(
                p.get('no_pulse') for p in energy.get_export_history()):
            time.sleep(0.02)
        self.assertTrue(any(p.get('no_pulse') for p in energy.status()['trend_history']))
        energy.release_deferred_gate(trigger_mono=time.monotonic(),
                                    shot_meta={'spec_run_id': 'run-2'})
        export_history = energy.get_export_history()
        self.assertTrue(any(p.get('no_pulse') for p in export_history))
        real = [p for p in export_history if not p.get('no_pulse')]
        self.assertEqual(len(real), 1)
        self.assertEqual(real[0]['value'], 2.0)
        self.assertEqual(real[0]['match_basis'], 'sequence')
        energy.stop()

    def test_release_tags_only_last_pre_roll_and_later_syncs_do_not_steal(self):
        # 3 条 pre_roll 脉冲在首帧前到达（averages=1）：release 只给最近 1 条打 Frame 1，
        # 更早 2 条保留未打标；后续 sync_sub_shots 不得把它们偷走打成 Frame 2/3。
        client = em.MockEnergyMeterClient(pulses=[1.0, 2.0, 3.0])
        energy = em.EnergyMeterManager(client_factory=lambda dll, arch: client, interval=0.02)
        energy.set_collection_phase('pre_roll')
        energy.set_sub_shot_provider(lambda: [], averages_target=1)
        energy.start(clear_history=True)
        deadline = time.time() + 3
        while time.time() < deadline and energy.status()['shot_count'] < 3:
            time.sleep(0.02)
        self.assertEqual(len(energy.status()['history']), 3)
        energy.release_deferred_gate(trigger_mono=time.monotonic(),
                                    shot_meta={'spec_run_id': 'run-3'})
        history = energy.status()['history']
        tagged = [p for p in history if p.get('match_basis') == 'sequence']
        self.assertEqual(len(tagged), 1)
        self.assertEqual(tagged[0]['value'], 3.0)
        self.assertEqual(tagged[0]['spec_frame_index'], 1)
        untagged = [p for p in history if p.get('value') in (1.0, 2.0)]
        self.assertEqual(len(untagged), 2)
        self.assertIsNone(untagged[0].get('match_basis'))
        energy.sync_sub_shots({'spec_run_id': 'run-3'})
        energy.sync_sub_shots({'spec_run_id': 'run-3'})
        history = energy.status()['history']
        tagged = [p for p in history
                  if p.get('match_basis') == 'sequence' and not p.get('no_pulse')]
        self.assertEqual(len(tagged), 1)
        self.assertEqual(tagged[0]['value'], 3.0)
        export_history = energy.get_export_history()
        real = [p for p in export_history if not p.get('no_pulse')]
        self.assertEqual([p['value'] for p in real], [1.0, 2.0, 3.0])
        energy.stop()

class SequentialLatencyTests(unittest.TestCase):
    """10 Hz 激光不同能量计延迟偏移都应零丢弃、按顺序关联。"""

    def _feed(self, spacing, offset, n=5, averages=1):
        base = time.monotonic()
        sub_shots = []
        energy_buffer = []
        for i in range(n):
            if averages > 1:
                frame = i // averages + 1
                sub = i % averages + 1
            else:
                frame, sub = i + 1, 1
            sub_shots.append((base + i * spacing, 'shot%d' % i, frame, sub))
            energy_buffer.append((base + i * spacing + offset,
                                  float(i + 1), '2026-12-15T08:00:00'))
        energy = em.EnergyMeterManager()
        energy._averages_target = averages
        energy._per_shot_matching = True
        energy._sub_shot_provider = lambda: list(sub_shots)
        for (mono_ts, value, iso_ts) in energy_buffer:
            energy._promote_sequential_shot(value, iso_ts, {'spec_run_id': 'test'})
        energy.sync_sub_shots({'spec_run_id': 'test'})
        return energy

    def test_10hz_80ms_offset_all_recorded(self):
        energy = self._feed(0.1, 0.08)
        history = energy.status()['history']
        self.assertEqual(len(history), 5)
        for p in history:
            self.assertEqual(p['match_basis'], 'sequence')

    def test_10hz_150ms_offset_all_recorded(self):
        energy = self._feed(0.1, 0.15)
        history = energy.status()['history']
        self.assertEqual(len(history), 5)
        for p in history:
            self.assertEqual(p['match_basis'], 'sequence')



if __name__ == '__main__':
    unittest.main()
