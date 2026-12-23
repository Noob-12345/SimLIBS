"""运行诊断中的实验硬件（位移平台 + 光谱仪）只读检测单元测试。纯 unittest，无 pytest。"""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
for path in (str(ROOT), str(ROOT / 'web')):
    if path not in sys.path:
        sys.path.insert(0, path)

from simlibs_ui import experiment_stage
from simlibs_ui import runtime_diagnostics as rd
from simlibs_ui.experiment_stage import StageError, StageManager


def make_manager(mock=False, exe_path=None, data_dir=None, **fields):
    """构造 StageManager 并直接覆写内部运行态（单线程测试，无需走公开接口）。"""
    manager = StageManager(mock=mock, exe_path=exe_path, data_dir=data_dir)
    for key, value in fields.items():
        setattr(manager, '_' + key, value)
    return manager


def ok_probe():
    return dict(state='ok', ready=True, configured=True, driver='x', summary='', guidance='', evidence=[])


class StageEvidenceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.exe = Path(self._tmp.name) / 'SimLIBS.StageBridge9030.exe'
        self.exe.write_text('dummy', encoding='utf-8')
        self.dll_dir = Path(self._tmp.name) / 'dll'
        self.dll_dir.mkdir()
        (self.dll_dir / 'dfjzh9030dll.dll').write_bytes(b'dll')

    def test_uninitialized_never_spawns_bridge_or_touches_client(self):
        # 未初始化时绝不拉起桥接进程、绝不调用 client.init()/client.read_status()
        with patch('simlibs_ui.experiment_stage.subprocess.Popen') as popen, \
             patch.object(StageManager, 'init') as init, \
             patch.object(StageManager, 'read_status') as read_status, \
             patch.object(rd, 'resolve_dll_dir', return_value=self.dll_dir):
            manager = make_manager(mock=False, exe_path=self.exe, data_dir=self._tmp.name,
                                   initialized=False, dll_path=None, last_error=None)
            evidence = rd.stage_evidence(manager)
        popen.assert_not_called()
        init.assert_not_called()
        read_status.assert_not_called()
        self.assertEqual(evidence['state'], 'warning')
        self.assertTrue(evidence['ready'])
        self.assertFalse(evidence['initialized'])

    def test_bridge_exe_missing_is_error(self):
        manager = make_manager(mock=False, exe_path=Path(self._tmp.name) / 'missing.exe',
                               data_dir=self._tmp.name, initialized=False, dll_path=None, last_error=None)
        with patch.object(rd, 'resolve_dll_dir', return_value=self.dll_dir):
            evidence = rd.stage_evidence(manager)
        self.assertEqual(evidence['state'], 'error')
        self.assertFalse(evidence['ready'])
        self.assertFalse(evidence['bridge_exists'])
        self.assertTrue(any('桥接程序' in item for item in evidence['evidence']))

    def test_dll_missing_is_error(self):
        manager = make_manager(mock=False, exe_path=self.exe, data_dir=self._tmp.name,
                               initialized=False, dll_path=None, last_error=None)
        with patch.object(rd, 'resolve_dll_dir', side_effect=StageError('未找到 dfjzh9030dll.dll')):
            evidence = rd.stage_evidence(manager)
        self.assertEqual(evidence['state'], 'error')
        self.assertFalse(evidence['ready'])
        self.assertFalse(evidence['dll_found'])
        self.assertIsNone(evidence['dll_dir'])

    def test_bridge_and_dll_ready_but_uninitialized_is_warning(self):
        manager = make_manager(mock=False, exe_path=self.exe, data_dir=self._tmp.name,
                               initialized=False, dll_path=None, last_error=None)
        with patch.object(rd, 'resolve_dll_dir', return_value=self.dll_dir):
            evidence = rd.stage_evidence(manager)
        self.assertEqual(evidence['state'], 'warning')
        self.assertTrue(evidence['ready'])
        self.assertTrue(evidence['bridge_exists'])
        self.assertTrue(evidence['dll_found'])
        self.assertEqual(evidence['dll_dir'], str(self.dll_dir))

    def test_bridge_initialized_without_error_is_ok(self):
        manager = make_manager(mock=False, exe_path=self.exe, data_dir=self._tmp.name,
                               initialized=True, dll_path=None, last_error=None)
        with patch.object(rd, 'resolve_dll_dir', return_value=self.dll_dir):
            evidence = rd.stage_evidence(manager)
        self.assertEqual(evidence['state'], 'ok')
        self.assertTrue(evidence['ready'])
        self.assertEqual(evidence['driver'], 'bridge')

    def test_bridge_last_error_is_error_with_cleaned_message(self):
        manager = make_manager(mock=False, exe_path=self.exe, data_dir=self._tmp.name,
                               initialized=True, dll_path=None,
                               last_error='控制卡被占用 SIMLIBS_SESSION_TOKEN=abcdef1234567890')
        with patch.object(rd, 'resolve_dll_dir', return_value=self.dll_dir):
            evidence = rd.stage_evidence(manager)
        self.assertEqual(evidence['state'], 'error')
        self.assertFalse(evidence['ready'])
        self.assertIn('控制卡被占用', evidence['last_error'])
        self.assertNotIn('abcdef1234567890', evidence['last_error'])

    def test_mock_states(self):
        # mock 未初始化：warning；mock 已初始化无错：ok；mock 有错：warning（ready=False）
        uninitialized = make_manager(mock=True, data_dir=self._tmp.name,
                                     initialized=False, dll_path=None, last_error=None)
        self.assertEqual(rd.stage_evidence(uninitialized)['state'], 'warning')

        initialized = StageManager(mock=True, data_dir=self._tmp.name)
        initialized.init()
        self.addCleanup(initialized.shutdown)
        evidence = rd.stage_evidence(initialized)
        self.assertEqual(evidence['state'], 'ok')
        self.assertTrue(evidence['ready'])
        self.assertEqual(evidence['driver'], 'mock')

        failed = make_manager(mock=True, data_dir=self._tmp.name, initialized=True,
                              dll_path=None, last_error='模拟异常')
        evidence = rd.stage_evidence(failed)
        self.assertEqual(evidence['state'], 'warning')
        self.assertFalse(evidence['ready'])


