"""Avantes AvaSpec 光谱仪检测模块单元测试。纯 unittest，无 pytest。"""
import ctypes
import importlib.util
import io
import json
import os
import struct
import subprocess
import sys
import queue
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
for path in (str(ROOT), str(ROOT / 'web')):
    if path not in sys.path:
        sys.path.insert(0, path)

from simlibs_ui import experiment_spectrometer as es
from simlibs_ui.experiment_spectrometer import (
    AvsIdentityType, SpectrometerConfig, read_pe_machine, resolve_avantes_dll,
    probe_avaspec_dll_inprocess, probe_avantes_spectrometer, run_avantes_probe_subprocess,
    SpectrometerManager, SpectrometerError, MockSpectrometerClient,
    SPECTROMETER_MANAGER, SPECTROMETER_CLOSE_SENTINEL,
    SpectrometerSessionClient,
)


def make_pe_file(path, machine):
    """构造最小 PE 文件：MZ 头 + e_lfanew + PE 签名 + Machine。"""
    header = bytearray(0x40)
    header[0:2] = b'MZ'
    struct.pack_into('<I', header, 0x3C, 0x40)
    path.write_bytes(bytes(header) + b'PE\x00\x00' + struct.pack('<H', machine))


class FakeAvsLib:
    """模拟 avaspecx64.dll：记录调用，按 buf_len 语义返回设备列表。"""

    def __init__(self, init_ret=1, devices=None):
        self.init_ret = init_ret
        self.devices = devices if devices is not None else []
        self.init_calls = 0
        self.update_calls = 0
        self.getlist_calls = []
        self.done_calls = 0
        self.AVS_Init = MagicMock(side_effect=self._init)
        self.AVS_UpdateUSBDevices = MagicMock(side_effect=self._update)
        self.AVS_GetList = MagicMock(side_effect=self._getlist)
        self.AVS_Done = MagicMock(side_effect=self._done)

    def _init(self, mode):
        self.init_calls += 1
        return self.init_ret

    def _update(self):
        self.update_calls += 1
        return 1

    def _getlist(self, buf_len, p_buf_len, arr):
        self.getlist_calls.append((buf_len, p_buf_len, arr))
        size = buf_len.value if hasattr(buf_len, 'value') else int(buf_len)
        if size == 0:
            target = 75 * max(1, len(self.devices))
            if hasattr(p_buf_len, 'value'):
                p_buf_len.value = target
            else:
                ctypes.cast(p_buf_len, ctypes.POINTER(ctypes.c_uint32))[0] = target
            return len(self.devices)
        for index, device in enumerate(self.devices):
            arr[index].SerialNumber = device['serial'].encode()
            arr[index].UserFriendlyName = device['name'].encode()
            arr[index].Status = device['status']
        return len(self.devices)

    def _done(self):
        self.done_calls += 1
        return 1


class _StubApiError(Exception):
    """backend_api 桩模块中 ApiError 的替身（真实类带 status/message/code）。"""

    def __init__(self, status, message, code):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code

    def to_dict(self):
        return {'error': self.message, 'code': self.code}


class StructureTests(unittest.TestCase):
    def test_identity_struct_size(self):
        self.assertEqual(ctypes.sizeof(AvsIdentityType), 75)

    def test_pe_machine_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            x64 = Path(tmp) / 'avaspecx64.dll'
            x86 = Path(tmp) / 'avaspec.dll'
            not_pe = Path(tmp) / 'notpe.dll'
            make_pe_file(x64, 0x8664)
            make_pe_file(x86, 0x014C)
            not_pe.write_bytes(b'not a pe file')
            self.assertEqual(read_pe_machine(x64), 0x8664)
            self.assertEqual(read_pe_machine(x86), 0x014C)
            self.assertIsNone(read_pe_machine(not_pe))


class ResolveDllTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.x64 = Path(self._tmp.name) / 'avaspecx64.dll'
        self.x86 = Path(self._tmp.name) / 'avaspec.dll'
        make_pe_file(self.x64, 0x8664)
        make_pe_file(self.x86, 0x014C)

    def test_explicit_file_priority(self):
        result = resolve_avantes_dll(str(self.x64))
        self.assertTrue(result['found'])
        self.assertEqual(result['dll_path'], str(self.x64))
        self.assertFalse(result['configured_missing'])

    def test_explicit_directory_scans_both_names(self):
        result = resolve_avantes_dll(str(self._tmp.name))
        self.assertTrue(result['found'])
        self.assertEqual(result['dll_path'], str(self.x64))

    def test_explicit_missing_marks_configured_missing(self):
        result = resolve_avantes_dll(str(Path(self._tmp.name) / 'missing.dll'))
        self.assertFalse(result['found'])
        self.assertTrue(result['configured_missing'])

    def test_x86_only_resolves_as_x86(self):
        result = resolve_avantes_dll(str(self.x86))
        self.assertTrue(result['found'])
        self.assertEqual(result['arch'], 'x86')
        self.assertEqual(result['dll_path'], str(self.x86))

    def test_x64_preferred_over_x86(self):
        result = resolve_avantes_dll(str(self._tmp.name))
        self.assertTrue(result['found'])
        self.assertEqual(result['arch'], 'x64')
        self.assertEqual(result['dll_path'], str(self.x64))

    def test_session_uses_x86_when_both_architectures_installed(self):
        for configured in (self.x64.parent, self.x64):
            with self.subTest(configured=configured):
                client = SpectrometerSessionClient(dll_path=configured)
                with patch.object(es.subprocess, 'Popen') as popen, patch.object(es.threading, 'Thread'):
                    client._ensure()
                self.assertEqual(popen.call_args.args[0][-1], str(self.x86))

    def test_session_rejects_x64_only_before_starting_bridge(self):
        self.x86.unlink()
        with patch.object(es, 'COMMON_DLL_DIRS', [self._tmp.name]), \
                patch.object(es.SPECTROMETER_CONFIG, 'get_config', return_value={}), \
                patch.object(es.subprocess, 'Popen') as popen:
            with self.assertRaisesRegex(SpectrometerError, '64 位.*32 位.*avaspec.dll'):
                SpectrometerSessionClient()._ensure()
            popen.assert_not_called()

    def test_common_dirs_priority_and_subdir_scan(self):
        # 常见目录与一级子目录扫描：优先 AvaSoft8，再 AvaSpecX64，再子目录
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp) / 'Avantes' / 'AvaSoft8'
            sub.mkdir(parents=True)
            dll = sub / 'avaspecx64.dll'
            make_pe_file(dll, 0x8664)
            with patch.object(es, 'COMMON_DLL_DIRS', [str(Path(tmp) / 'Avantes')]), \
                 patch.object(es, 'SCAN_SUBDIRS', (str(Path(tmp) / 'Avantes'),)):
                result = resolve_avantes_dll()
            self.assertTrue(result['found'])
            self.assertEqual(result['dll_path'], str(dll))

    def test_no_candidates_not_found(self):
        os.environ.pop('SIMLIBS_SPECTROMETER_DLL', None)
        os.environ.pop('SIMLIBS_SPECTROMETER_DRIVER', None)
        with patch.object(es, 'COMMON_DLL_DIRS', []):
            result = resolve_avantes_dll()
        self.assertFalse(result['found'])
        self.assertFalse(result['configured_missing'])
        self.assertFalse(result['arch_mismatch'])


class ConfigTests(unittest.TestCase):
    def test_persistence_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = SpectrometerConfig(data_dir=tmp)
            self.assertEqual(config.get_config(), {'dll_path': None})
            saved = config.set_dll_path('  C:\\dlls\\avaspecx64.dll  ')
            self.assertEqual(saved, {'dll_path': 'C:\\dlls\\avaspecx64.dll'})
            self.assertEqual(Path(tmp, 'spectrometer_config.json').is_file(), True)
            reloaded = SpectrometerConfig(data_dir=tmp)
            self.assertEqual(reloaded.get_config(), {'dll_path': 'C:\\dlls\\avaspecx64.dll'})
            cleared = config.set_dll_path('   ')
            self.assertEqual(cleared, {'dll_path': None})
            self.assertEqual(SpectrometerConfig(data_dir=tmp).get_config(), {'dll_path': None})

    def test_thread_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = SpectrometerConfig(data_dir=tmp)
            errors = []

            def worker(value):
                try:
                    for _ in range(50):
                        config.set_dll_path(value)
                except Exception as error:
                    errors.append(error)

            threads = [threading.Thread(target=worker, args=(value,)) for value in ('a', 'b')]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])


class InProcessProbeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dll = Path(self._tmp.name) / 'avaspecx64.dll'
        self.dll.write_bytes(b'dll')

    def test_init_update_getlist_done_sequence(self):
        lib = FakeAvsLib(devices=[{'serial': 'SN123', 'name': 'AvaSpec-ULS2048', 'status': 1}])
        result = probe_avaspec_dll_inprocess(self.dll, loader=lambda path: lib)
        self.assertIsNone(result['error'])
        self.assertEqual(lib.init_calls, 1)
        self.assertEqual(lib.update_calls, 1)
        self.assertEqual(lib.done_calls, 1)
        device = result['devices'][0]
        self.assertEqual(device['serial_number'], 'SN123')
        self.assertEqual(device['user_friendly_name'], 'AvaSpec-ULS2048')
        self.assertEqual(device['status_code'], 1)
        self.assertEqual(device['status_name'], 'USB_AVAILABLE')
        self.assertEqual(device['interface'], 'usb')
        self.assertTrue(device['available'])
        self.assertFalse(device['in_use_by_other'])

    def test_init_negative_returns_error_and_still_dones(self):
        lib = FakeAvsLib(init_ret=-5)
        result = probe_avaspec_dll_inprocess(self.dll, loader=lambda path: lib)
        self.assertEqual(result['error'], 'AVS_Init 返回错误码 -5')
        self.assertEqual(result['devices'], [])
        self.assertEqual(lib.done_calls, 1)

    def test_loader_exception_propagates_without_done(self):
        def boom(path):
            raise OSError('DLL 加载失败')
        with self.assertRaises(OSError):
            probe_avaspec_dll_inprocess(self.dll, loader=boom)

    def test_status_mapping(self):
        cases = {
            0: ('UNKNOWN', 'unknown', False, False),
            2: ('USB_IN_USE_BY_APPLICATION', 'usb', True, False),
            3: ('USB_IN_USE_BY_OTHER', 'usb', False, True),
            4: ('ETH_AVAILABLE', 'eth', True, False),
            6: ('ETH_IN_USE_BY_OTHER', 'eth', False, True),
            7: ('ETH_ALREADY_IN_USE_USB', 'usb', False, True),
        }
        for status, (name, interface, available, busy) in cases.items():
            lib = FakeAvsLib(devices=[{'serial': 'SN', 'name': 'n', 'status': status}])
            result = probe_avaspec_dll_inprocess(self.dll, loader=lambda path: lib)
            device = result['devices'][0]
            self.assertEqual((device['status_name'], device['interface'], device['available'],
                              device['in_use_by_other']), (name, interface, available, busy))


class SubprocessRunnerTests(unittest.TestCase):
    def test_timeout_is_contained(self):
        def runner(command, **kwargs):
            self.assertEqual(command[0], sys.executable)
            self.assertEqual(command[1], '-B')
            self.assertEqual(command[3], '--probe')
            raise subprocess.TimeoutExpired(command, 8)
        result = run_avantes_probe_subprocess('C:\\x\\avaspecx64.dll', runner=runner)
        self.assertFalse(result['ok'])
        self.assertIn('超时', result['error'])

    def test_nonzero_exit_is_contained(self):
        runner = MagicMock(return_value=SimpleNamespace(returncode=1, stdout='', stderr='boom'))
        result = run_avantes_probe_subprocess('C:\\x\\avaspecx64.dll', runner=runner)
        self.assertFalse(result['ok'])
        self.assertIn('退出码非零', result['error'])

    def test_bad_output_is_contained(self):
        runner = MagicMock(return_value=SimpleNamespace(returncode=0, stdout='not json', stderr=''))
        result = run_avantes_probe_subprocess('C:\\x\\avaspecx64.dll', runner=runner)
        self.assertFalse(result['ok'])
        self.assertIn('无法解析', result['error'])

    def test_parses_payload(self):
        payload = {'error': None, 'devices': [{'serial_number': 'SN1'}]}
        runner = MagicMock(return_value=SimpleNamespace(returncode=0,
                                                        stdout=json.dumps(payload), stderr=''))
        result = run_avantes_probe_subprocess('C:\\x\\avaspecx64.dll', runner=runner)
        self.assertTrue(result['ok'])
        self.assertEqual(result['devices'][0]['serial_number'], 'SN1')

    def test_x86_routes_to_bridge_exe(self):
        seen = {}
        def runner(command, **kwargs):
            seen['command'] = command
            return SimpleNamespace(returncode=0, stdout=json.dumps({'devices': [], 'error': None}), stderr='')
        bridge_exe = ROOT / 'spectrometer_bridge' / 'SimLIBS.AvantesBridge.exe'
        result = run_avantes_probe_subprocess('C:\\x\\avaspec.dll', runner=runner, arch='x86',
                                             bridge_exe=str(bridge_exe))
        self.assertTrue(result['ok'])
        self.assertEqual(seen['command'][0], str(bridge_exe))
        self.assertEqual(seen['command'][1], '--probe')
        self.assertEqual(seen['command'][2], 'C:\\x\\avaspec.dll')

    def test_x86_missing_bridge_exe_returns_clear_error(self):
        result = run_avantes_probe_subprocess('C:\\x\\avaspec.dll', runner=MagicMock(),
                                             arch='x86', bridge_exe=r'C:\\nope\\SimLIBS.AvantesBridge.exe')
        self.assertFalse(result['ok'])
        self.assertIn('缺少 32 位 Avantes 桥接程序', result['error'])


