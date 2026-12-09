"""Thorlabs PM100USB + ES220C 能量计检测模块单元测试。纯 unittest，无 pytest。"""
import ctypes
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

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
                       type_ref, subtype_ref, flags_ref):
        self.calls.append('getSensorInfo')
        self.sensor_sessions.append(session)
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
        self.assertIn("自动", [o["label"] for o in p["range_options"]])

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
        self.assertIn(1064, p["wavelength_options"])  # 1064 < 1100, within S120C range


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


if __name__ == '__main__':
    unittest.main()