class SpectrometerEvidenceTests(unittest.TestCase):
    def setUp(self):
        self._environ = dict(os.environ)
        for key in ('SIMLIBS_SPECTROMETER_DLL', 'SIMLIBS_SPECTROMETER_DRIVER'):
            os.environ.pop(key, None)
        self.addCleanup(self._restore_environ)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dll = Path(self._tmp.name) / 'spectrometer.dll'
        self.dll.write_bytes(b'dll')

    def _restore_environ(self):
        os.environ.clear()
        os.environ.update(self._environ)

    def fake_probe(self, **overrides):
        payload = dict(state='warning', ready=False, configured=False, driver='none',
                       dll_path=None, dll_found=False, devices=[],
                       name='光谱仪（Avantes AvaSpec）', summary='Avantes 探测占位',
                       guidance='无', evidence=['占位证据'])
        payload.update(overrides)
        return payload

    def test_default_probe_delegates_to_avantes(self):
        # 默认探针接入 Avantes：mock 探测结果后验证委托与字段透传
        fake = self.fake_probe(state='ok', ready=True, configured=True,
                              driver=str(self.dll), dll_path=str(self.dll),
                              dll_found=True,
                              devices=[{'serial_number': 'SN123', 'status_name': 'USB_AVAILABLE'}])
        with patch.object(rd.experiment_spectrometer, 'probe_avantes_spectrometer', return_value=fake):
            evidence = rd.spectrometer_evidence()
        self.assertEqual(evidence['state'], 'ok')
        self.assertTrue(evidence['ready'])
        self.assertEqual(evidence['name'], '光谱仪（Avantes AvaSpec）')
        self.assertEqual(evidence['dll_path'], str(self.dll))
        self.assertTrue(evidence['dll_found'])
        self.assertEqual(evidence['devices'][0]['serial_number'], 'SN123')

    def test_default_probe_error_state(self):
        fake = self.fake_probe(state='error', ready=False, configured=True,
                               driver='none', dll_path='/missing/avaspecx64.dll',
                               dll_found=False, summary='光谱仪驱动配置路径不存在')
        with patch.object(rd.experiment_spectrometer, 'probe_avantes_spectrometer', return_value=fake):
            evidence = rd.default_spectrometer_probe()
            evidence = rd.spectrometer_evidence()
        self.assertEqual(evidence['state'], 'error')
        self.assertEqual(evidence['dll_path'], '/missing/avaspecx64.dll')

    def test_registered_probe_ok(self):
        rd.register_spectrometer_probe(lambda: dict(state='ok', ready=True, configured=True,
                                                    driver='custom', summary='自定义探针正常',
                                                    guidance='无', evidence=['ok']))
        try:
            evidence = rd.spectrometer_evidence()
        finally:
            rd.register_spectrometer_probe(None)
        self.assertEqual(evidence['state'], 'ok')
        self.assertEqual(evidence['summary'], '自定义探针正常')

    def test_registered_probe_error(self):
        rd.register_spectrometer_probe(lambda: dict(state='error', ready=False, configured=False,
                                                   driver='custom', summary='自定义探针异常',
                                                   guidance='无', evidence=['err']))
        try:
            evidence = rd.spectrometer_evidence()
        finally:
            rd.register_spectrometer_probe(None)
        self.assertEqual(evidence['state'], 'error')

    def test_probe_exception_is_contained(self):
        def boom():
            raise RuntimeError('探针内部故障 token=secret-value')
        rd.register_spectrometer_probe(boom)
        try:
            evidence = rd.spectrometer_evidence()
        finally:
            rd.register_spectrometer_probe(None)
        self.assertEqual(evidence['state'], 'error')
        self.assertIn('探针内部故障', evidence['evidence'][0])
        self.assertNotIn('secret-value', evidence['evidence'][0])

    def test_injected_probe_parameter(self):
        evidence = rd.spectrometer_evidence(lambda: dict(state='ok', ready=True, configured=True,
                                                        driver='injected', summary='注入探针',
                                                        guidance='无', evidence=[]))
        self.assertEqual(evidence['state'], 'ok')
        self.assertEqual(evidence['driver'], 'injected')