class SubprocessLifecycleTests(unittest.TestCase):
    """加固回归：超时强杀防孤儿、并发探测串行互斥、cwd 对齐。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dll = Path(self._tmp.name) / 'avaspecx64.dll'
        self.dll.write_bytes(b'MZ')

    def test_timeout_forces_kill_no_orphan(self):
        class FakeProc:
            def __init__(self):
                self.killed = False
                self.waited = False
                self.returncode = -1
            def communicate(self, timeout=None):
                raise subprocess.TimeoutExpired(['x'], timeout)
            def kill(self):
                self.killed = True
            def wait(self, timeout=None):
                self.waited = True
                return 0
        fake = FakeProc()
        with patch.object(es.subprocess, 'Popen', return_value=fake):
            result = run_avantes_probe_subprocess(str(self.dll))
        self.assertFalse(result['ok'])
        self.assertIn('超时', result['error'])
        self.assertTrue(fake.killed, '超时必须强制 kill 子进程，避免孤儿驻留')
        self.assertTrue(fake.waited, 'kill 后必须 wait 回收')

    def test_default_runner_passes_cwd_and_close_fds(self):
        captured = {}
        class FakeProc:
            returncode = 0
            def communicate(self, timeout=None):
                return '{\"devices\":[],\"error\":null}', ''
            def wait(self, timeout=None):
                return 0
            def kill(self):
                pass
        def fake_popen(command, **kwargs):
            captured.update(kwargs)
            return FakeProc()
        with patch.object(es.subprocess, 'Popen', side_effect=fake_popen):
            result = run_avantes_probe_subprocess(str(self.dll))
        self.assertTrue(result['ok'])
        self.assertEqual(captured.get('cwd'), str(self.dll.parent))
        self.assertTrue(captured.get('close_fds'))
        self.assertEqual(captured.get('creationflags'), subprocess.CREATE_NO_WINDOW)

    def test_concurrent_probes_are_serialized(self):
        import threading as th
        guard = th.Lock()
        current = [0]
        max_active = [0]
        class FakeProc:
            def communicate(self, timeout=None):
                with guard:
                    current[0] += 1
                    max_active[0] = max(max_active[0], current[0])
                time.sleep(0.05)
                with guard:
                    current[0] -= 1
                return '{\"devices\":[],\"error\":null}', ''
            def wait(self, timeout=None):
                return 0
            def kill(self):
                pass
        def fake_popen(command, **kwargs):
            return FakeProc()
        with patch.object(es.subprocess, 'Popen', side_effect=fake_popen):
            threads = [th.Thread(target=lambda: run_avantes_probe_subprocess(str(self.dll))) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(max_active[0], 1, '并发探测必须串行，不得同时拉起多个桥接进程')

    def test_probe_lock_is_module_level_mutex(self):
        self.assertIsInstance(es._PROBE_LOCK, type(threading.Lock()))


class BridgeExeBinaryTests(unittest.TestCase):
    """真实 SimLIBS.AvantesBridge.exe 二进制：PE 架构、--ping、--probe 容错。"""

    def setUp(self):
        self.exe = ROOT / 'spectrometer_bridge' / 'SimLIBS.AvantesBridge.exe'

    def test_exe_exists_and_is_x86(self):
        self.assertTrue(self.exe.is_file(), f'桥接 EXE 缺失：{self.exe}')
        self.assertEqual(read_pe_machine(self.exe), 0x014C)

    def test_ping_returns_arch_json(self):
        completed = subprocess.run([str(self.exe), '--ping'], capture_output=True,
                                  text=True, encoding='utf-8', timeout=10,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(completed.returncode, 0)
        payload = json.loads(completed.stdout.strip())
        self.assertTrue(payload['pong'])
        self.assertEqual(payload['arch'], 'x86')

    def test_probe_missing_path_returns_valid_json(self):
        completed = subprocess.run([str(self.exe), '--probe', r'Z:\\no\\such\\avaspec.dll'],
                                  capture_output=True, text=True, encoding='utf-8', timeout=10,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertNotEqual(completed.returncode, 0)
        payload = json.loads(completed.stdout.strip())
        self.assertEqual(payload['devices'], [])
        self.assertIsNotNone(payload['error'])

    def test_invalid_dll_passes_loadlibrary_error(self):
        """真实调用桥接进程：无效 DLL 路径时非零退出码必须透传 LoadLibrary 失败详情。"""
        result = run_avantes_probe_subprocess(
            r'Z:\no\such\avaspec.dll', arch='x86', bridge_exe=str(self.exe))
        self.assertFalse(result['ok'])
        self.assertIn('LoadLibrary 失败', result['error'])


class ProbeStateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.x64 = Path(self._tmp.name) / 'avaspecx64.dll'
        self.x86 = Path(self._tmp.name) / 'avaspec.dll'
        make_pe_file(self.x64, 0x8664)
        make_pe_file(self.x86, 0x014C)

    def runner_returning(self, payload):
        return MagicMock(return_value=SimpleNamespace(returncode=0,
                                                     stdout=json.dumps(payload), stderr=''))

    def devices(self, status, serial='SN123'):
        return [{'serial_number': serial, 'user_friendly_name': 'AvaSpec-ULS2048',
                 'status_code': status, 'status_name': 'S', 'status_label': 'L',
                 'interface': 'usb', 'available': status in (1, 2, 4, 5),
                 'in_use_by_other': status in (3, 6, 7)}]

    def test_configured_missing_is_error(self):
        evidence = probe_avantes_spectrometer(
            config={'dll_path': str(Path(self._tmp.name) / 'missing.dll')}, runner=MagicMock())
        self.assertEqual(evidence['state'], 'error')
        self.assertFalse(evidence['ready'])
        self.assertFalse(evidence['dll_found'])
        self.assertTrue(evidence['configured'])

    def test_x86_available_is_ok_via_bridge(self):
        runner = self.runner_returning({'error': None, 'devices': self.devices(1)})
        evidence = probe_avantes_spectrometer(config={'dll_path': str(self.x86)}, runner=runner)
        self.assertEqual(evidence['state'], 'ok')
        self.assertTrue(evidence['ready'])
        self.assertTrue(any('x86 32-bit' in line for line in evidence['evidence']))

    def test_x86_in_use_by_other_is_warning(self):
        runner = self.runner_returning({'error': None, 'devices': self.devices(3)})
        evidence = probe_avantes_spectrometer(config={'dll_path': str(self.x86)}, runner=runner)
        self.assertEqual(evidence['state'], 'warning')
        self.assertIn('被其他程序占用', evidence['summary'])

    def test_x86_zero_devices_is_error(self):
        runner = self.runner_returning({'error': None, 'devices': []})
        evidence = probe_avantes_spectrometer(config={'dll_path': str(self.x86)}, runner=runner)
        self.assertEqual(evidence['state'], 'error')

    def test_x86_bridge_missing_is_error(self):
        evidence = probe_avantes_spectrometer(config={'dll_path': str(self.x86)}, runner=MagicMock(),
                                              bridge_exe=r'C:\\nope\\SimLIBS.AvantesBridge.exe')
        self.assertEqual(evidence['state'], 'error')
        self.assertIn('缺少 32 位 Avantes 桥接程序', evidence['summary'])

    def test_not_found_is_error(self):
        with patch.object(es, 'COMMON_DLL_DIRS', []):
            evidence = probe_avantes_spectrometer(config={'dll_path': None}, runner=MagicMock())
        self.assertEqual(evidence['state'], 'error')
        self.assertFalse(evidence['dll_found'])
        self.assertIn('未检测到 Avantes 驱动', evidence['summary'])

    def test_probe_failure_is_error_with_dll_found(self):
        runner = MagicMock(side_effect=subprocess.TimeoutExpired(['x'], 8))
        evidence = probe_avantes_spectrometer(config={'dll_path': str(self.x64)}, runner=runner)
        self.assertEqual(evidence['state'], 'error')
        self.assertTrue(evidence['dll_found'])
        self.assertFalse(evidence['ready'])

    def test_zero_devices_is_error(self):
        runner = self.runner_returning({'error': None, 'devices': []})
        evidence = probe_avantes_spectrometer(config={'dll_path': str(self.x64)}, runner=runner)
        self.assertEqual(evidence['state'], 'error')
        self.assertIn('未检测到已连接', evidence['summary'])

    def test_usb_available_is_ok(self):
        runner = self.runner_returning({'error': None, 'devices': self.devices(1)})
        evidence = probe_avantes_spectrometer(config={'dll_path': str(self.x64)}, runner=runner)
        self.assertEqual(evidence['state'], 'ok')
        self.assertTrue(evidence['ready'])
        self.assertIn('SN123', evidence['summary'])

    def test_eth_available_is_ok(self):
        device = self.devices(4)
        device[0]['interface'] = 'eth'
        runner = self.runner_returning({'error': None, 'devices': device})
        evidence = probe_avantes_spectrometer(config={'dll_path': str(self.x64)}, runner=runner)
        self.assertEqual(evidence['state'], 'ok')

    def test_in_use_by_other_is_warning(self):
        runner = self.runner_returning({'error': None, 'devices': self.devices(3)})
        evidence = probe_avantes_spectrometer(config={'dll_path': str(self.x64)}, runner=runner)
        self.assertEqual(evidence['state'], 'warning')
        self.assertFalse(evidence['ready'])
        self.assertIn('被其他程序占用', evidence['summary'])


class ConfigRouteTests(unittest.TestCase):
    def setUp(self):
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'spectrometer-config-test-token'
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.config = SpectrometerConfig(data_dir=self._tmp.name)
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
        spec = importlib.util.spec_from_file_location('spectrometer_route_server', ROOT / 'web' / 'server.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.module.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self._config_patch = patch.object(self.module, 'SPECTROMETER_CONFIG', self.config)
        self._config_patch.start()
        self.addCleanup(self._config_patch.stop)

    def request(self, method, path, payload=None):
        data = json.dumps(payload).encode('utf-8') if payload is not None else None
        request = Request(self.url + path, data=data, method=method,
                          headers={'X-SimLIBS-Token': 'spectrometer-config-test-token'})
        with urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode('utf-8'))

    def test_get_config(self):
        status, body = self.request('GET', '/api/experiment/spectrometer/config')
        self.assertEqual(status, 200)
        self.assertEqual(body, {'dll_path': None})

    def test_post_config_sets_and_returns(self):
        status, body = self.request('POST', '/api/experiment/spectrometer/config',
                                    {'dll_path': str(Path(self._tmp.name) / 'd.dll')})
        self.assertEqual(status, 200)
        self.assertEqual(body, {'dll_path': str(Path(self._tmp.name) / 'd.dll')})
        status, body = self.request('GET', '/api/experiment/spectrometer/config')
        self.assertEqual(body['dll_path'], str(Path(self._tmp.name) / 'd.dll'))

    def test_post_config_clears_with_empty_string(self):
        status, _ = self.request('POST', '/api/experiment/spectrometer/config', {'dll_path': '  '})
        self.assertEqual(status, 200)
        status, body = self.request('GET', '/api/experiment/spectrometer/config')
        self.assertEqual(body, {'dll_path': None})

    def test_post_config_rejects_non_string(self):
        request = Request(self.url + '/api/experiment/spectrometer/config',
                          data=json.dumps({'dll_path': 123}).encode('utf-8'), method='POST',
                          headers={'X-SimLIBS-Token': 'spectrometer-config-test-token'})
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 400)

    def test_missing_token_returns_401(self):
        request = Request(self.url + '/api/experiment/spectrometer/config')
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 401)

    def test_missing_token_returns_401(self):
        request = Request(self.url + '/api/experiment/spectrometer/config')
        try:
            with self.assertRaises(Exception):
                with urlopen(request, timeout=10):
                    pass
        except Exception:
            raise


class _FakeBrowserStore:
    def __init__(self):
        self.ingested = []

    def ingest_bytes(self, filename, csv_bytes):
        self.ingested.append((filename, bytes(csv_bytes)))
        return {'file': filename, 'size': len(csv_bytes)}


class SpectrometerAcquireHttpTests(unittest.TestCase):
    """光谱采集 HTTP 路由：status/connect/dark/measure/stop/send-to-browser/stream。"""

    def setUp(self):
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'spectrometer-acquire-test-token'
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
        spec = importlib.util.spec_from_file_location('spectrometer_acquire_server', ROOT / 'web' / 'server.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.client = MockSpectrometerClient(num_pixels=16)
        self.mgr = SpectrometerManager(client_factory=lambda: self.client)
        self._mgr_patch = patch.object(self.module, 'SPECTROMETER_MANAGER', self.mgr)
        self._mgr_patch.start()
        self.addCleanup(self._mgr_patch.stop)
        self.store = _FakeBrowserStore()
        self._store_patch = patch.object(self.module, 'SPECTRUM_BROWSER', self.store)
        self._store_patch.start()
        self.addCleanup(self._store_patch.stop)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.module.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def request(self, method, path, payload=None):
        data = json.dumps(payload).encode('utf-8') if payload is not None else None
        request = Request(self.url + path, data=data, method=method,
                          headers={'X-SimLIBS-Token': 'spectrometer-acquire-test-token'})
        with urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode('utf-8'))

    def test_status_and_connect(self):
        status, body = self.request('GET', '/api/experiment/spectrometer/status')
        self.assertEqual(status, 200)
        self.assertFalse(body['connected'])
        status, body = self.request('POST', '/api/experiment/spectrometer/connect', {})
        self.assertEqual(status, 200)
        self.assertTrue(body['connected'])
        self.assertEqual(body['num_pixels'], 16)
        status, body = self.request('GET', '/api/experiment/spectrometer/status')
        self.assertTrue(body['connected'])

    def test_dark_then_single_measure_and_send_to_browser(self):
        status, body = self.request('POST', '/api/experiment/spectrometer/dark',
                                    {'integration_time_ms': 2, 'averages': 1})
        self.assertEqual(status, 200)
        self.assertTrue(body['has_dark'])
        status, body = self.request('POST', '/api/experiment/spectrometer/measure', {
            'mode': 'single', 'integration_time_ms': 1, 'subtract_dark': True,
        })
        self.assertEqual(status, 200)
        for _ in range(200):
            if not self.mgr.acquiring:
                break
            time.sleep(0.02)
        status, body = self.request('GET', '/api/experiment/spectrometer/status')
        self.assertEqual(body['frames_acquired'], 1)
        self.assertEqual(len(body['intensities']), 16)
        status, body = self.request('POST', '/api/experiment/spectrometer/send-to-browser',
                                    {'name': 'spec-http.csv'})
        self.assertEqual(status, 200)
        self.assertEqual(body['file'], 'spec-http.csv')
        self.assertEqual(len(self.store.ingested), 1)

    def test_send_all_continuous_frames_to_browser(self):
        from simlibs_ui.spectrum_browser import BrowserStore

        frames = [[index + pixel * 0.123456789012345 for pixel in range(16)]
                  for index in range(17)]
        self.client = _ScriptedClient(frames=frames, num_pixels=16)
        self.addCleanup(self.mgr.stop)
        store = BrowserStore()
        self.mgr.start_measure(mode='continuous', interval_ms=0)
        deadline = time.monotonic() + 5
        while self.mgr.status()['frames_acquired'] < len(frames) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.mgr.stop()['frames_acquired'], len(frames))

        with patch.object(self.module, 'SPECTRUM_BROWSER', store):
            status, body = self.request('POST', '/api/experiment/spectrometer/send-to-browser',
                                        {'name': 'spec-batch.csv', 'all_frames': True})

        self.assertEqual(status, 200)
        self.assertEqual(body['file'], 'spec-batch.csv')
        self.assertEqual(body.get('frame_count'), len(frames))
        documents = body['documents']
        self.assertEqual([len(doc['selection']['ys']) for doc in documents], [16, 1])
        self.assertEqual(len(store.documents), 2)
        curves = []
        for doc in documents:
            table = doc['info']['tables'][0]
            self.assertEqual(table['columns'][0], 'Wavelength (nm)')
            self.assertEqual(len(table['columns']), 1 + len(doc['selection']['ys']))
            self.assertEqual(doc['measurement']['xs'], self.client.wavelengths)
            curves.extend(doc['measurement']['curves'])
        self.assertEqual([curve['label'].split(': ', 1)[-1] for curve in curves],
                         [f'Frame {index} (counts)' for index in range(1, len(frames) + 1)])
        self.assertEqual([curve['ys'] for curve in curves], frames)

        saved_docs = list(store.documents)
        cache_limit = sum(doc['_cache_bytes'] for _, doc in store.documents.values()) - 1
        with patch.object(self.module, 'SPECTRUM_BROWSER', store):
            with patch('simlibs_ui.spectrum_browser.MAX_CACHE', cache_limit):
                with self.assertRaises(HTTPError) as ctx:
                    self.request('POST', '/api/experiment/spectrometer/send-to-browser',
                                 {'name': 'spec-batch.csv', 'all_frames': True})
        self.assertEqual(ctx.exception.code, 400)
        with ctx.exception as error:
            failure = json.loads(error.read().decode('utf-8'))
        self.assertIn('超过光谱浏览缓存容量', failure['error'])
        self.assertEqual(list(store.documents), saved_docs)
        self.assertEqual(self.mgr.preview_frames()['total'], len(frames))

    def test_measure_validation_returns_400(self):
        request = Request(self.url + '/api/experiment/spectrometer/measure',
                          data=json.dumps({'mode': 'bogus'}).encode('utf-8'), method='POST',
                          headers={'X-SimLIBS-Token': 'spectrometer-acquire-test-token'})
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 400)

    def test_sse_stream_first_frame(self):
        import http.client
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        conn.request('GET', '/api/experiment/spectrometer/stream',
                     headers={'X-SimLIBS-Token': 'spectrometer-acquire-test-token'})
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
        self.assertIn(b'"connected"', buf)
        conn.close()

    def test_disconnect_and_stop_return_full_status(self):
        status, body = self.request('POST', '/api/experiment/spectrometer/connect', {})
        self.assertEqual(status, 200)
        self.assertTrue(body['connected'])
        status, body = self.request('POST', '/api/experiment/spectrometer/disconnect', {})
        self.assertEqual(status, 200)
        self.assertIsInstance(body, dict)
        self.assertFalse(body['connected'])
        self.assertIn('num_pixels', body)
        status, body = self.request('POST', '/api/experiment/spectrometer/stop', {})
        self.assertEqual(status, 200)
        self.assertIsInstance(body, dict)


    def test_stop_with_older_run_id_keeps_current_run(self):
        status, body = self.request('POST', '/api/experiment/spectrometer/connect', {})
        self.assertEqual(status, 200)
        status, body = self.request('POST', '/api/experiment/spectrometer/measure',
                                    {'mode': 'continuous', 'interval_ms': 20})
        self.assertEqual(status, 200)
        run_id = body['run_id']
        self.assertTrue(body['acquiring'])
        # an older stop must not hit the newer owner
        status, body = self.request('POST', '/api/experiment/spectrometer/stop',
                                    {'run_id': 'run-older'})
        self.assertEqual(status, 200)
        self.assertTrue(body['acquiring'])
        self.assertEqual(body['run_id'], run_id)
        status, body = self.request('GET', '/api/experiment/spectrometer/status')
        self.assertTrue(body['acquiring'])
        # no-ID legacy stop still stops the current run
        status, body = self.request('POST', '/api/experiment/spectrometer/stop', {})
        self.assertEqual(status, 200)
        self.assertFalse(body['acquiring'])

    def test_stop_forwards_run_id_and_no_id_legacy(self):
        status, body = self.request('POST', '/api/experiment/spectrometer/connect', {})
        status, body = self.request('POST', '/api/experiment/spectrometer/measure',
                                    {'mode': 'single'})
        run_id = body['run_id']
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.mgr.acquiring:
            time.sleep(0.02)
        status, body = self.request('POST', '/api/experiment/spectrometer/measure',
                                    {'mode': 'single'})
        second_run = body['run_id']
        self.assertNotEqual(second_run, run_id)
        # forward the current run_id: stops exactly this run
        status, body = self.request('POST', '/api/experiment/spectrometer/stop',
                                    {'run_id': second_run})
        self.assertEqual(status, 200)
        self.assertFalse(body['acquiring'])
        self.assertIsNone(body['stop_error'])
        # legacy stop without run_id on an idle manager is a no-op full status
        status, body = self.request('POST', '/api/experiment/spectrometer/stop', {})
        self.assertEqual(status, 200)
        self.assertIsInstance(body, dict)

    def test_stop_rejects_non_string_run_id(self):
        status, body = self.request('POST', '/api/experiment/spectrometer/connect', {})
        request = Request(self.url + '/api/experiment/spectrometer/stop',
                          data=json.dumps({'run_id': 5}).encode('utf-8'), method='POST',
                          headers={'X-SimLIBS-Token': 'spectrometer-acquire-test-token'})
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 400)


    def test_preview_frames_route_returns_json(self):
        dark_frame = [100.0] * 16
        frames = [[float(pixel) for pixel in range(16)] for _ in range(3)]
        self.client = _ScriptedClient(frames=[dark_frame] + frames, num_pixels=16)
        self.addCleanup(self.mgr.stop)
        self.mgr.capture_dark()
        self.mgr.start_measure(mode='continuous', interval_ms=0)
        deadline = time.monotonic() + 5
        while self.mgr.status()['frames_acquired'] < len(frames) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.mgr.stop()
        status, body = self.request('GET', '/api/experiment/spectrometer/preview-frames')
        self.assertEqual(status, 200)
        self.assertEqual(body['total'], len(frames))
        for frame in body['frames']:
            self.assertIsInstance(frame['intensities'], list)
            self.assertIn('index', frame)
            self.assertIn('acquired_at', frame)
            self.assertIn('timestamp_label', frame)

class _ScriptedClient(MockSpectrometerClient):
    """可控帧序列的 Mock 客户端（饱和/自定义计数）。"""

    def __init__(self, frames=None, **kwargs):
        super().__init__(**kwargs)
        self._script = list(frames or [])
        self.calls = []

    def start_scan(self, **kwargs):
        self.calls.append(('start_scan', kwargs))
        return super().start_scan(**kwargs)

    def stop_scan(self):
        self.calls.append(('stop_scan',))
        return {'stopped': True}

    def capture_dark(self, **kwargs):
        self.calls.append(('capture_dark', kwargs))
        if self._script:
            dark = self._script.pop(0)
        else:
            dark = [50.0] * len(self.wavelengths)
        return {'dark': True, 'intensities': dark}

    def poll_scan(self):
        self.calls.append(('poll_scan',))
        if not self._script:
            return {'ready': False}
        frame = self._script.pop(0)
        return {'ready': True, 'intensities': frame, 'timestamp_label': len(self.calls)}


class BridgeSessionProtocolTests(unittest.TestCase):
    """桥接 EXE --ping / --session 协议回归（meas_config_bytes==41）。"""

    EXE = ROOT / 'spectrometer_bridge' / 'SimLIBS.AvantesBridge.exe'

    def test_exe_ping_meas_config_41(self):
        out = subprocess.run([str(self.EXE), '--ping'], capture_output=True, timeout=10)
        self.assertEqual(out.returncode, 0)
        payload = json.loads(out.stdout.decode('utf-8'))
        self.assertTrue(payload['pong'])
        self.assertEqual(payload['arch'], 'x86')
        self.assertEqual(payload['meas_config_bytes'], 41)

    def _session_exe(self, dll):
        proc = subprocess.Popen(
            [str(self.EXE), '--session', str(dll)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding='utf-8', bufsize=1)
        return proc

    def test_session_ping_meas_config_41(self):
        proc = self._session_exe(ROOT / 'missing.dll')
        try:
            proc.stdin.write(json.dumps({'id': 's1', 'cmd': 'ping'}) + '\n')
            proc.stdin.flush()
            line = proc.stdout.readline()
            payload = json.loads(line)
            self.assertEqual(payload['id'], 's1')
            self.assertTrue(payload['ok'])
            self.assertEqual(payload['data']['meas_config_bytes'], 41)
        finally:
            proc.stdin.close()
            proc.wait(timeout=5)

    def test_session_stop_scan_unconnected(self):
        proc = self._session_exe(ROOT / 'missing.dll')
        try:
            proc.stdin.write(json.dumps({'id': 's2', 'cmd': 'stop_scan'}) + '\n')
            proc.stdin.flush()
            payload = json.loads(proc.stdout.readline())
            self.assertTrue(payload['ok'])
            self.assertTrue(payload['data']['stopped'])
        finally:
            proc.stdin.close()
            proc.wait(timeout=5)

    def test_session_unknown_command(self):
        proc = self._session_exe(ROOT / 'missing.dll')
        try:
            proc.stdin.write(json.dumps({'id': 's3', 'cmd': 'nope'}) + '\n')
            proc.stdin.flush()
            payload = json.loads(proc.stdout.readline())
            self.assertFalse(payload['ok'])
            self.assertIn('未知命令', payload['error'])
        finally:
            proc.stdin.close()
            proc.wait(timeout=5)


class _FakeBrowserStore:
    """模拟 BrowserStore.ingest_bytes（记录字节与文件名）。"""

    def __init__(self):
        self.ingested = []

    def ingest_bytes(self, filename, csv_bytes):
        self.ingested.append((filename, bytes(csv_bytes)))
        return {'file': filename, 'size': len(csv_bytes)}


class SpectrometerManagerTests(unittest.TestCase):
    """SpectrometerManager mock 全流程：暗谱/单次/饱和/时序/stop/SSE/浏览器。"""

    def _manager(self, client=None):
        mgr = SpectrometerManager(client_factory=lambda: client or MockSpectrometerClient())
        mgr._client = client or MockSpectrometerClient()
        return mgr

    def test_capture_dark_and_single_frame_subtraction(self):
        dark_frame = [100.0] * 32
        signal_frame = [50.0] * 32
        signal_frame[16] = 250.0
        client = _ScriptedClient(frames=[dark_frame, signal_frame], num_pixels=32)
        mgr = SpectrometerManager(client_factory=lambda: client)
        st = mgr.capture_dark()
        self.assertTrue(st['has_dark'])
        self.assertIsNotNone(st['dark_captured_at'])
        st = mgr.start_measure(mode='single', subtract_dark=True)
        for _ in range(200):
            if not mgr.acquiring:
                break
            time.sleep(0.02)
        st = mgr.status()
        self.assertFalse(st['acquiring'])
        self.assertEqual(st['frames_acquired'], 1)
        self.assertEqual(len(st['intensities']), 32)
        # 扣暗背景：250 - 100 = 150
        self.assertAlmostEqual(st['peak_intensity'], 150.0)
        self.assertAlmostEqual(st['peak_wavelength_nm'],
                               200.0 + (1100.0 - 200.0) * 16 / 31)
        self.assertFalse(st['saturated'])


    def test_continuous_gets_multiple_frames_and_restart(self):
        client = MockSpectrometerClient(num_pixels=32)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.start_measure(mode='continuous', integration_time_ms=1, interval_ms=10)
        deadline = time.time() + 5
        while time.time() < deadline and mgr.frames_acquired < 3:
            time.sleep(0.02)
        # 条件 stop：run_id 不匹配时不动当前 run
        cur = mgr.status()['run_id']
        mgr.stop(run_id='run-old')
        self.assertTrue(mgr.status()['acquiring'])
        mgr.stop(run_id=cur)
        self.assertFalse(mgr.status()['acquiring'])
        st = mgr.status()
        self.assertGreaterEqual(st['frames_acquired'], 2)
        self.assertIsNotNone(mgr.read_latest())
        # 停止后可重新启动
        mgr.start_measure(mode='continuous', integration_time_ms=1, interval_ms=10)
        deadline = time.time() + 5
        while time.time() < deadline and mgr.frames_acquired < 6:
            time.sleep(0.02)
        mgr.stop()
        self.assertGreaterEqual(mgr.frames_acquired, 5)
        self.assertIsNotNone(mgr.read_latest())
    def test_saturation_detection(self):
        frame = [100.0] * 64
        frame[10] = 70000.0
        client = _ScriptedClient(frames=[frame])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.start_measure(mode='single')
        for _ in range(200):
            if not mgr.acquiring:
                break
            time.sleep(0.02)
        st = mgr.status()
        self.assertTrue(st['saturated'])
        self.assertAlmostEqual(st['peak_intensity'], 70000.0)

    def test_time_series_frame_count_and_stop_interrupt(self):
        frames = [[float(i) * 10 + 50.0] * 8 for i in range(1, 6)]
        client = _ScriptedClient(frames=frames)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.start_measure(mode='time-series', frame_count=3, interval_ms=10)
        for _ in range(300):
            if mgr.status()['frames_acquired'] >= 3:
                break
            time.sleep(0.02)
        st = mgr.status()
        self.assertEqual(st['frames_acquired'], 3)
        self.assertFalse(st['acquiring'])

        client2 = _ScriptedClient(frames=[[900.0] * 8 for _ in range(50)])
        mgr2 = SpectrometerManager(client_factory=lambda: client2)
        mgr2.start_measure(mode='continuous', interval_ms=30)
        time.sleep(0.15)
        self.assertTrue(mgr2.acquiring)
        mgr2.stop()
        st = mgr2.status()
        self.assertFalse(st['acquiring'])
        self.assertGreaterEqual(st['frames_acquired'], 1)
        self.assertEqual(client2.calls[0][0], 'start_scan')
        self.assertIn('stop_scan', [c[0] for c in client2.calls])

    def test_start_measure_validation(self):
        mgr = self._manager()
        with self.assertRaises(SpectrometerError):
            mgr.start_measure(mode='bogus')
        with self.assertRaises(SpectrometerError):
            mgr.start_measure(integration_time_ms=0)
        with self.assertRaises(SpectrometerError):
            mgr.start_measure(averages=0)
        with self.assertRaises(SpectrometerError):
            mgr.start_measure(delay_us=-1)
        with self.assertRaises(SpectrometerError):
            mgr.start_measure(frame_count=0)
        with self.assertRaises(SpectrometerError):
            mgr.start_measure(interval_ms=-5)

    def test_send_to_browser_ingests_csv(self):
        client = MockSpectrometerClient(num_pixels=16)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.start_measure(mode='single')
        for _ in range(200):
            if not mgr.acquiring:
                break
            time.sleep(0.02)
        store = _FakeBrowserStore()
        result = mgr.send_to_browser(store, name='spec-test.csv')
        self.assertEqual(result['file'], 'spec-test.csv')
        self.assertEqual(len(store.ingested), 1)
        filename, csv_bytes = store.ingested[0]
        text = csv_bytes.decode('utf-8')
        self.assertIn('Wavelength (nm),Intensity (counts)', text)
        self.assertEqual(len(text.strip().splitlines()), 17)

    def test_send_to_browser_requires_data(self):
        mgr = self._manager()
        with self.assertRaises(SpectrometerError):
            mgr.send_to_browser(_FakeBrowserStore())

    def test_sse_broadcast_and_shutdown_sentinel(self):
        client = MockSpectrometerClient(num_pixels=8)
        mgr = SpectrometerManager(client_factory=lambda: client)
        q = mgr.subscribe()
        mgr.capture_dark()
        for _ in range(100):
            if q.qsize() > 0:
                break
            time.sleep(0.02)
        first = q.get(timeout=2)
        self.assertIn('connected', first)
        mgr.shutdown()
        sentinel = None
        for _ in range(10):
            item = q.get(timeout=2)
            if item is SPECTROMETER_CLOSE_SENTINEL:
                sentinel = item
                break
        self.assertIs(sentinel, SPECTROMETER_CLOSE_SENTINEL)
        mgr.unsubscribe(q)

    def test_probe_avantes_with_active_session_no_self_occupy(self):
        client = MockSpectrometerClient(serial_number='ACTIVE-SESSION-01')
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        self.assertTrue(mgr.is_connected())

        def _no_subprocess(*a, **k):
            raise AssertionError('不应拉起子进程')

        with patch.object(es, 'SPECTROMETER_MANAGER', mgr):
            result = probe_avantes_spectrometer(
                config={'dll_path': str(ROOT / 'spectrometer_bridge' / 'SimLIBS.AvantesBridge.exe')},
                runner=_no_subprocess,
            )
        self.assertEqual(result['state'], 'ok')
        self.assertTrue(result['ready'])
        self.assertEqual(result['devices'][0]['serial_number'], 'ACTIVE-SESSION-01')
        mgr.shutdown()


if __name__ == '__main__':
    unittest.main()


class _LifecycleClient:
    """可控生命周期客户端：记录调用、按脚本返回帧、可注入 SDK 失败。"""

    def __init__(self, frames=None, fail_start=False):
        self.frames = list(frames or [])
        self.fail_start = fail_start
        self.calls = []
        self.connected = False

    def connect(self, serial_number=None):
        self.connected = True
        return {'serial_number': 'LIFE-1', 'user_friendly_name': 'n', 'num_pixels': 4,
                'wavelengths': [200.0, 300.0, 400.0, 500.0]}

    def start_scan(self, **kwargs):
        self.calls.append(('start_scan', kwargs))
        if self.fail_start:
            raise SpectrometerError('SDK start_scan 失败')
        return {'armed': True, 'applied_settings': {
            'integration_time_ms': kwargs['integration_time_ms'],
            'averages': kwargs['averages'],
            'trigger_mode': kwargs['trigger_mode'],
            'trigger_edge': kwargs['trigger_edge'],
            'delay_us': kwargs['delay_us'],
            'delay_ticks': 48,
        }}

    def poll_scan(self):
        self.calls.append(('poll_scan',))
        if self.frames:
            return {'ready': True, 'intensities': self.frames.pop(0)}
        return {'ready': False}

    def stop_scan(self):
        self.calls.append(('stop_scan',))
        return {'stopped': True}

    def capture_dark(self, **kwargs):
        return {'dark': True, 'intensities': [10.0, 20.0, 30.0, 40.0]}

    def read_latest(self):
        return {'ready': False}

    def disconnect(self):
        return {'disconnected': True}

    def close(self):
        pass

    def is_alive(self):
        return self.connected


class _BadFrameClient(_LifecycleClient):
    def poll_scan(self):
        self.calls.append(('poll_scan',))
        return {'ready': True, 'intensities': []}


class _SlowStartClient(_LifecycleClient):
    def start_scan(self, **kwargs):
        time.sleep(0.3)
        return super().start_scan(**kwargs)


class _AppliedOnlyClient(_LifecycleClient):
    def start_scan(self, **kwargs):
        self.calls.append(('start_scan', kwargs))
        # SDK 应答与提交值不同：applied_settings 只能来自应答
        return {'armed': True, 'applied_settings': {
            'integration_time_ms': 9.0, 'averages': 4, 'trigger_mode': 'hardware',
            'trigger_edge': 'falling', 'delay_us': 2.0, 'delay_ticks': 96,
        }}


class AcquisitionLifecycleTests(unittest.TestCase):
    """采集生命周期：唯一 worker、拒绝重叠、stop 后重启、超时/失败、LIBS 帧数、预览分页。"""

    def _wait_idle(self, mgr, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline and mgr.acquiring:
            time.sleep(0.02)
        return not mgr.acquiring

    def test_frame_timing_tracks_adjacent_labels_wrap_missing_and_run_reset(self):
        client = MockSpectrometerClient()
        labels = iter([0xfffffffe, 3, None, 4, 50])
        client.poll_scan = lambda: {'ready': True, 'intensities': [10.0],
                                    'timestamp_label': next(labels)}
        mgr = SpectrometerManager(client_factory=lambda: client)
        self.addCleanup(mgr.shutdown)
        mgr.connect()
        snapshots = []
        with patch.object(mgr, '_broadcast', side_effect=lambda: snapshots.append(mgr.status())):
            mgr.start_measure(mode='libs', frame_count=4, interval_ms=0)
            self.assertTrue(self._wait_idle(mgr))
            by_frame = {s['frames_acquired']: s for s in snapshots if s['frames_acquired']}
            for i, (label, delta) in enumerate([(0xfffffffe, None), (3, 0.05),
                                                 (None, None), (4, None)], 1):
                self.assertEqual(by_frame[i]['last_timestamp_label'], label)
                self.assertEqual(by_frame[i]['timestamp_delta_ms'], delta)
                self.assertGreaterEqual(by_frame[i]['last_frame_elapsed_ms'], 0)
            mgr.start_measure(mode='single')
            self.assertTrue(self._wait_idle(mgr))
            self.assertEqual(mgr.status()['last_timestamp_label'], 50)
            self.assertIsNone(mgr.status()['timestamp_delta_ms'])

    def test_timing_script_mock(self):
        result = subprocess.run([sys.executable, str(ROOT / 'scripts' / 'verify_avantes_timing.py'),
                                 '--mock', '--hardware-trigger'], timeout=30, capture_output=True,
                                encoding='utf-8', env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS（模拟', result.stdout)
        self.assertIn('24000000', result.stdout)
        self.assertIn('外触发', result.stdout)

    def test_double_start_rejected_with_single_worker(self):
        client = _SlowStartClient(frames=[[1.0, 2.0, 3.0, 4.0]])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='single')
        self.assertTrue(mgr.acquiring)
        with self.assertRaises(SpectrometerError):
            mgr.start_measure(mode='single')
        self.assertTrue(self._wait_idle(mgr))
        start_calls = [c for c in client.calls if c[0] == 'start_scan']
        self.assertEqual(len(start_calls), 1, '第二次启动必须在创建线程前拒绝，不得二次武装')

    def test_start_during_arming_rejected(self):
        client = _SlowStartClient(frames=[[1.0, 2.0, 3.0, 4.0]])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        started = mgr.start_measure(mode='single')
        self.assertIsNotNone(started['run_id'])
        with self.assertRaises(SpectrometerError):
            mgr.start_measure(mode='single')
        self.assertTrue(mgr.wait_armed(timeout=3))
        self.assertTrue(self._wait_idle(mgr))

    def test_stop_then_restart_uses_new_params(self):
        client = _LifecycleClient(frames=[[float(i)] * 4 for i in range(1, 11)])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='time-series', integration_time_ms=2, averages=3,
                          frame_count=2, interval_ms=10)
        self.assertTrue(self._wait_idle(mgr))
        first_run = mgr.status()['run_id']
        mgr.start_measure(mode='time-series', integration_time_ms=5, averages=7,
                          frame_count=2, interval_ms=10)
        self.assertNotEqual(mgr.status()['run_id'], first_run)
        last_start = [c for c in client.calls if c[0] == 'start_scan'][-1]
        self.assertEqual(last_start[1]['integration_time_ms'], 5)
        self.assertEqual(last_start[1]['averages'], 7)
        self.assertEqual(last_start[1]['trigger_mode'], 'software')
        self.assertEqual(last_start[1]['trigger_edge'], 'rising')
        self.assertEqual(last_start[1]['delay_us'], 1.0)
        self.assertTrue(self._wait_idle(mgr))
        st = mgr.status()
        self.assertFalse(st['acquiring'])
        self.assertEqual(st['applied_settings']['integration_time_ms'], 5)
        self.assertEqual(st['applied_settings']['averages'], 7)

    def test_completed_run_disarms_scan_and_restart_is_clean(self):
        for manual_stop in (False, True):
            with self.subTest(manual_stop=manual_stop):
                stop_entered = threading.Event()
                release_stop = threading.Event()

                class _BlockingStopClient(_LifecycleClient):
                    def stop_scan(self):
                        stop_entered.set()
                        release_stop.wait(timeout=5)
                        return super().stop_scan()

                client = _BlockingStopClient(frames=[[1.0, 2.0, 3.0, 4.0]])
                mgr = SpectrometerManager(client_factory=lambda: client)
                mgr.connect()
                subscription = mgr.subscribe()
                first_run = mgr.start_measure(mode='single')['run_id']
                try:
                    self.assertTrue(stop_entered.wait(timeout=2))
                    if manual_stop:
                        with patch.object(es, 'SPECTROMETER_RUN_CLEANUP_TIMEOUT_S', 0.01):
                            status = mgr.stop(run_id=first_run)
                        self.assertEqual(status['phase'], 'stopping')
                    status = mgr.status()
                    self.assertTrue(status['acquiring'])
                    self.assertNotEqual(status['phase'], 'idle')
                    with self.assertRaises(SpectrometerError):
                        mgr.start_measure(mode='single')
                finally:
                    release_stop.set()

                while True:
                    finished = subscription.get(timeout=2)
                    self.assertIsNotNone(finished)
                    if not finished['acquiring']:
                        break
                self.assertEqual(finished['phase'], 'idle')
                self.assertEqual(finished['run_id'], first_run)
                self.assertEqual(finished['frames_acquired'], 1)
                self.assertIn(('stop_scan',), client.calls)
                client.frames = [[5.0, 6.0, 7.0, 8.0]]
                second_run = mgr.start_measure(mode='single')['run_id']
                self.assertNotEqual(second_run, first_run)
                self.assertTrue(self._wait_idle(mgr))
                self.assertEqual(mgr.status()['frames_acquired'], 1)

    def test_no_frame_timeout_actionable_and_restart(self):
        client = _LifecycleClient(frames=[])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        with patch.object(es, 'SPECTROMETER_NO_DATA_TIMEOUT_S', 0.4):
            mgr.start_measure(mode='continuous', frame_count=5, interval_ms=10)
            self.assertTrue(self._wait_idle(mgr, timeout=3))
        st = mgr.status()
        self.assertEqual(st['phase'], 'error')
        self.assertIn('超时', st['last_error'])
        self.assertEqual(st['frames_acquired'], 0)
        client.frames = [[9.0, 9.0, 9.0, 9.0]]
        mgr.start_measure(mode='single', frame_count=1)
        self.assertTrue(self._wait_idle(mgr))
        self.assertEqual(mgr.status()['frames_acquired'], 1)

    def test_sdk_failure_records_error_and_allows_restart(self):
        client = _LifecycleClient(fail_start=True)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='single')
        self.assertFalse(mgr.wait_armed(timeout=2))
        self.assertTrue(self._wait_idle(mgr))
        st = mgr.status()
        self.assertEqual(st['phase'], 'error')
        self.assertIn('SDK start_scan', st['last_error'])
        self.assertEqual(st['frames_acquired'], 0)
        client.fail_start = False
        client.frames = [[1.0, 2.0, 3.0, 4.0]]
        mgr.start_measure(mode='single')
        self.assertTrue(mgr.wait_armed(timeout=2))
        self.assertTrue(self._wait_idle(mgr))
        self.assertEqual(mgr.status()['frames_acquired'], 1)

    def test_applied_settings_from_sdk_receipt_only(self):
        client = _AppliedOnlyClient(frames=[[1.0, 2.0, 3.0, 4.0]])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='single', integration_time_ms=2, averages=3,
                          trigger_mode='software', trigger_edge='rising', delay_us=1.0)
        self.assertTrue(self._wait_idle(mgr))
        st = mgr.status()
        self.assertEqual(st['applied_settings']['integration_time_ms'], 9.0)
        self.assertEqual(st['applied_settings']['averages'], 4)
        self.assertEqual(st['applied_settings']['trigger_mode'], 'hardware')
        self.assertEqual(st['applied_settings']['trigger_edge'], 'falling')
        self.assertEqual(st['applied_settings']['delay_ticks'], 96)

    def test_rejects_invalid_types_and_nonfinite(self):
        mgr = SpectrometerManager(client_factory=lambda: _LifecycleClient())
        mgr.connect()
        cases = (
            {'integration_time_ms': '2'}, {'integration_time_ms': float('nan')},
            {'integration_time_ms': float('inf')}, {'averages': 1.5}, {'averages': True},
            {'delay_us': float('inf')}, {'trigger_mode': 'bogus'}, {'trigger_edge': 'side'},
            {'frame_count': 0}, {'frame_count': 1.5}, {'interval_ms': -1},
        )
        for kwargs in cases:
            with self.assertRaises(SpectrometerError):
                mgr.start_measure(**kwargs)
        self.assertFalse(mgr.acquiring)

    def test_libs_counts_frames_and_stops_at_n(self):
        frames = [[float(i)] * 4 for i in range(1, 6)]
        client = _LifecycleClient(frames=frames)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='libs', frame_count=3, interval_ms=5)
        self.assertTrue(mgr.wait_armed(timeout=2))
        self.assertEqual(mgr.status()['phase'], 'waiting-trigger')
        self.assertTrue(self._wait_idle(mgr))
        st = mgr.status()
        self.assertFalse(st['acquiring'])
        self.assertEqual(st['frames_acquired'], 3)
        self.assertEqual(st['applied_settings']['trigger_mode'], 'hardware')
        start_calls = [c for c in client.calls if c[0] == 'start_scan']
        self.assertEqual(len(start_calls), 3, '达到 N 后不得再 rearm')
        self.assertEqual(mgr.status()['preview_frame_count'], 3)
        # 下一轮从零开始
        client.frames = [[7.0] * 4]
        mgr.start_measure(mode='libs', frame_count=1, interval_ms=5)
        self.assertTrue(self._wait_idle(mgr))
        self.assertEqual(mgr.status()['frames_acquired'], 1)
        self.assertEqual(mgr.status()['preview_frame_count'], 1)

    def test_libs_n1_no_rearm(self):
        client = _LifecycleClient(frames=[[1.0, 2.0, 3.0, 4.0]])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='libs', frame_count=1, interval_ms=5)
        self.assertTrue(self._wait_idle(mgr))
        self.assertEqual(mgr.status()['frames_acquired'], 1)
        self.assertEqual(len([c for c in client.calls if c[0] == 'start_scan']), 1)

    def test_preview_frames_paging_and_run_id_mismatch(self):
        client = _LifecycleClient(frames=[[float(i)] * 4 for i in range(1, 6)])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='libs', frame_count=5, interval_ms=5)
        deadline = time.time() + 5
        while time.time() < deadline and mgr.status()['frames_acquired'] < 5:
            time.sleep(0.02)
        cur = mgr.status()['run_id']
        page1 = mgr.preview_frames(run_id=cur, after=0, limit=2)
        self.assertEqual(page1['total'], 5)
        self.assertEqual([f['index'] for f in page1['frames']], [1, 2])
        page2 = mgr.preview_frames(run_id=cur, after=2, limit=2)
        self.assertEqual([f['index'] for f in page2['frames']], [3, 4])
        stale = mgr.preview_frames(run_id='run-old', after=0, limit=10)
        self.assertEqual(stale['run_id'], cur)
        self.assertEqual(stale['frames'], [])
        self.assertEqual(stale['total'], 0)

    def test_preview_frames_payload_is_json_serializable_with_dark(self):
        """preview_frames 只返回 JSON 可序列化字段，含暗谱帧也不泄漏 array('d')。"""
        dark_frame = [100.0] * 16
        signal_frame = [150.0] * 16
        client = _ScriptedClient(frames=[dark_frame, signal_frame], num_pixels=16)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.capture_dark()
        mgr.start_measure(mode='single', subtract_dark=True)
        deadline = time.time() + 5
        while time.time() < deadline and mgr.status()['frames_acquired'] < 1:
            time.sleep(0.02)
        cur = mgr.status()['run_id']
        payload = mgr.preview_frames(run_id=cur, after=0, limit=32)
        serialized = json.dumps(payload)
        self.assertIn('frames', payload)
        frames = payload['frames']
        self.assertEqual(len(frames), 1)
        for frame in frames:
            self.assertIsInstance(frame['index'], int)
            self.assertIsInstance(frame['intensities'], list)
            self.assertIn('acquired_at', frame)
            self.assertIn('timestamp_label', frame)
            for value in frame['intensities']:
                self.assertIsInstance(value, float)
        self.assertNotIn('raw_intensities', frames[0])
        self.assertNotIn('dark_intensities', frames[0])

    def test_libs_capacity_rejected_before_start(self):
        mgr = SpectrometerManager(client_factory=lambda: _LifecycleClient())
        mgr.connect()
        with self.assertRaises(SpectrometerError):
            mgr.start_measure(mode='libs', frame_count=mgr.preview_capacity + 1)
        self.assertFalse(mgr.acquiring)

    def test_malformed_frame_rejected(self):
        client = _BadFrameClient(frames=[])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        with patch.object(es, 'SPECTROMETER_NO_DATA_TIMEOUT_S', 0.4):
            mgr.start_measure(mode='single', frame_count=1)
            self.assertTrue(self._wait_idle(mgr, timeout=3))
        self.assertEqual(mgr.status()['frames_acquired'], 0)



    def test_continuous_ignores_frame_count_until_stop(self):
        frames = [[float(i)] * 4 for i in range(1, 4)]
        client = _LifecycleClient(frames=frames)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='continuous', frame_count=1, interval_ms=5)
        deadline = time.time() + 3
        while time.time() < deadline and len([c for c in client.calls if c[0] == 'poll_scan']) < 30:
            time.sleep(0.02)
        # frame_count=1 不得让 continuous 在第一帧后自动结束
        st = mgr.status()
        self.assertTrue(st['acquiring'])
        self.assertEqual(st['phase'], 'acquiring')
        self.assertGreaterEqual(st['frames_acquired'], 3)
        mgr.stop()
        self.assertTrue(self._wait_idle(mgr))
        st = mgr.status()
        self.assertFalse(st['acquiring'])
        self.assertGreaterEqual(st['frames_acquired'], 3)

    def test_hardware_trigger_timeout_actionable_and_restart(self):
        client = _LifecycleClient(frames=[])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        with patch.object(es, 'SPECTROMETER_TRIGGER_TIMEOUT_S', 0.4):
            mgr.start_measure(mode='libs', frame_count=2, interval_ms=5)
            self.assertTrue(self._wait_idle(mgr, timeout=3))
        st = mgr.status()
        self.assertEqual(st['phase'], 'error')
        self.assertIn('硬件触发超时', st['last_error'])
        self.assertEqual(st['frames_acquired'], 0)
        client.frames = [[1.0, 2.0, 3.0, 4.0]]
        mgr.start_measure(mode='libs', frame_count=1, interval_ms=5)
        self.assertTrue(self._wait_idle(mgr))
        self.assertEqual(mgr.status()['frames_acquired'], 1)

    def test_repeating_invalid_ready_frames_times_out(self):
        client = _BadFrameClient(frames=[])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        with patch.object(es, 'SPECTROMETER_NO_DATA_TIMEOUT_S', 0.4):
            mgr.start_measure(mode='single', frame_count=1)
            self.assertTrue(self._wait_idle(mgr, timeout=3))
        st = mgr.status()
        self.assertEqual(st['phase'], 'error')
        self.assertIn('超时', st['last_error'])
        self.assertEqual(st['frames_acquired'], 0)

    def test_concurrent_start_reserved_atomically(self):
        release = threading.Event()
        class _BlockingStartClient(_LifecycleClient):
            def start_scan(self, **kwargs):
                self.calls.append(('start_scan', kwargs))
                release.wait(timeout=5)
                return {'armed': True, 'applied_settings': {
                    'integration_time_ms': kwargs['integration_time_ms'],
                    'averages': kwargs['averages'],
                    'trigger_mode': kwargs['trigger_mode'],
                    'trigger_edge': kwargs['trigger_edge'],
                    'delay_us': kwargs['delay_us'],
                }}
        client = _BlockingStartClient(frames=[[1.0, 2.0, 3.0, 4.0]])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='single')
        with self.assertRaises(SpectrometerError):
            mgr.start_measure(mode='single')
        start_calls = [c for c in client.calls if c[0] == 'start_scan']
        self.assertEqual(len(start_calls), 1)
        release.set()
        self.assertTrue(self._wait_idle(mgr))
        self.assertEqual(mgr.status()['frames_acquired'], 1)

    def test_stop_during_rearm_does_not_ghost(self):
        frames = [[float(i)] * 4 for i in range(1, 12)]
        client = _LifecycleClient(frames=frames)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='continuous', frame_count=50, interval_ms=5)
        deadline = time.time() + 3
        while time.time() < deadline and mgr.status()['frames_acquired'] < 3:
            time.sleep(0.02)
        mgr.stop()
        self.assertTrue(self._wait_idle(mgr))
        rearm_count = len([c for c in client.calls if c[0] == 'start_scan'])
        time.sleep(0.3)
        self.assertEqual(len([c for c in client.calls if c[0] == 'start_scan']), rearm_count)
        self.assertFalse(mgr.status()['acquiring'])

    def test_applied_settings_visible_while_armed(self):
        client = _AppliedOnlyClient(frames=[])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='libs', frame_count=2, interval_ms=5)
        self.assertTrue(mgr.wait_armed(timeout=2))
        st = mgr.status()
        self.assertEqual(st['phase'], 'waiting-trigger')
        self.assertIsNotNone(st['applied_settings'])
        self.assertEqual(st['applied_settings']['integration_time_ms'], 9.0)
        self.assertEqual(st['applied_settings']['delay_ticks'], 96)
        mgr.stop()
        self.assertTrue(self._wait_idle(mgr))
        st = mgr.status()
        self.assertEqual(st['applied_settings']['integration_time_ms'], 9.0)

    def test_coordinator_idle_stop_keeps_direct_run(self):
        from simlibs_ui.experiment_coordinator import ExperimentCoordinator
        frames = [[float(i)] * 4 for i in range(1, 40)]
        client = _LifecycleClient(frames=frames)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='continuous', frame_count=50, interval_ms=5)
        deadline = time.time() + 3
        while time.time() < deadline and mgr.status()['frames_acquired'] < 2:
            time.sleep(0.02)

        class _StopOnly:
            def stop(self):
                return {'stopped': True}
        coord = ExperimentCoordinator(
            stage_manager=_StopOnly(), spectrometer_manager=mgr,
            energymeter_manager=_StopOnly(), watch_manager=_StopOnly())
        coord.stop()
        self.assertTrue(mgr.status()['acquiring'])
        self.assertEqual(coord.status()['phase'], 'idle')
        mgr.stop()
        self.assertTrue(self._wait_idle(mgr))

    def test_hardware_trigger_waits_without_no_data_timeout(self):
        client = _LifecycleClient(frames=[])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='libs', frame_count=2, interval_ms=5)
        self.assertTrue(mgr.wait_armed(timeout=2))
        deadline = time.time() + 1.0
        while time.time() < deadline:
            st = mgr.status()
            self.assertEqual(st['phase'], 'waiting-trigger')
            self.assertFalse(st['last_error'])
            time.sleep(0.05)
        mgr.stop()
        self.assertTrue(self._wait_idle(mgr))
        self.assertFalse(mgr.status()['last_error'])

    def test_poll_error_threshold_fails_run_actionably(self):
        class _BrokenPollClient(_LifecycleClient):
            def poll_scan(self):
                self.calls.append(('poll_scan',))
                raise SpectrometerError('AVS_PollScan 返回 -1')
        client = _BrokenPollClient(frames=[])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='continuous', frame_count=5, interval_ms=5)
        self.assertTrue(self._wait_idle(mgr, timeout=5))
        st = mgr.status()
        self.assertEqual(st['phase'], 'error')
        self.assertIn('轮询连续失败', st['last_error'])
        self.assertEqual(st['frames_acquired'], 0)

class SpectrometerSessionClientRegressionTests(unittest.TestCase):
    """真实子进程回归：Windows 管道不得触发 OSError [WinError 10038]。

    旧实现用 selectors.select() 监听子进程管道，Windows 的 select() 仅支持
    socket，必然抛 WinError 10038。修复后改为后台守护读线程 + queue.Queue。
    """

    EXE = ROOT / 'spectrometer_bridge' / 'SimLIBS.AvantesBridge.exe'

    def setUp(self):
        if not self.EXE.is_file():
            self.skipTest(f'桥接 EXE 缺失：{self.EXE}')

    def test_real_subprocess_ping_no_winerror_10038(self):
        client = SpectrometerSessionClient(
            exe_path=str(self.EXE), dll_path='nonexistent.dll', timeout=10.0)
        try:
            data = client._request('ping')
            self.assertTrue(data.get('pong'))
            self.assertEqual(data.get('meas_config_bytes'), 41)
        finally:
            client.close()

    def test_close_leaves_no_residual_process(self):
        client = SpectrometerSessionClient(
            exe_path=str(self.EXE), dll_path='nonexistent.dll', timeout=10.0)
        client._request('ping')
        client.close()
        self.assertIsNone(client._proc)
        self.assertFalse(client.is_alive())

    def test_queue_timeout_raises_spectrometer_error(self):
        client = SpectrometerSessionClient(
            exe_path=str(self.EXE), dll_path='nonexistent.dll', timeout=0.3)
        client._line_queue = queue.Queue()
        with self.assertRaises(SpectrometerError) as ctx:
            client._readline('ping', 0.2)
        self.assertIn('超时', str(ctx.exception))

    def test_eof_sentinel_raises_spectrometer_error(self):
        client = SpectrometerSessionClient(
            exe_path=str(self.EXE), dll_path='nonexistent.dll', timeout=5.0)
        client._line_queue = queue.Queue()
        client._line_queue.put(None)
        with self.assertRaises(SpectrometerError) as ctx:
            client._readline('ping', 1.0)
        self.assertIn('意外退出', str(ctx.exception))


class SessionClientAckTests(unittest.TestCase):
    """Real SpectrometerSessionClient with stubbed _request emulating the
    current bridge wire format: native armed ACK, real nested applied_settings
    with quantized delay_ticks, and stop_error integers on failed stops."""

    def _mgr_with_session(self, responses):
        from simlibs_ui.experiment_spectrometer import SpectrometerSessionClient

        class _StubSessionClient(SpectrometerSessionClient):
            def __init__(self, responses):
                super().__init__(exe_path=str(Path('nonexistent-bridge.exe')),
                                 dll_path=None, timeout=2.0)
                # bridge semantics: every start_scan gets its own ACK;
                # map commands to their canned wire data
                self._responses = dict(responses)
                self.calls = []

            def _request(self, cmd, args=None):
                self.calls.append(cmd)
                if cmd not in self._responses:
                    raise AssertionError('unexpected bridge call: ' + cmd)
                return self._responses[cmd]

        client = _StubSessionClient(responses)
        return SpectrometerManager(client_factory=lambda: client)

    def test_native_ack_and_quantized_delay_are_preserved(self):
        connect = {'connected': True, 'num_pixels': 4,
                   'wavelength_min_nm': 200.0, 'wavelength_max_nm': 1100.0,
                   'wavelengths': [200.0, 260.0, 320.0, 380.0]}
        bridge_start = {
            'armed': True, 'started': True,
            'applied_settings': {
                'integration_time_ms': 7.0, 'averages': 2,
                'trigger_mode': 'software', 'trigger_edge': 'rising',
                'delay_us': 3.0, 'delay_ticks': 3,
            },
            'sdk': {'trigger_mode': 0, 'trigger_source': 1,
                    'trigger_source_type': 2},
        }
        frame = {'ready': True,
                 'intensities': [1.0, 2.0, 3.0, 4.0]}
        stop = {'stopped': True, 'stop_error': None}
        mgr = self._mgr_with_session([
            ('connect', connect), ('start_scan', bridge_start),
            ('poll_scan', frame), ('stop_scan', stop),
        ])
        mgr.connect()
        mgr.start_measure(mode='single', delay_us=3.0)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and mgr.acquiring:
            time.sleep(0.02)
        st = mgr.status()
        # the manager must see the real applied settings, not None
        self.assertIsNotNone(st['applied_settings'])
        applied = st['applied_settings']
        self.assertEqual(applied['integration_time_ms'], 7.0)
        self.assertEqual(applied['delay_us'], 3.0)
        self.assertEqual(applied['delay_ticks'], 3)
        self.assertEqual(applied['trigger_mode'], 'software')

    def test_exactly_one_start_scan_wire_call_per_arm(self):
        """a real SpectrometerSessionClient must issue exactly ONE
        start_scan wire call per requested arm - a duplicate would
        arm a real spectrometer twice."""
        connect = {"connected": True, "num_pixels": 4,
                   "wavelength_min_nm": 200.0, "wavelength_max_nm": 1100.0,
                   "wavelengths": [200.0, 260.0, 320.0, 380.0]}
        bridge_start = {"armed": True, "started": True,
                       "applied_settings": {"integration_time_ms": 1.05,
                                            "averages": 1,
                                            "trigger_mode": "software",
                                            "trigger_edge": "rising",
                                            "delay_us": 0.0}}
        frame = {"ready": True, "intensities": [1.0, 2.0, 3.0, 4.0]}
        stop = {"stopped": True, "stop_error": None}

        class _CountingSessionClient(SpectrometerSessionClient):
            def __init__(self):
                super().__init__(exe_path=str(Path("nonexistent-bridge.exe")),
                                 dll_path=None, timeout=2.0)
                self.wire_calls = []

            def _request(self, cmd, args=None):
                self.wire_calls.append(cmd)
                if cmd == "connect":
                    return connect
                if cmd == "start_scan":
                    return bridge_start
                if cmd == "poll_scan":
                    return frame
                if cmd == "stop_scan":
                    return stop
                raise AssertionError("unexpected bridge call: " + cmd)

        client = _CountingSessionClient()
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode="single")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and mgr.acquiring:
            time.sleep(0.02)
        starts = [c for c in client.wire_calls if c == "start_scan"]
        self.assertEqual(len(starts), 1,
                         "exactly one start_scan wire call per arm, got "
                         + str(len(starts)) + " calls: " + str(client.wire_calls))

        # a second arm (restart) must also be exactly one wire call
        client.wire_calls.clear()
        mgr.start_measure(mode="single", integration_time_ms=2.0,
                          averages=2, delay_us=1.0)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and mgr.acquiring:
            time.sleep(0.02)
        starts = [c for c in client.wire_calls if c == "start_scan"]
        self.assertEqual(len(starts), 1,
                         "second arm must also be exactly one wire call")

    def test_missing_applied_settings_receipt_is_not_synthesized(self):
        connect = {'connected': True, 'num_pixels': 4,
                   'wavelength_min_nm': 200.0, 'wavelength_max_nm': 1100.0,
                   'wavelengths': [200.0, 260.0, 320.0, 380.0]}
        bridge_start = {'armed': True, 'started': True}
        frame = {'ready': True,
                 'intensities': [1.0, 2.0, 3.0, 4.0]}
        stop = {'stopped': True, 'stop_error': None}
        mgr = self._mgr_with_session([
            ('connect', connect), ('start_scan', bridge_start),
            ('poll_scan', frame), ('stop_scan', stop),
        ])
        mgr.connect()
        mgr.start_measure(mode='single', integration_time_ms=9.0,
                          averages=4, delay_us=5.0)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and mgr.acquiring:
            time.sleep(0.02)
        st = mgr.status()
        # no receipt: applied_settings stays None, never synthesized
        # from the requested inputs
        self.assertIsNone(st['applied_settings'])

    def test_nonzero_stop_error_is_surfaced(self):
        connect = {'connected': True, 'num_pixels': 4,
                   'wavelength_min_nm': 200.0, 'wavelength_max_nm': 1100.0,
                   'wavelengths': [200.0, 260.0, 320.0, 380.0]}
        bridge_start = {
            'armed': True, 'started': True,
            'applied_settings': {
                'integration_time_ms': 1.05, 'averages': 1,
                'trigger_mode': 'software', 'trigger_edge': 'rising',
                'delay_us': 0.0,
            },
        }
        frame = {'ready': True,
                 'intensities': [1.0, 2.0, 3.0, 4.0]}
        stop = {'stopped': True, 'stop_error': -1}
        mgr = self._mgr_with_session([
            ('connect', connect), ('start_scan', bridge_start),
            ('poll_scan', frame), ('stop_scan', stop),
        ])
        mgr.connect()
        mgr.start_measure(mode='single')
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and mgr.acquiring:
            time.sleep(0.02)
        st = mgr.status()
        self.assertIn('-1', st['stop_error'])
        self.assertEqual(st['phase'], 'error')


class RestartRaceRegressionTests(unittest.TestCase):
    """Deterministic restart races: delayed stop, rapid fresh starts, ownership,
    ghost-rearm prevention, per-frame hardware deadline, surfaced stop errors."""

    def _wait_idle(self, mgr, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline and mgr.acquiring:
            time.sleep(0.02)
        return not mgr.acquiring

    def test_delayed_stop_during_blocked_rearm_then_clean_restart(self):
        release = threading.Event()
        blocked = threading.Event()

        class _SlowRearmClient(_LifecycleClient):
            def __init__(self, frames=None):
                super().__init__(frames=frames)

            def start_scan(self, **kwargs):
                # block 4th start_scan call (after 3 recorded calls complete):
                if len([c for c in self.calls if c[0] == 'start_scan']) >= 3:
                    blocked.set()
                    release.wait(timeout=5)
                return super().start_scan(**kwargs)

        client = _SlowRearmClient(frames=[[float(i)] * 4 for i in range(1, 12)])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='continuous', interval_ms=5)
        # 确定性等待第 4 次 start_scan（rearm）真正进入阻塞态后再调用 stop。
        self.assertTrue(blocked.wait(timeout=3), '4th start_scan (blocked rearm) did not start in time')
        self.assertGreaterEqual(mgr.status()['frames_acquired'], 2)
        self.assertEqual(len([c for c in client.calls if c[0] == 'start_scan']), 3,
                         'arming + rearm(2) + rearm(3) recorded before 4th blocks')
        # the manager's 4th start_scan is now deterministically blocked inside release.wait
        with patch.object(es, 'SPECTROMETER_RUN_CLEANUP_TIMEOUT_S', 0.2):
            status = mgr.stop()
        # delayed stop: cleanup cannot finish while rearm is blocked
        self.assertEqual(status['phase'], 'stopping')
        release.set()
        self.assertTrue(self._wait_idle(mgr))
        # the in-flight rearm completes and is recorded (4 total); the
        # real invariant: no FIFTH rearm fires after stop claimed the run
        time.sleep(0.2)
        self.assertEqual(len([c for c in client.calls if c[0] == 'start_scan']), 4)
        self.assertEqual([c[0] for c in client.calls].count('stop_scan'), 1)
        # rapid fresh start with new params gets a clean first frame
        client.frames = [[9.0] * 4]
        mgr.start_measure(mode='single', integration_time_ms=7, averages=2, delay_us=3.0)
        self.assertTrue(self._wait_idle(mgr))
        st = mgr.status()
        self.assertEqual(st['frames_acquired'], 1)
        self.assertEqual(st['applied_settings']['integration_time_ms'], 7)
        last_start = [c for c in client.calls if c[0] == 'start_scan'][-1]
        self.assertEqual(last_start[1]['delay_us'], 3.0)
        # no stale frames from the previous run leak into the new one
        self.assertEqual(st['preview_frame_count'], 1)

    def test_rearm_ownership_checked_under_sdk_lock(self):
        release = threading.Event()

        class _RearmBlockClient(_LifecycleClient):
            def __init__(self, frames=None):
                super().__init__(frames=frames)

            def start_scan(self, **kwargs):
                # block rearm calls 3+: two frames complete first, then the
                # next rearm is deterministically in-flight and blocked
                if len([c for c in self.calls if c[0] == 'start_scan']) >= 3:
                    release.wait(timeout=5)
                return super().start_scan(**kwargs)

        client = _RearmBlockClient(frames=[[float(i)] * 4 for i in range(1, 12)])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='continuous', interval_ms=5)
        deadline = time.time() + 3
        while time.time() < deadline and mgr.status()['frames_acquired'] < 2:
            time.sleep(0.02)
        self.assertGreaterEqual(mgr.status()['frames_acquired'], 2)

        stop_result = {}

        def do_stop():
            with patch.object(es, 'SPECTROMETER_RUN_CLEANUP_TIMEOUT_S', 0.2):
                stop_result['status'] = mgr.stop()

        stop_thread = threading.Thread(target=do_stop)
        stop_thread.start()
        # wait until the manager's rearm is blocked inside start_scan while
        # stop's cleanup is queued behind it
        deadline = time.time() + 3
        while time.time() < deadline and len([c for c in client.calls if c[0] == 'start_scan']) < 3:
            time.sleep(0.005)
        self.assertEqual(len([c for c in client.calls if c[0] == 'start_scan']), 3,
                         'arming + 2 rearms recorded; third rearm is in flight')
        # stop must have claimed the run (stop_event set) before we
        # release the blocked rearm; otherwise the loop could legally
        # fire one more rearm before seeing the stop
        deadline = time.time() + 3
        while time.time() < deadline and mgr.status()['phase'] != 'stopping':
            time.sleep(0.005)
        self.assertEqual(mgr.status()['phase'], 'stopping')
        release.set()
        stop_thread.join(timeout=5)
        self.assertIn(stop_result['status']['phase'], ('stopping', 'idle'),
                      'stop completes after the blocked rearm is released')
        # the blocked third rearm completes (4 total); no fifth may fire
        # after stop claimed the run - that would be a ghost rearm
        time.sleep(0.2)
        self.assertEqual(len([c for c in client.calls if c[0] == 'start_scan']), 4,
                         'stop requested before rearm must never fire a ghost rearm')
        self.assertEqual([c[0] for c in client.calls].count('stop_scan'), 1)

    def test_hardware_trigger_deadline_resets_after_each_frame(self):
        class _SlowTriggerClient(_LifecycleClient):
            def poll_scan(self):
                self.calls.append(('poll_scan',))
                time.sleep(0.3)
                if self.frames:
                    return {'ready': True, 'intensities': self.frames.pop(0)}
                return {'ready': False}

        client = _SlowTriggerClient(frames=[[float(i)] * 4 for i in range(1, 4)])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        with patch.object(es, 'SPECTROMETER_TRIGGER_TIMEOUT_S', 0.5):
            mgr.start_measure(mode='libs', frame_count=3, interval_ms=0)
            self.assertTrue(self._wait_idle(mgr, timeout=5))
        st = mgr.status()
        # cumulative deadline would fail at ~0.5s with 1 frame; per-frame
        # reset lets the legitimate 3-frame acquisition finish cleanly
        self.assertEqual(st['frames_acquired'], 3)
        self.assertIsNone(st['last_error'])

    def test_stale_run_id_stop_does_not_hit_newer_owner(self):
        client = _LifecycleClient(frames=[[float(i)] * 4 for i in range(1, 12)])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        first = mgr.start_measure(mode='single')['run_id']
        self.assertTrue(self._wait_idle(mgr))
        second = mgr.start_measure(mode='continuous')['run_id']
        self.assertNotEqual(second, first)
        status = mgr.stop(run_id=first)
        self.assertTrue(status['acquiring'], 'older stop must not hit the newer owner')
        self.assertEqual(mgr.preview_frames(run_id=first)['total'], 0)
        mgr.stop(run_id=second)
        self.assertTrue(self._wait_idle(mgr))
        st = mgr.status()
        self.assertFalse(st['acquiring'])
        self.assertEqual(st['run_id'], second)

    def test_stop_failure_is_surfaced_and_restart_allowed(self):
        class _FailingStopClient(_LifecycleClient):
            def stop_scan(self):
                self.calls.append(('stop_scan',))
                raise SpectrometerError('AVS_StopMeasure failed')

        client = _FailingStopClient(frames=[[1.0, 2.0, 3.0, 4.0]])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='single')
        self.assertTrue(self._wait_idle(mgr))
        mgr.stop()
        st = mgr.status()
        self.assertIn('AVS_StopMeasure', st['stop_error'])
        self.assertEqual(st['phase'], 'error')
        # cleanup completed, so a fresh start is still possible
        client.frames = [[5.0, 6.0, 7.0, 8.0]]
        mgr.start_measure(mode='single')
        self.assertTrue(self._wait_idle(mgr))
        self.assertEqual(mgr.status()['frames_acquired'], 1)

    def test_error_phase_broadcast_is_timely(self):
        client = _LifecycleClient(frames=[])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        q = mgr.subscribe()
        # the acquire loop runs in a background thread, so the patch
        # must outlive start_measure to reach the loop's deadline read
        with patch.object(es, 'SPECTROMETER_TRIGGER_TIMEOUT_S', 0.3):
            mgr.start_measure(mode='libs', frame_count=5)
            seen_error = False
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not seen_error:
                item = q.get(timeout=0.2)
                if item is not None and item.get('phase') == 'error':
                    seen_error = True
        self.assertTrue(seen_error, 'no-data failure must broadcast an error phase promptly')
        mgr.stop()
        self.assertTrue(self._wait_idle(mgr))


class _HardwareShotClient(MockSpectrometerClient):
    """可控激光触发客户端：只有 fire() 投放一发原始光谱后才交付该发。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._pending = queue.Queue()
        self.start_calls = []
        self.shots_fired = 0

    def fire(self, intensities):
        self.shots_fired += 1
        self._pending.put(list(intensities))

    def start_scan(self, **kwargs):
        self.start_calls.append(kwargs)
        return {'armed': True, 'applied_settings': {
            'integration_time_ms': kwargs['integration_time_ms'],
            'averages': kwargs['averages'],
            'trigger_mode': kwargs['trigger_mode'],
            'trigger_edge': kwargs['trigger_edge'],
            'delay_us': kwargs['delay_us'],
        }}

    def poll_scan(self):
        try:
            shot = self._pending.get_nowait()
        except queue.Empty:
            return {'ready': False}
        return {'ready': True, 'intensities': shot, 'timestamp_label': self.shots_fired}


