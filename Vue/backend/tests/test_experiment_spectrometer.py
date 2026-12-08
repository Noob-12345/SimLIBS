"""Avantes AvaSpec 光谱仪检测模块单元测试。纯 unittest，无 pytest。"""
import ctypes
import importlib.util
import io
import json
import os
import struct
import subprocess
import sys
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