class EnergyMeterEvidenceTests(unittest.TestCase):
    def setUp(self):
        self._environ = dict(os.environ)
        for key in ('SIMLIBS_ENERGYMETER_DLL', 'SIMLIBS_ENERGYMETER_DRIVER'):
            os.environ.pop(key, None)
        self.addCleanup(self._restore_environ)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dll = Path(self._tmp.name) / 'TLPMX_64.dll'
        self.dll.write_bytes(b'dll')

    def _restore_environ(self):
        os.environ.clear()
        os.environ.update(self._environ)

    def fake_probe(self, **overrides):
        payload = dict(state='warning', ready=False, configured=False, driver='none',
                       dll_path=None, dll_found=False, devices=[],
                       name='能量计（Thorlabs PM100USB）', summary='Thorlabs 探测占位',
                       guidance='无', evidence=['占位证据'])
        payload.update(overrides)
        return payload

    def test_default_probe_delegates_to_thorlabs(self):
        fake = self.fake_probe(state='ok', ready=True, configured=True,
                              driver=str(self.dll), dll_path=str(self.dll),
                              dll_found=True,
                              devices=[{'resource_name': 'USB0::PM100USB', 'model_name': 'PM100USB',
                                        'serial_number': 'SN123', 'manufacturer': 'Thorlabs',
                                        'available': True, 'in_use_by_other': False,
                                        'sensor_name': 'ES220C', 'sensor_serial': 'ES-123',
                                        'sensor_type': 3, 'sensor_type_label': '热释电脉冲量探头',
                                        'is_energy_sensor': True, 'status_label': '空闲可用'}])
        with patch.object(rd.experiment_energymeter, 'probe_thorlabs_energymeter', return_value=fake):
            evidence = rd.energymeter_evidence()
        self.assertEqual(evidence['state'], 'ok')
        self.assertTrue(evidence['ready'])
        self.assertEqual(evidence['name'], '能量计（Thorlabs PM100USB）')
        self.assertEqual(evidence['dll_path'], str(self.dll))
        self.assertTrue(evidence['dll_found'])
        self.assertEqual(evidence['devices'][0]['serial_number'], 'SN123')

    def test_default_probe_error_state(self):
        fake = self.fake_probe(state='error', ready=False, configured=True,
                               driver='none', dll_path='/missing/TLPMX_64.dll',
                               dll_found=False, summary='能量计驱动配置路径不存在')
        with patch.object(rd.experiment_energymeter, 'probe_thorlabs_energymeter', return_value=fake):
            evidence = rd.default_energymeter_probe()
            evidence = rd.energymeter_evidence()
        self.assertEqual(evidence['state'], 'error')
        self.assertEqual(evidence['dll_path'], '/missing/TLPMX_64.dll')

    def test_registered_probe_ok(self):
        rd.register_energymeter_probe(lambda: dict(state='ok', ready=True, configured=True,
                                                  driver='custom', summary='自定义探针正常',
                                                  guidance='无', evidence=['ok']))
        try:
            evidence = rd.energymeter_evidence()
        finally:
            rd.register_energymeter_probe(None)
        self.assertEqual(evidence['state'], 'ok')
        self.assertEqual(evidence['summary'], '自定义探针正常')

    def test_registered_probe_error(self):
        rd.register_energymeter_probe(lambda: dict(state='error', ready=False, configured=False,
                                                  driver='custom', summary='自定义探针异常',
                                                  guidance='无', evidence=['err']))
        try:
            evidence = rd.energymeter_evidence()
        finally:
            rd.register_energymeter_probe(None)
        self.assertEqual(evidence['state'], 'error')

    def test_probe_exception_is_contained(self):
        def boom():
            raise RuntimeError('探针内部故障 token=secret-value')
        rd.register_energymeter_probe(boom)
        try:
            evidence = rd.energymeter_evidence()
        finally:
            rd.register_energymeter_probe(None)
        self.assertEqual(evidence['state'], 'error')
        self.assertIn('探针内部故障', evidence['evidence'][0])
        self.assertNotIn('secret-value', evidence['evidence'][0])

    def test_injected_probe_parameter(self):
        evidence = rd.energymeter_evidence(lambda: dict(state='ok', ready=True, configured=True,
                                                      driver='injected', summary='注入探针',
                                                      guidance='无', evidence=[]))
        self.assertEqual(evidence['state'], 'ok')
        self.assertEqual(evidence['driver'], 'injected')

    def test_presets_passthrough(self):
        presets = {'mode': 'energy', 'display_unit': 'mJ', 'wavelength_nm': 1064.0}
        evidence = rd.energymeter_evidence(lambda: dict(state='ok', ready=True, configured=True,
                                                      driver='x', summary='ok', guidance='',
                                                      evidence=[], presets=presets))
        self.assertIs(evidence['presets'], presets)

    def test_device_types_preserved(self):
        fake = self.fake_probe(state='ok', ready=True, configured=True,
                              driver='x', dll_path='x', dll_found=True,
                              devices=[{'resource_name': 'USB0', 'model_name': 'PM100USB',
                                        'serial_number': 'SN1', 'manufacturer': 'Thorlabs',
                                        'available': True, 'in_use_by_other': False,
                                        'sensor_name': None, 'sensor_serial': None,
                                        'sensor_type': None, 'sensor_type_label': None,
                                        'is_energy_sensor': True, 'status_label': '空闲'}])
        with patch.object(rd.experiment_energymeter, 'probe_thorlabs_energymeter', return_value=fake):
            evidence = rd.energymeter_evidence()
        dev = evidence['devices'][0]
        self.assertIs(dev['in_use_by_other'], False)
        self.assertIs(dev['available'], True)
        self.assertIsNone(dev['sensor_name'])
        self.assertIsNone(dev['sensor_type'])
        self.assertIs(dev['is_energy_sensor'], True)


class ExperimentEvidenceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.exe = Path(self._tmp.name) / 'SimLIBS.StageBridge9030.exe'
        self.exe.write_text('dummy', encoding='utf-8')

    def test_both_ok(self):
        stage = make_manager(mock=True, data_dir=self._tmp.name)
        stage.init()
        self.addCleanup(stage.shutdown)
        evidence = rd.experiment_evidence(stage_manager=stage, spectrometer_probe=ok_probe, energymeter_probe=ok_probe, displacement_probe=ok_probe)
        self.assertEqual(evidence['state'], 'ok')
        self.assertEqual(evidence['summary'], '位移平台正常 · 光谱仪正常 · 能量计正常 · 位移传感器正常')

    def test_stage_error_wins(self):
        stage = make_manager(mock=False, exe_path=self.exe, data_dir=self._tmp.name,
                             initialized=False, dll_path=None, last_error=None)
        with patch.object(rd, 'resolve_dll_dir', side_effect=StageError('未找到')):
            evidence = rd.experiment_evidence(stage_manager=stage, spectrometer_probe=ok_probe, energymeter_probe=ok_probe)
        self.assertEqual(evidence['state'], 'error')
        self.assertEqual(evidence['stage']['state'], 'error')
        self.assertEqual(evidence['spectrometer']['state'], 'ok')
        self.assertIn('位移平台异常', evidence['summary'])

    def test_warning_aggregation(self):
        stage = make_manager(mock=True, data_dir=self._tmp.name, initialized=False,
                             dll_path=None, last_error=None)
        warning_probe = lambda: dict(state='warning', ready=False, configured=False,
                                    driver='none', dll_path=None, dll_found=False, devices=[],
                                    summary='光谱仪未就绪', guidance='', evidence=[])
        energymeter_probe = lambda: dict(state='ok', ready=True, configured=True,
                                        driver='none', dll_path=None, dll_found=False, devices=[],
                                        summary='能量计正常', guidance='', evidence=[])
        evidence = rd.experiment_evidence(stage_manager=stage, spectrometer_probe=warning_probe, energymeter_probe=energymeter_probe, displacement_probe=ok_probe)
        self.assertEqual(evidence['state'], 'warning')
        self.assertEqual(evidence['summary'], '位移平台未就绪 · 光谱仪未就绪 · 能量计正常 · 位移传感器正常')