class Raw8EncoderTests(unittest.TestCase):
    """原生 AVS84 .RAW8 编码往返：encode_avs84 写出的字节必须被 decode 无损读回。"""

    def test_encode_avs84_roundtrip(self):
        from simlibs_ui.spectrum_avantes import decode, encode_avs84
        import numpy as np

        wavelengths = [200.0 + 0.5 * i for i in range(16)]
        scope = [float(i * 7 + 3) for i in range(16)]
        dark = [1.5] * 16
        reference = [0.0] * 16
        raw = encode_avs84(
            wavelengths, scope, dark=dark, reference=reference,
            serial='SN-RAW8-01', user_friendly_name='AvaSpec Roundtrip',
            integration_ms=2.5, integration_delay_ticks=48, averages=4,
            trigger_mode=1, trigger_source=1, trigger_source_type=2)
        parsed = decode(raw)
        self.assertEqual(parsed['format'], 'AVS84')
        frame = parsed['frames'][0]
        metadata = frame['metadata']
        self.assertEqual(metadata['integration_ms'], 2.5)
        self.assertEqual(metadata['integration_delay'], 48)
        self.assertEqual(metadata['averages'], 4)
        self.assertEqual(metadata['serial'], 'SN-RAW8-01')
        self.assertTrue(np.allclose(frame['x'], wavelengths))
        for key, values in (('scope', scope), ('dark', dark), ('reference', reference)):
            self.assertTrue(np.allclose(frame['curves'][key], values))

    def test_encode_avs84_rejects_bad_shapes(self):
        from simlibs_ui.spectrum_avantes import encode_avs84

        with self.assertRaises(ValueError):
            encode_avs84([200.0, 300.0], [1.0])
        with self.assertRaises(ValueError):
            encode_avs84([200.0], [1.0, 2.0])
        with self.assertRaises(ValueError):
            encode_avs84([200.0, 300.0], [1.0, 2.0], dark=[1.0, 2.0, 3.0])


class Raw8SaveTests(unittest.TestCase):
    """.RAW8 保存回归：纯暗谱单独保存、多帧独立文件（绝不打包 ZIP）。"""

    def _wait_acquired(self, mgr, count, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline and mgr.status()['frames_acquired'] < count:
            time.sleep(0.02)
        return mgr.status()

    def test_dark_only_save(self):
        from simlibs_ui.spectrum_avantes import decode
        import numpy as np

        client = _LifecycleClient()
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.capture_dark(integration_time_ms=2.5, averages=4)
        with tempfile.TemporaryDirectory() as tmp:
            result = mgr.save_raw8_files(tmp)
            self.assertEqual(result['count'], 1)
            self.assertTrue(result['is_dark_only'])
            self.assertEqual(len(result['files']), 1)
            self.assertTrue(result['files'][0].endswith('_dark.RAW8'))
            self.assertFalse(any(name.endswith('.zip') for name in result['files']))
            with open(result['paths'][0], 'rb') as handle:
                frame = decode(handle.read())['frames'][0]
            metadata = frame['metadata']
            self.assertEqual(metadata['integration_ms'], 2.5)
            self.assertEqual(metadata['averages'], 4)
            dark = [10.0, 20.0, 30.0, 40.0]
            self.assertTrue(np.allclose(frame['curves']['scope'], dark))
            self.assertTrue(np.allclose(frame['curves']['dark'], dark))

    def test_multi_frame_independent_raw8_files(self):
        from simlibs_ui.spectrum_avantes import decode
        import numpy as np
        import re

        raw_frames = [
            [100.0, 200.0, 300.0, 400.0],
            [150.0, 250.0, 350.0, 450.0],
            [120.0, 220.0, 320.0, 420.0],
        ]
        client = _LifecycleClient(frames=list(raw_frames))
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.capture_dark()
        mgr.start_measure(mode='libs', frame_count=3, interval_ms=5,
                          subtract_dark=True, integration_time_ms=3.0, delay_us=1.0)
        self.assertEqual(self._wait_acquired(mgr, 3)['frames_acquired'], 3)
        with tempfile.TemporaryDirectory() as tmp:
            result = mgr.save_raw8_files(tmp)
            self.assertEqual(result['count'], 3)
            self.assertFalse(any(name.endswith('.zip') for name in result['files']))
            pattern = re.compile(r'^\d{8}_\d{6}_\d{3}(_\d{2})?\.RAW8$')
            for name in result['files']:
                self.assertRegex(name, pattern)
            for name, raw in zip(result['files'], raw_frames):
                path = Path(tmp) / name
                self.assertTrue(path.is_file())
                frame = decode(path.read_bytes())['frames'][0]
                metadata = frame['metadata']
                self.assertEqual(metadata['integration_ms'], 3.0)
                self.assertEqual(metadata['integration_delay'], 48)
                self.assertEqual(metadata['averages'], 1)
                # scope 必须是未扣暗谱的原始计数，dark 必须是原始暗谱向量。
                self.assertTrue(np.allclose(frame['curves']['scope'], raw))
                self.assertTrue(np.allclose(frame['curves']['dark'], [10.0, 20.0, 30.0, 40.0]))

    def test_save_rejected_while_acquiring(self):
        client = _LifecycleClient(frames=[[1.0, 2.0, 3.0, 4.0]])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='libs', frame_count=2, interval_ms=5)
        self.assertTrue(mgr.wait_armed(timeout=2))
        with self.assertRaises(SpectrometerError):
            mgr.save_raw8_files('.')
        mgr.stop()

    def test_save_requires_data(self):
        mgr = SpectrometerManager(client_factory=lambda: _LifecycleClient())
        mgr.connect()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SpectrometerError):
                mgr.save_raw8_files(tmp)