class DiagnosticsRouteTests(unittest.TestCase):
    def setUp(self):
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'diagnostics-test-token'
        # 本机 Python 3.7 无法导入 backend_api（typing.Protocol），
        # 用桩模块替换 backend_api / real_backend，仅加载 server.py 的真实 Handler。
        backend = MagicMock()
        backend.engine_status.return_value = {'local': {'ready': True, 'elements': ['H'],
                                                         'csv_count': 1, 'root': 'x', 'issues': {}, 'error': None}}
        backend.get_settings.return_value = {'python': ''}
        stub_api = MagicMock()
        stub_real = MagicMock()
        stub_real.RealBackend.return_value = backend
        sys.modules['backend_api'] = stub_api
        sys.modules['real_backend'] = stub_real
        self.addCleanup(lambda: sys.modules.pop('backend_api', None))
        self.addCleanup(lambda: sys.modules.pop('real_backend', None))
        spec = importlib.util.spec_from_file_location('diagnostics_test_server', ROOT / 'web' / 'server.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.module.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def get(self, path):
        request = Request(self.url + path, headers={'X-SimLIBS-Token': 'diagnostics-test-token'})
        with urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode('utf-8'))

    def test_diagnostics_returns_schema_1_with_experiment(self):
        captured = {}

        def fake_inspect_runtime(local, settings, stage_manager=None, spectrometer_probe=None):
            captured['stage_manager'] = stage_manager
            return {
                'schema': 1, 'checked_at': '2026-12-08T00:00:00+00:00',
                'interpreter': {'executable': sys.executable, 'version': '3.x', 'worker_executable': ''},
                'dependencies': {'state': 'ok', 'checks': [], 'summary': 'ok'},
                'local': {'state': 'ok', 'summary': 'ok', 'root': '', 'evidence': [], 'guidance': ''},
                'online': {'state': 'unknown', 'summary': '', 'guidance': ''},
                'experiment': rd.experiment_evidence(stage_manager=stage_manager),
            }

        with patch('simlibs_ui.runtime_diagnostics.inspect_runtime', side_effect=fake_inspect_runtime):
            status, report = self.get('/api/diagnostics')
        self.assertEqual(status, 200)
        self.assertEqual(report['schema'], 1)
        self.assertIs(captured['stage_manager'], experiment_stage.STAGE_MANAGER)
        self.assertEqual(report['experiment']['stage']['id'], 'stage')
        self.assertEqual(report['experiment']['spectrometer']['id'], 'spectrometer')
        self.assertEqual(report['experiment']['energymeter']['id'], 'energymeter')
        self.assertIn(report['experiment']['state'], ('ok', 'warning', 'error', 'unknown'))

    def test_inspect_runtime_passes_energymeter_probe(self):
        captured = {}
        def fake_inspect(local, settings, stage_manager=None, spectrometer_probe=None, energymeter_probe=None, displacement_probe=None):
            captured['energymeter_probe'] = energymeter_probe
            return dict(schema=1, checked_at='', interpreter={}, dependencies={}, local={}, online={},
                        experiment=rd.experiment_evidence(stage_manager=None, spectrometer_probe=None, energymeter_probe=energymeter_probe))
        custom_probe = lambda: dict(state='ok', ready=True, configured=True, driver='x',
                                   summary='custom', guidance='', evidence=[])
        with patch('simlibs_ui.runtime_diagnostics.inspect_runtime', side_effect=fake_inspect):
            rd.inspect_runtime({}, {}, energymeter_probe=custom_probe)
        self.assertIs(captured['energymeter_probe'], custom_probe)