class ClearPreviewTests(unittest.TestCase):
    """清除预览光谱回归：清空帧与计数、保留连接与暗谱、采集中拒绝。"""

    def _wait_acquired(self, mgr, count, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline and mgr.status()['frames_acquired'] < count:
            time.sleep(0.02)
        return mgr.status()

    def test_clear_after_single_and_libs_frames(self):
        client = _LifecycleClient(
            frames=[[100.0, 200.0, 300.0, 400.0], [1.0, 2.0, 3.0, 4.0]])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.capture_dark(integration_time_ms=2.0, averages=2)
        mgr.start_measure(mode='single', integration_time_ms=3.0)
        status = self._wait_acquired(mgr, 1)
        self.assertEqual(status['frames_acquired'], 1)
        self.assertTrue(status['has_latest_frame'])
        run = mgr.run
        self.assertIsNotNone(run)
        cleared = mgr.clear_preview()
        self.assertEqual(cleared['intensities'], [])
        self.assertEqual(cleared['frames_acquired'], 0)
        self.assertEqual(cleared['preview_frame_count'], 0)
        self.assertFalse(cleared['has_latest_frame'])
        self.assertIsNone(cleared['peak_intensity'])
        self.assertIsNone(mgr.read_latest())
        # 连接状态与暗谱保留
        self.assertTrue(cleared['connected'])
        self.assertEqual(cleared['wavelengths'], [200.0, 300.0, 400.0, 500.0])
        self.assertTrue(cleared['has_dark'])
        self.assertIsNotNone(cleared['dark_captured_at'])
        # 旧 run 的计数与最近帧一并清空
        self.assertEqual(run.frames_acquired, 0)
        self.assertIsNone(run.latest_frame)
        self.assertIsNone(run.last_acquired_at)
        self.assertIsNone(run.stop_error)
        # 用户参数设置保留
        self.assertEqual(cleared['mode'], 'single')
        self.assertEqual(cleared['integration_time_ms'], 3.0)
        self.assertEqual(cleared['averages'], 1)
        self.assertEqual(cleared['frame_count'], 50)
        self.assertFalse(cleared['subtract_dark'])
        # 清除后只剩暗谱：保存仍可按纯暗谱落盘
        with tempfile.TemporaryDirectory() as tmp:
            result = mgr.save_raw8_files(tmp)
            self.assertEqual(result['count'], 1)
            self.assertTrue(result['is_dark_only'])
            self.assertTrue(result['files'][0].endswith('_dark.RAW8'))

    def test_clear_libs_frames_keeps_settings(self):
        client = _LifecycleClient(
            frames=[[10.0, 20.0, 30.0, 40.0], [5.0, 6.0, 7.0, 8.0]])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        # libs 模式强制硬件触发；averages 保持默认 1，2 个 ready 帧即 2 帧。
        mgr.start_measure(mode='libs', frame_count=2, interval_ms=5,
                          subtract_dark=True, integration_time_ms=4.0)
        status = self._wait_acquired(mgr, 2)
        self.assertEqual(status['frames_acquired'], 2)
        self.assertEqual(status['preview_frame_count'], 2)
        cleared = mgr.clear_preview()
        self.assertEqual(cleared['frames_acquired'], 0)
        self.assertEqual(cleared['preview_frame_count'], 0)
        self.assertEqual(cleared['mode'], 'libs')
        self.assertEqual(cleared['integration_time_ms'], 4.0)
        self.assertEqual(cleared['averages'], 1)
        self.assertTrue(cleared['subtract_dark'])
        self.assertEqual(mgr.preview_frames()['total'], 0)

    def test_clear_rejected_while_acquiring(self):
        client = _LifecycleClient(frames=[[1.0, 2.0, 3.0, 4.0]])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='libs', frame_count=2, interval_ms=5)
        self.assertTrue(mgr.wait_armed(timeout=2))
        with self.assertRaises(SpectrometerError) as ctx:
            mgr.clear_preview()
        self.assertIn('正在采集中', str(ctx.exception))
        # 拒绝清除后采集继续进行，预览帧保持原样
        self.assertTrue(mgr.status()['acquiring'])
        mgr.stop()

    def test_save_after_clear_without_dark_raises(self):
        client = _LifecycleClient(frames=[[1.0, 2.0, 3.0, 4.0]])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='single', integration_time_ms=2.0)
        self._wait_acquired(mgr, 1)
        mgr.clear_preview()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(SpectrometerError, '当前尚未采集到光谱或暗谱数据'):
                mgr.save_raw8_files(tmp)

    def test_new_round_clears_previous_display_data(self):
        """新一轮开始：上轮光谱强度、峰值、饱和、时间、预览帧与帧数清空；
        连接、暗谱、波长轴、参数保留。第二轮用一键采集 LIBS 硬件外触发模式，
        等确认武装后断言旧数据为空，再放行真实模拟帧。"""
        client = _LifecycleClient(frames=[[100.0, 200.0, 300.0, 400.0]])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.capture_dark(integration_time_ms=2.0, averages=2)
        mgr.start_measure(mode='single', integration_time_ms=3.0)
        first = self._wait_acquired(mgr, 1)
        self.assertEqual(first['frames_acquired'], 1)
        self.assertIsNotNone(first['peak_intensity'])
        self.assertTrue(first['has_latest_frame'])
        self.assertEqual(first['preview_frame_count'], 1)
        mgr.stop()
        while mgr.acquiring:
            time.sleep(0.02)
        # 第二轮：start_measure 应在首帧前清掉上轮显示数据与帧缓存。
        second = mgr.start_measure(mode='libs', frame_count=2, integration_time_ms=3.0)
        self.assertEqual(second['frames_acquired'], 0)
        self.assertEqual(second['intensities'], [])
        self.assertIsNone(second['peak_intensity'])
        self.assertIsNone(second['peak_wavelength_nm'])
        self.assertFalse(second['saturated'])
        self.assertIsNone(second['last_acquired_at'])
        self.assertEqual(second['preview_frame_count'], 0)
        self.assertFalse(second['has_latest_frame'])
        self.assertIsNone(mgr.read_latest())
        # 保留项不变
        self.assertTrue(second['connected'])
        self.assertTrue(second['has_dark'])
        self.assertEqual(second['wavelengths'], [200.0, 300.0, 400.0, 500.0])
        self.assertEqual(second['integration_time_ms'], 3.0)
        # 首帧后只见新数据
        # 确认武装后，放行真实模拟帧，验证首帧不丢
        self.assertTrue(mgr.wait_armed(timeout=5))
        client.frames = [[50.0, 60.0, 70.0, 80.0]]
        status = self._wait_acquired(mgr, 1)
        self.assertEqual(status['frames_acquired'], 1)
        self.assertEqual(status['peak_intensity'], 80.0)
        self.assertEqual(status['intensities'], [50.0, 60.0, 70.0, 80.0])
        self.assertEqual(status['trigger_mode'], 'hardware')
        mgr.stop()

class HardwarePerShotAveragingTests(unittest.TestCase):
    """"硬件外触发按发平均回归：每发激光平均 1 次曝光，N 发激光才输出 1 帧。"""

    def _wait(self, mgr, predicate, timeout=5.0):
        deadline = time.time() + timeout
        last = mgr.status()
        while time.time() < deadline and not predicate(last):
            time.sleep(0.005)
            last = mgr.status()
        return last

    def _wait_idle(self, mgr, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline and mgr.acquiring:
            time.sleep(0.02)
        return not mgr.acquiring

    def _client(self):
        return _HardwareShotClient(num_pixels=4, wavelength_min=200.0, wavelength_max=500.0)

    def test_single_mode_four_shots_one_averaged_frame(self):
        client = self._client()
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        shots = [
            [10.0, 20.0, 30.0, 40.0],
            [1.0, 2.0, 3.0, 4.0],
            [100.0, 200.0, 300.0, 400.0],
            [7.0, 8.0, 9.0, 10.0],
        ]
        mgr.start_measure(mode='single', trigger_mode='hardware', averages=4,
                          integration_time_ms=2.0)
        for shot_index, shot in enumerate(shots):
            client.fire(shot)
            status = self._wait(mgr, lambda s, i=shot_index: s['averages_progress'] >= i + 1)
            if shot_index < 3:
                self.assertEqual(status['averages_progress'], shot_index + 1)
                self.assertEqual(status['frames_acquired'], 0)
        status = self._wait(mgr, lambda s: s['frames_acquired'] >= 1)
        self.assertEqual(status['frames_acquired'], 1)
        expected = [sum(values) / 4 for values in zip(*shots)]
        for got, want in zip(status['intensities'], expected):
            self.assertAlmostEqual(got, want, places=9)
        self.assertEqual(status['applied_settings']['averages'], 4)
        self.assertEqual(status['applied_settings']['averaging_mode'], 'per-trigger-shot')
        self.assertTrue(client.start_calls)
        for kwargs in client.start_calls:
            self.assertEqual(kwargs['averages'], 1)

    def test_libs_two_frames_need_six_shots(self):
        client = self._client()
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        group_a = [[10.0, 20.0, 30.0, 40.0], [1.0, 2.0, 3.0, 4.0], [100.0, 200.0, 300.0, 400.0]]
        group_b = [[5.0, 6.0, 7.0, 8.0], [50.0, 60.0, 70.0, 80.0], [500.0, 600.0, 700.0, 800.0]]
        mgr.start_measure(mode='libs', frame_count=2, trigger_mode='hardware',
                          averages=3, integration_time_ms=1.5)
        for shot in group_a:
            client.fire(shot)
        self._wait(mgr, lambda s: s['frames_acquired'] >= 1)
        for shot in group_b:
            client.fire(shot)
        status = self._wait(mgr, lambda s: s['frames_acquired'] >= 2)
        self.assertEqual(status['frames_acquired'], 2)
        # 初始武装 + 每一发激光各自 rearm：2 帧 x 3 发共 6 次 start_scan，全部 averages=1。
        self.assertEqual(len(client.start_calls), 6)
        for kwargs in client.start_calls:
            self.assertEqual(kwargs['averages'], 1)
        # status['intensities'] 是最新一帧（第二组平均结果）。
        expected = [sum(values) / 3 for values in zip(*group_b)]
        for got, want in zip(status['intensities'], expected):
            self.assertAlmostEqual(got, want, places=9)

    def test_stop_mid_accumulation_emits_no_partial_frame(self):
        client = self._client()
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='libs', frame_count=5, trigger_mode='hardware',
                          averages=5, integration_time_ms=1.5)
        client.fire([1.0, 2.0, 3.0, 4.0])
        client.fire([5.0, 6.0, 7.0, 8.0])
        status = self._wait(mgr, lambda s: s['averages_progress'] >= 2)
        self.assertEqual(status['averages_progress'], 2)
        mgr.stop()
        self.assertTrue(self._wait_idle(mgr))
        status = mgr.status()
        self.assertEqual(status['frames_acquired'], 0)
        self.assertEqual(status['preview_frame_count'], 0)
        self.assertFalse(status['acquiring'])

    def test_software_trigger_keeps_hardware_internal_averaging(self):
        client = _LifecycleClient(frames=[[1.0, 2.0, 3.0, 4.0]])
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='single', trigger_mode='software', averages=5,
                          integration_time_ms=2.0)
        self.assertTrue(self._wait_idle(mgr))
        start_calls = [call for call in client.calls if call[0] == 'start_scan']
        self.assertEqual(start_calls[0][1]['averages'], 5)
        status = mgr.status()
        self.assertEqual(status['applied_settings']['averages'], 5)
        self.assertEqual(status['applied_settings']['averaging_mode'], 'hardware-internal')