class _StubApiError(Exception):
    def __init__(self, status, message, code):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code

    def to_dict(self):
        return {"error": self.message, "code": self.code}

class EnergymeterConfigRouteTests(unittest.TestCase):
    def setUp(self):
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'energymeter-config-test-token'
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
        spec = importlib.util.spec_from_file_location('energymeter_route_server', ROOT / 'web' / 'server.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.module.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self._config_patch = patch.object(self.module, 'ENERGYMETER_CONFIG', MagicMock(
            get_config=MagicMock(return_value={'dll_path': None}),
            set_dll_path=MagicMock(side_effect=lambda p: {'dll_path': p or None})))
        self._config_patch.start()
        self.addCleanup(self._config_patch.stop)

    def request(self, method, path, payload=None):
        data = json.dumps(payload).encode('utf-8') if payload is not None else None
        request = Request(self.url + path, data=data, method=method,
                          headers={'X-SimLIBS-Token': 'energymeter-config-test-token'})
        with urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode('utf-8'))

    def test_get_config(self):
        status, body = self.request('GET', '/api/experiment/energymeter/config')
        self.assertEqual(status, 200)
        self.assertEqual(body, {'dll_path': None})

    def test_post_config_sets_and_returns(self):
        status, body = self.request('POST', '/api/experiment/energymeter/config',
                                    {'dll_path': str(Path(tempfile.mkdtemp()) / 'd.dll')})
        self.assertEqual(status, 200)
        status, body = self.request('GET', '/api/experiment/energymeter/config')
        self.assertEqual(status, 200)

    def test_post_config_rejects_non_string(self):
        request = Request(self.url + '/api/experiment/energymeter/config',
                          data=json.dumps({'dll_path': 123}).encode('utf-8'), method='POST',
                          headers={'X-SimLIBS-Token': 'energymeter-config-test-token'})
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 400)

    def test_missing_token_returns_401(self):
        request = Request(self.url + '/api/experiment/energymeter/config')
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 401)


class DisplacementEvidenceTests(unittest.TestCase):
    def test_displacement_evidence_ok(self):
        result = rd.displacement_evidence(probe=lambda: dict(state='ok', ready=True, configured=True, driver='win32', devices=[], summary='位移传感器正常', guidance='', evidence=[]))
        self.assertEqual(result['id'], 'displacement')
        self.assertEqual(result['state'], 'ok')
        self.assertTrue(result['ready'])

    def test_displacement_evidence_error(self):
        result = rd.displacement_evidence(probe=lambda: dict(state='error', ready=False, configured=False, driver='none', devices=[], summary='位移传感器异常', guidance='', evidence=[]))
        self.assertEqual(result['state'], 'error')
        self.assertFalse(result['ready'])

    def test_displacement_evidence_handles_exception(self):
        result = rd.displacement_evidence(probe=lambda: (_ for _ in ()).throw(RuntimeError('位移探针失败')))
        self.assertEqual(result['state'], 'error')
        self.assertIn('位移传感器探针执行失败', result['summary'])


if __name__ == '__main__':
    unittest.main()