class _SSModeClient(MockSpectrometerClient):
    """Hardware client that accepts single_scan_trigger and reports SS_TRIGGER_MODE."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.start_calls = []
        self.ss_fallback = False

    def start_scan(self, integration_time_ms=1.05, averages=1, trigger_mode='software',
                   trigger_edge='rising', delay_us=0.0, timeout_ms=15000,
                   single_scan_trigger=False, continuous_stream=False):
        super().start_scan(integration_time_ms=integration_time_ms, averages=averages,
                           trigger_mode=trigger_mode, trigger_edge=trigger_edge,
                           delay_us=delay_us)
        self.start_calls.append({
            'integration_time_ms': integration_time_ms, 'averages': averages,
            'trigger_mode': trigger_mode, 'trigger_edge': trigger_edge,
            'delay_us': delay_us, 'single_scan_trigger': single_scan_trigger,
            'continuous_stream': continuous_stream,
        })
        applied = {'integration_time_ms': integration_time_ms, 'averages': averages,
                   'trigger_mode': trigger_mode, 'trigger_edge': trigger_edge,
                   'delay_us': delay_us}
        if self.ss_fallback:
            applied['averages'] = 1
        return {'armed': True, 'applied_settings': applied,
                'sdk_trigger_mode': 1 if self.ss_fallback else 2,
                'ss_trigger_fallback': self.ss_fallback,
                'continuous_stream': bool(continuous_stream)}


class _FallbackHWClient(MockSpectrometerClient):
    """Hardware client that reports an SS_TRIGGER_MODE fallback and serves scripted frames.

    The first ready frame is repeated with an identical timestamp_label to mimic a
    stale residual frame; the manager must ignore the duplicate and keep counting.
    """

    def __init__(self, script=None, **kwargs):
        super().__init__(**kwargs)
        self.start_calls = []
        self._script = list(script or [])
        self._idx = 0

    def start_scan(self, integration_time_ms=1.05, averages=1, trigger_mode='software',
                   trigger_edge='rising', delay_us=0.0, timeout_ms=15000,
                   single_scan_trigger=False):
        self.start_calls.append({
            'integration_time_ms': integration_time_ms, 'averages': averages,
            'trigger_mode': trigger_mode, 'trigger_edge': trigger_edge,
            'delay_us': delay_us, 'single_scan_trigger': single_scan_trigger,
        })
        self._started = True
        self._stopped = False
        return {'armed': True, 'applied_settings': {
            'integration_time_ms': integration_time_ms, 'averages': averages,
            'trigger_mode': trigger_mode, 'trigger_edge': trigger_edge,
            'delay_us': delay_us,
        }, 'sdk_trigger_mode': 1, 'ss_trigger_fallback': True}

    def poll_scan(self):
        if self._idx >= len(self._script):
            return {'ready': False}
        label, intensities = self._script[self._idx]
        self._idx += 1
        return {'ready': True, 'intensities': list(intensities), 'timestamp_label': label}



class _ContinuousSSClient(_SSModeClient):
    """SS client supporting continuous_stream with scripted laser shots."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._pending = queue.Queue()

    def fire(self, intensities):
        self._pending.put(list(intensities))

    def poll_scan(self):
        try:
            shot = self._pending.get_nowait()
        except queue.Empty:
            return {'ready': False}
        self._timestamp_label = (self._timestamp_label + 1) & 0xffffffff
        return {'ready': True, 'intensities': shot,
                'timestamp_label': self._timestamp_label}

class _DupLabelSSClient(_SSModeClient):
    """Continuous SS client that can replay the same timestamp_label."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._pending = queue.Queue()
        self._label = 100
        self._last_label = None

    def fire(self, intensities, duplicate_label=False):
        self._pending.put((list(intensities), duplicate_label))

    def poll_scan(self):
        try:
            shot, dup = self._pending.get_nowait()
        except queue.Empty:
            return {'ready': False}
        if dup:
            return {'ready': True, 'intensities': shot,
                    'timestamp_label': self._last_label if self._last_label is not None else self._label}
        self._label += 1
        self._last_label = self._label
        return {'ready': True, 'intensities': shot,
                'timestamp_label': self._label}

class HardwareSingleScanTriggerTests(unittest.TestCase):
    """Hardware external-trigger averaging via SS_TRIGGER_MODE and fallback paths."""

    def _wait(self, mgr, predicate, timeout=5.0):
        deadline = time.time() + timeout
        last = mgr.status()
        while time.time() < deadline and not predicate(last):
            time.sleep(0.005)
            last = mgr.status()
        return last

    def _wait_idle(self, mgr, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline and mgr.acquiring:
            time.sleep(0.02)
        return not mgr.acquiring

    def test_hardware_averages10_continuous_stream_one_start_scan(self):
        """Hardware + averages=10 with continuous stream: exactly one start_scan
        with averages=1 + single_scan_trigger + continuous_stream, 10 independent
        laser pulses per averaged frame, no re-arm between shots."""
        client = _ContinuousSSClient(num_pixels=4, wavelength_min=200.0, wavelength_max=500.0)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='libs', frame_count=2, trigger_mode='hardware',
                          averages=10, integration_time_ms=1.5, interval_ms=0)
        self.assertTrue(mgr.wait_armed(timeout=2))
        first = client.start_calls[0]
        self.assertTrue(first['single_scan_trigger'])
        self.assertEqual(first['averages'], 1)
        self.assertTrue(first['continuous_stream'])
        shots = [
            [10.0, 20.0, 30.0, 40.0], [1.0, 2.0, 3.0, 4.0],
            [100.0, 200.0, 300.0, 400.0], [7.0, 8.0, 9.0, 10.0],
            [5.0, 6.0, 7.0, 8.0], [9.0, 8.0, 7.0, 6.0],
            [3.0, 2.0, 1.0, 0.0], [4.0, 5.0, 6.0, 7.0],
            [8.0, 9.0, 10.0, 11.0], [2.0, 4.0, 6.0, 8.0],
            [11.0, 12.0, 13.0, 14.0], [12.0, 13.0, 14.0, 15.0],
            [13.0, 14.0, 15.0, 16.0], [14.0, 15.0, 16.0, 17.0],
            [15.0, 16.0, 17.0, 18.0], [16.0, 17.0, 18.0, 19.0],
            [17.0, 18.0, 19.0, 20.0], [18.0, 19.0, 20.0, 21.0],
            [19.0, 20.0, 21.0, 22.0], [20.0, 21.0, 22.0, 23.0],
        ]
        for i, shot in enumerate(shots[:9]):
            client.fire(shot)
            status = self._wait(mgr, lambda s, i=i: s['averages_progress'] >= i + 1)
            self.assertEqual(status['averages_progress'], i + 1)
            self.assertEqual(status['frames_acquired'], 0)
        client.fire(shots[9])
        status = self._wait(mgr, lambda s: s['frames_acquired'] >= 1)
        self.assertEqual(status['frames_acquired'], 1)
        expected = [sum(vals) / 10 for vals in zip(*shots[:10])]
        for got, want in zip(status['intensities'], expected):
            self.assertAlmostEqual(got, want, places=9)
        # second frame: shots 11..20 without any second start_scan
        for shot in shots[10:20]:
            client.fire(shot)
        status = self._wait(mgr, lambda s: s['frames_acquired'] >= 2)
        self.assertEqual(status['frames_acquired'], 2)
        self.assertEqual(len(client.start_calls), 1)
        self.assertEqual(status['applied_settings']['averages'], 10)
        self.assertEqual(status['applied_settings']['averaging_mode'], 'per-trigger-shot')
        self.assertEqual(status['applied_settings']['sdk_trigger_mode'], 2)
        self.assertEqual(status['averages_target'], 10)
        with tempfile.TemporaryDirectory() as tmp:
            from simlibs_ui.spectrum_avantes import decode
            result = mgr.save_raw8_files(tmp)
            self.assertEqual(result['count'], 2)
            frame = decode(Path(result['paths'][0]).read_bytes())['frames'][0]
            self.assertEqual(frame['metadata']['averages'], 10)
        mgr.stop()

    def test_hardware_averages10_continuous_stream_ignores_duplicate_label(self):
        client = _DupLabelSSClient(num_pixels=4, wavelength_min=200.0, wavelength_max=500.0)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='libs', frame_count=1, trigger_mode='hardware',
                          averages=3, integration_time_ms=1.5, interval_ms=0)
        self.assertTrue(mgr.wait_armed(timeout=2))
        client.fire([10.0, 20.0, 30.0, 40.0])
        status = self._wait(mgr, lambda s: s['averages_progress'] >= 1)
        self.assertEqual(status['averages_progress'], 1)
        # stale residual frame replaying the same timestamp_label is ignored
        client.fire([99.0, 99.0, 99.0, 99.0], duplicate_label=True)
        time.sleep(0.05)
        self.assertEqual(mgr.status()['averages_progress'], 1)
        client.fire([1.0, 2.0, 3.0, 4.0])
        client.fire([100.0, 200.0, 300.0, 400.0])
        status = self._wait(mgr, lambda s: s['frames_acquired'] >= 1)
        self.assertEqual(status['frames_acquired'], 1)
        shots = [[10.0, 20.0, 30.0, 40.0], [1.0, 2.0, 3.0, 4.0], [100.0, 200.0, 300.0, 400.0]]
        expected = [sum(vals) / 3 for vals in zip(*shots)]
        for got, want in zip(status['intensities'], expected):
            self.assertAlmostEqual(got, want, places=9)
        self.assertEqual(len(client.start_calls), 1)

    def test_hardware_averages10_fallback_per_trigger_shot_and_ignores_dirty_frame(self):
        script = [
            (100, [10.0, 20.0, 30.0, 40.0]),
            (100, [10.0, 20.0, 30.0, 40.0]),  # stale residual frame, same label
            (101, [1.0, 2.0, 3.0, 4.0]),
            (102, [100.0, 200.0, 300.0, 400.0]),
            (103, [7.0, 8.0, 9.0, 10.0]),
            (104, [5.0, 6.0, 7.0, 8.0]),
        ]
        client = _FallbackHWClient(script=script, num_pixels=4,
                                   wavelength_min=200.0, wavelength_max=500.0)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='libs', frame_count=1, trigger_mode='hardware',
                          averages=5, integration_time_ms=1.5)
        self.assertTrue(mgr.wait_armed(timeout=2))
        status = self._wait(mgr, lambda s: s['frames_acquired'] >= 1)
        self.assertEqual(status['frames_acquired'], 1)
        self.assertEqual(status['applied_settings']['averaging_mode'], 'per-trigger-shot')
        self.assertEqual(status['applied_settings']['sdk_trigger_mode'], 1)
        # The client does not support continuous_stream; the manager still sends
        # averages=1 (never averages=N) and accumulates 5 independent shots
        # in software.
        self.assertTrue(client.start_calls[0]['single_scan_trigger'])
        self.assertEqual(client.start_calls[0]['averages'], 1)
        # No continuous stream: the manager re-arms after each shot.
        self.assertEqual(len(client.start_calls), 5)
        for kwargs in client.start_calls:
            self.assertEqual(kwargs['averages'], 1)
        # Five unique shots produced one averaged frame; the duplicate label
        # did not inflate the shot count.
        unique_shots = [
            [10.0, 20.0, 30.0, 40.0], [1.0, 2.0, 3.0, 4.0],
            [100.0, 200.0, 300.0, 400.0], [7.0, 8.0, 9.0, 10.0],
            [5.0, 6.0, 7.0, 8.0],
        ]
        expected = [sum(vals) / 5 for vals in zip(*unique_shots)]
        for got, want in zip(status['intensities'], expected):
            self.assertAlmostEqual(got, want, places=9)

    def test_hardware_averages1_still_requests_single_scan_trigger(self):
        client = _SSModeClient(num_pixels=4, wavelength_min=200.0, wavelength_max=500.0)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='single', trigger_mode='hardware', averages=1,
                          integration_time_ms=1.5)
        self.assertTrue(self._wait_idle(mgr))
        self.assertTrue(client.start_calls[0]['single_scan_trigger'])
        self.assertEqual(client.start_calls[0]['averages'], 1)
        status = mgr.status()
        self.assertEqual(status['applied_settings']['averaging_mode'], 'hardware-ss-trigger')

    def test_raw8_preview_frames_carry_timestamp_label(self):
        client = _SSModeClient(num_pixels=4, wavelength_min=200.0, wavelength_max=500.0)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(mode='single', trigger_mode='hardware', averages=1,
                          integration_time_ms=1.5)
        self.assertTrue(self._wait_idle(mgr))
        frames = mgr.preview_frames()['frames']
        self.assertEqual(len(frames), 1)
        self.assertIn('timestamp_label', frames[0])

    def test_avs84_extra_kwargs_adapts_to_encoder_signature(self):
        kwargs = es._avs84_extra_kwargs(123, 4)
        self.assertIsInstance(kwargs.get('timestamp_label', 0), int)
        self.assertIsInstance(kwargs.get('sequence_index', 0), int)


class Raw8HttpRouteTests(unittest.TestCase):
    """.RAW8 HTTP 路由：save-raw8 真实落盘、缺 directory 返回 400、export-raw8 二进制兜底。"""

    def setUp(self):
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'spectrometer-raw8-route-test-token'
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
        spec = importlib.util.spec_from_file_location('spectrometer_raw8_server', ROOT / 'web' / 'server.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.client = MockSpectrometerClient(num_pixels=8)
        self.mgr = SpectrometerManager(client_factory=lambda: self.client)
        self._mgr_patch = patch.object(self.module, 'SPECTROMETER_MANAGER', self.mgr)
        self._mgr_patch.start()
        self.addCleanup(self._mgr_patch.stop)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.module.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def _request(self, method, path, payload=None):
        data = json.dumps(payload).encode('utf-8') if payload is not None else b'{}'
        request = Request(self.url + path, data=data, method=method,
                          headers={'X-SimLIBS-Token': 'spectrometer-raw8-route-test-token'})
        with urlopen(request, timeout=15) as response:
            return response.status, response.read()

    def test_save_raw8_writes_real_files(self):
        status, _ = self._request('POST', '/api/experiment/spectrometer/measure',
                                  {'mode': 'single', 'integration_time_ms': 1.5})
        self.assertEqual(status, 200)
        deadline = time.time() + 5
        while time.time() < deadline and not self.mgr.status()['has_latest_frame']:
            time.sleep(0.02)
        directory = os.path.join(self._tmp.name, 'raw8-out')
        status, raw = self._request('POST', '/api/experiment/spectrometer/save-raw8',
                                    {'directory': directory})
        self.assertEqual(status, 200)
        payload = json.loads(raw.decode('utf-8'))
        self.assertEqual(payload['count'], 1)
        self.assertFalse(payload['is_dark_only'])
        for name in payload['files']:
            self.assertFalse(name.endswith('.zip'))
        for path in payload['paths']:
            self.assertTrue(os.path.isfile(path))
            self.assertGreater(os.path.getsize(path), 0)

    def test_save_raw8_missing_directory_returns_400(self):
        request = Request(self.url + '/api/experiment/spectrometer/save-raw8',
                          data=json.dumps({}).encode('utf-8'), method='POST',
                          headers={'X-SimLIBS-Token': 'spectrometer-raw8-route-test-token'})
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=15)
        self.assertEqual(ctx.exception.code, 400)

    def test_export_raw8_returns_binary(self):
        status, _ = self._request('POST', '/api/experiment/spectrometer/measure',
                                  {'mode': 'single', 'integration_time_ms': 1.5})
        self.assertEqual(status, 200)
        deadline = time.time() + 5
        while time.time() < deadline and not self.mgr.status()['has_latest_frame']:
            time.sleep(0.02)
        request = Request(self.url + '/api/experiment/spectrometer/export-raw8',
                          data=b'{}', method='POST',
                          headers={'X-SimLIBS-Token': 'spectrometer-raw8-route-test-token'})
        with urlopen(request, timeout=15) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get('Content-Type'), 'application/octet-stream')
            suggested = response.headers.get('X-Suggested-Filename') or ''
            self.assertTrue(suggested.endswith('.RAW8'))
            payload = response.read()
        self.assertGreater(len(payload), 0)
        from simlibs_ui.spectrum_avantes import decode
        parsed = decode(payload)
        self.assertEqual(parsed['format'], 'AVS84')

    def test_clear_route_returns_cleared_status(self):
        status, _ = self._request('POST', '/api/experiment/spectrometer/dark',
                                  {'integration_time_ms': 2.0, 'averages': 2})
        self.assertEqual(status, 200)
        self.assertTrue(self.mgr.status()['has_dark'])
        status, _ = self._request('POST', '/api/experiment/spectrometer/measure',
                                  {'mode': 'single', 'integration_time_ms': 1.5})
        self.assertEqual(status, 200)
        deadline = time.time() + 5
        while time.time() < deadline and not self.mgr.status()['has_latest_frame']:
            time.sleep(0.02)
        status, raw = self._request('POST', '/api/experiment/spectrometer/clear')
        self.assertEqual(status, 200)
        payload = json.loads(raw.decode('utf-8'))
        self.assertEqual(payload['intensities'], [])
        self.assertEqual(payload['frames_acquired'], 0)
        self.assertEqual(payload['preview_frame_count'], 0)
        self.assertFalse(payload['has_latest_frame'])
        self.assertTrue(payload['connected'])
        self.assertTrue(payload['has_dark'])

    def test_clear_route_rejects_while_acquiring(self):
        status, _ = self._request('POST', '/api/experiment/spectrometer/measure',
                                  {'mode': 'continuous', 'integration_time_ms': 1.5})
        self.assertEqual(status, 200)
        request = Request(self.url + '/api/experiment/spectrometer/clear',
                          data=b'{}', method='POST',
                          headers={'X-SimLIBS-Token': 'spectrometer-raw8-route-test-token'})
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=15)
        self.assertEqual(ctx.exception.code, 400)

class HighResAdcTests(unittest.TestCase):
    """16-bit 高分辨率 ADC：connect 传播 high_res_adc/error、disconnect 重置、饱和阈值随 ADC 模式切换。"""

    def _client(self, high_res_adc=True, high_res_adc_error=None):
        client = _ScriptedClient(frames=[[100.0] * 32], num_pixels=32)
        original_connect = client.connect

        def connect(serial_number=None):
            data = original_connect(serial_number)
            data['high_res_adc'] = high_res_adc
            data['high_res_adc_error'] = high_res_adc_error
            return data

        client.connect = connect
        return client

    def test_connect_propagates_high_res_adc_true_and_resets_on_disconnect(self):
        client = self._client(high_res_adc=True, high_res_adc_error=None)
        mgr = SpectrometerManager(client_factory=lambda: client)
        st = mgr.connect()
        self.assertTrue(st['high_res_adc'])
        self.assertIsNone(st['high_res_adc_error'])
        mgr.disconnect()
        st = mgr.status()
        self.assertIsNone(st['high_res_adc'])
        self.assertIsNone(st['high_res_adc_error'])

    def test_connect_propagates_high_res_adc_false_with_error(self):
        client = self._client(high_res_adc=False, high_res_adc_error=-5)
        mgr = SpectrometerManager(client_factory=lambda: client)
        st = mgr.connect()
        self.assertFalse(st['high_res_adc'])
        self.assertEqual(st['high_res_adc_error'], -5)
        mgr.disconnect()
        self.assertIsNone(mgr.status()['high_res_adc'])

    def test_saturation_threshold_65000_when_high_res_adc_true(self):
        client = self._client(high_res_adc=True)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        frame = [100.0] * 32
        frame[10] = 30000.0
        client._script = [frame]
        mgr.start_measure(mode='single')
        for _ in range(200):
            if not mgr.acquiring:
                break
            time.sleep(0.02)
        st = mgr.status()
        self.assertFalse(st['saturated'])

    def test_saturation_threshold_65000_when_high_res_adc_none(self):
        client = self._client(high_res_adc=None)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        frame = [100.0] * 32
        frame[10] = 30000.0
        client._script = [frame]
        mgr.start_measure(mode='single')
        for _ in range(200):
            if not mgr.acquiring:
                break
            time.sleep(0.02)
        st = mgr.status()
        self.assertFalse(st['saturated'])

    def test_saturation_threshold_16200_when_high_res_adc_false(self):
        client = self._client(high_res_adc=False)
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        frame = [100.0] * 32
        frame[10] = 20000.0
        client._script = [frame]
        mgr.start_measure(mode='single')
        for _ in range(200):
            if not mgr.acquiring:
                break
            time.sleep(0.02)
        st = mgr.status()
        self.assertTrue(st['saturated'])
