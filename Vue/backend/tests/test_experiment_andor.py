"""Andor 光谱仪适配层单元测试：配置/SDK 发现/校准/参数校验/子进程探测/会话协议/HTTP 路由。"""
import json
import importlib.util
import os
import struct
import sys
import tempfile
import threading
import time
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

from simlibs_ui import experiment_andor as ea
from simlibs_ui.experiment_andor import (
    AndorConfig, AndorError, AndorSessionClient, SpectrometerManager,
    load_user_calibration, probe_andor_sdk, resolve_andor_sdk,
    run_andor_probe_subprocess, validate_andor_params,
)
from simlibs_ui.experiment_spectrometer import MockSpectrometerClient, SpectrometerError


def make_pe_file(path, machine):
    header = bytearray(0x40)
    header[0:2] = b'MZ'
    struct.pack_into('<I', header, 0x3C, 0x40)
    path.write_bytes(bytes(header) + b'PE\x00\x00' + struct.pack('<H', machine))


class _StubApiError(Exception):
    def __init__(self, status, message, code):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code

    def to_dict(self):
        return {'error': self.message, 'code': self.code}


class _FakeCompleted:
    def __init__(self, returncode=0, stdout='', stderr=''):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class ResolveAndorSdkTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_explicit_x64_file_wins(self):
        dll = Path(self._tmp.name) / 'SDK3_x64.dll'
        make_pe_file(dll, 0x8664)
        summary = resolve_andor_sdk({'sdk_path': str(dll)})
        self.assertTrue(summary['found'])
        self.assertEqual(summary['sdk'], 'SDK3')
        self.assertEqual(summary['arch'], 'x64')

    def test_explicit_directory_scans_known_names(self):
        root = Path(self._tmp.name) / 'sdk'
        root.mkdir()
        make_pe_file(root / 'AndorCCD32.dll', 0x014C)
        summary = resolve_andor_sdk({'sdk_path': str(root)})
        self.assertTrue(summary['found'])
        self.assertEqual(summary['sdk'], 'SDK2')
        self.assertEqual(summary['arch'], 'x86')

    def test_configured_missing_is_not_found(self):
        summary = resolve_andor_sdk({'sdk_path': str(Path(self._tmp.name) / 'nope.dll')})
        self.assertFalse(summary['found'])
        self.assertTrue(summary['configured_missing'])

    def test_unrecognized_architecture_is_not_found(self):
        dll = Path(self._tmp.name) / 'weird.dll'
        make_pe_file(dll, 0xAA64)
        summary = resolve_andor_sdk({'sdk_path': str(dll)})
        self.assertFalse(summary['found'])

    def test_no_candidates_is_not_found(self):
        summary = resolve_andor_sdk({})
        self.assertFalse(summary['found'])
        self.assertIn('未在常见目录', summary['evidence'][0])


class AndorConfigTests(unittest.TestCase):
    def test_persistence_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = AndorConfig(data_dir=tmp)
            self.assertEqual(config.get_config(), {
                'sdk_path': None, 'controller_sdk_path': None,
                'calibration': {'source': 'none', 'mode': None}})
            config.set_sdk_path('C:\\SDK\\SDK3_x64.dll')
            config.set_controller_sdk_path('C:\\SDK\\Shamrock.dll')
            config.set_calibration({'source': 'user', 'mode': 'linear2',
                                   'pixel0': 0, 'nm0': 200, 'pixel1': 10, 'nm1': 300})
            reloaded = AndorConfig(data_dir=tmp)
            self.assertEqual(reloaded.get_config()['sdk_path'], 'C:\\SDK\\SDK3_x64.dll')
            self.assertEqual(reloaded.get_config()['controller_sdk_path'],
                             'C:\\SDK\\Shamrock.dll')
            self.assertEqual(reloaded.get_config()['calibration']['mode'], 'linear2')
            reloaded.set_sdk_path('  ')
            self.assertIsNone(AndorConfig(data_dir=tmp).get_config()['sdk_path'])

    def test_thread_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = AndorConfig(data_dir=tmp)
            errors = []

            def worker():
                try:
                    for index in range(200):
                        config.set_sdk_path('C:\\SDK\\SDK3_x64.dll')
                        config.get_config()
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])


class CalibrationTests(unittest.TestCase):
    def test_linear2(self):
        wavelengths = load_user_calibration(
            {'source': 'user', 'mode': 'linear2', 'pixel0': 0, 'nm0': 200,
             'pixel1': 10, 'nm1': 300}, 5)
        self.assertEqual(wavelengths, [200.0, 210.0, 220.0, 230.0, 240.0])

    def test_csv_interpolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / 'cal.csv'
            csv_path.write_text('pixel,nm\n0,200\n4,400\n', encoding='utf-8')
            wavelengths = load_user_calibration(
                {'source': 'user', 'mode': 'csv', 'csv_path': str(csv_path)}, 5)
            self.assertEqual(wavelengths, [200.0, 250.0, 300.0, 350.0, 400.0])

    def test_invalid_calibration_returns_none(self):
        self.assertIsNone(load_user_calibration({'source': 'none'}, 4))
        self.assertIsNone(load_user_calibration(
            {'source': 'user', 'mode': 'linear2', 'pixel0': 0, 'nm0': 200,
             'pixel1': 0, 'nm1': 300}, 4))
        self.assertIsNone(load_user_calibration(
            {'source': 'user', 'mode': 'csv', 'csv_path': 'missing.csv'}, 4))
        self.assertIsNone(load_user_calibration(None, 4))


class ValidateParamsTests(unittest.TestCase):
    def test_integration_time_range(self):
        caps = {'integration_time_min_us': 100, 'integration_time_max_us': 10000000,
                'trigger_modes': ['software', 'hardware'], 'acq_modes': ['spectral']}
        validate_andor_params(caps, 1000)
        with self.assertRaises(SpectrometerError):
            validate_andor_params(caps, 50)
        with self.assertRaises(SpectrometerError):
            validate_andor_params(caps, 20000000)
        with self.assertRaises(SpectrometerError):
            validate_andor_params(caps, None)

    def test_unsupported_modes_rejected(self):
        caps = {'integration_time_min_us': 100, 'integration_time_max_us': 10000000,
                'trigger_modes': ['software'], 'acq_modes': ['spectral']}
        with self.assertRaises(SpectrometerError):
            validate_andor_params(caps, 1000, trigger_mode='hardware')
        with self.assertRaises(SpectrometerError):
            validate_andor_params(caps, 1000, acq_mode='imaging')
        validate_andor_params(caps, 1000, trigger_mode='software', acq_mode='spectral')


class ProbeSubprocessTests(unittest.TestCase):
    def test_not_found_short_circuits(self):
        result = probe_andor_sdk({'sdk_path': 'missing.dll'})
        self.assertFalse(result['found'])
        self.assertFalse(result['ok'])

    def test_parses_ok_payload(self):
        payload = json.dumps({'ok': True, 'error': None, 'sdk': 'SDK3',
                              'cameras': [{'id': 1}], 'evidence': ['e1']})

        def runner(command, **kwargs):
            return _FakeCompleted(0, payload)

        with tempfile.TemporaryDirectory() as tmp:
            dll = Path(tmp) / 'SDK3_x64.dll'
            make_pe_file(dll, 0x8664)
            result = probe_andor_sdk({'sdk_path': str(dll)}, runner=runner)
        self.assertTrue(result['ok'])
        self.assertEqual(result['cameras'], [{'id': 1}])
        self.assertEqual(result['sdk'], 'SDK3')

    def test_nonzero_exit_is_contained(self):
        def runner(command, **kwargs):
            return _FakeCompleted(2, '', 'boom')
        result = run_andor_probe_subprocess(
            'C:\\SDK\\SDK3_x64.dll', runner=runner)
        self.assertFalse(result['ok'])
        self.assertIn('退出码非零', result['error'])

    def test_unparsable_output_is_contained(self):
        def runner(command, **kwargs):
            return _FakeCompleted(0, 'not json', '')
        result = run_andor_probe_subprocess(
            'C:\\SDK\\SDK3_x64.dll', runner=runner)
        self.assertFalse(result['ok'])
        self.assertIn('无法解析', result['error'])

    def test_timeout_is_contained(self):
        def runner(command, **kwargs):
            raise RuntimeError('timeout stub')
        result = run_andor_probe_subprocess(
            'C:\\SDK\\SDK3_x64.dll', runner=runner)
        self.assertFalse(result['ok'])


class _FakeAndorClient:
    """记录 start_scan 参数的 Andor mock 客户端。"""

    def __init__(self, num_pixels=16, wavelengths=None):
        self.num_pixels = num_pixels
        self.wavelengths = wavelengths or [
            200.0 + (1100.0 - 200.0) * i / (num_pixels - 1) for i in range(num_pixels)]
        self.start_calls = []
        self.connected = False

    def connect(self, serial_number=None):
        self.connected = True
        return {'serial_number': 'ANDOR-MOCK-01', 'user_friendly_name': 'Andor (Mock)',
                'num_pixels': self.num_pixels, 'wavelengths': list(self.wavelengths),
                'capabilities': {'integration_time_min_us': 100,
                                'integration_time_max_us': 10000000,
                                'trigger_modes': ['software', 'hardware'],
                                'acq_modes': ['spectral', 'spectral-kinetic'],
                                'wavelength_source': 'user'}}

    def start_scan(self, **kwargs):
        self.start_calls.append(kwargs)
        return {'started': True}

    def poll_scan(self):
        peak = 500.0
        return {'ready': True, 'intensities': [
            max(0.0, peak * __import__('math').exp(-((w - 632.8) / 40.0) ** 2)) + 50.0
            for w in self.wavelengths]}

    def stop_scan(self):
        return {'stopped': True}

    def capture_dark(self, integration_time_ms=1.05, averages=1):
        return {'dark': True, 'intensities': [50.0] * self.num_pixels}

    def read_latest(self):
        return {'ready': False}

    def disconnect(self):
        self.connected = False
        return {'disconnected': True}

    def close(self):
        pass

    def is_alive(self):
        return self.connected


class ManagerReuseTests(unittest.TestCase):
    def test_manager_forwards_extra_start_settings_and_converts_time(self):
        client = _FakeAndorClient()
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        mgr.start_measure(
            mode='single', integration_time_ms=2.5,
            extra_start_settings={'acq_mode': 'spectral', 'integration_time_us': 2500})
        for _ in range(200):
            if not mgr.acquiring:
                break
            time.sleep(0.02)
        self.assertEqual(len(client.start_calls), 1)
        kwargs = client.start_calls[0]
        self.assertEqual(kwargs['integration_time_ms'], 2.5)
        self.assertEqual(kwargs['acq_mode'], 'spectral')
        self.assertEqual(kwargs['integration_time_us'], 2500)
        self.assertEqual(mgr.frames_acquired, 1)

    def test_manager_rejects_bad_extra_settings_type(self):
        client = _FakeAndorClient()
        mgr = SpectrometerManager(client_factory=lambda: client)
        mgr.connect()
        with self.assertRaises(SpectrometerError):
            mgr.start_measure(mode='single', extra_start_settings=['bad'])


class SessionClientValidationTests(unittest.TestCase):
    def _client_with_response(self, data):
        client = AndorSessionClient.__new__(AndorSessionClient)
        client._capabilities = None

        def fake_request(cmd, args=None):
            return data

        client._request = fake_request
        return client

    def test_connect_requires_valid_wavelengths(self):
        client = self._client_with_response({
            'serial_number': 'X', 'num_pixels': 4, 'wavelengths': None,
            'capabilities': {'wavelength_source': 'none'}})
        with self.assertRaises(AndorError):
            client.connect()

        client = self._client_with_response({
            'serial_number': 'X', 'num_pixels': 4, 'wavelengths': [1, 2, 3, 'x'],
            'capabilities': {'wavelength_source': 'user'}})
        with self.assertRaises(AndorError):
            client.connect()

    def test_connect_stores_capabilities(self):
        client = self._client_with_response({
            'serial_number': 'X', 'num_pixels': 4,
            'wavelengths': [200.0, 250.0, 300.0, 350.0],
            'capabilities': {'trigger_modes': ['software']}})
        data = client.connect()
        self.assertEqual(data['num_pixels'], 4)
        self.assertEqual(client._capabilities['trigger_modes'], ['software'])

    def test_start_scan_validates_before_request(self):
        client = self._client_with_response({'num_pixels': 4,
                                            'wavelengths': [1, 2, 3, 4]})
        client._capabilities = {'integration_time_min_us': 100,
                                'integration_time_max_us': 10000000,
                                'trigger_modes': ['software'],
                                'acq_modes': ['spectral']}
        with self.assertRaises(AndorError):
            client.start_scan(integration_time_us=50)
        with self.assertRaises(AndorError):
            client.start_scan(integration_time_us=1000, acq_mode='imaging')
        client.start_scan(integration_time_us=1000, acq_mode='spectral')

    def test_start_scan_requires_explicit_time(self):
        client = self._client_with_response({})
        client._capabilities = {}
        with self.assertRaises(AndorError):
            client.start_scan()


class AndorHttpTests(unittest.TestCase):
    def setUp(self):
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'andor-http-test-token'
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
        loader_spec = importlib.util.spec_from_file_location(
            'andor_route_server', ROOT / 'web' / 'server.py')
        self.module = importlib.util.module_from_spec(loader_spec)
        loader_spec.loader.exec_module(self.module)
        self.client = _FakeAndorClient()
        self.mgr = SpectrometerManager(client_factory=lambda: self.client)
        self._mgr_patch = patch.object(self.module, 'ANDOR_MANAGER', self.mgr)
        self._mgr_patch.start()
        self.addCleanup(self._mgr_patch.stop)
        self.config = ea.AndorConfig(data_dir=self._tmp.name)
        self._config_patch = patch.object(self.module, 'ANDOR_CONFIG', self.config)
        self._config_patch.start()
        self.addCleanup(self._config_patch.stop)
        self.store = MagicMock()
        self.store.ingest_bytes.return_value = {'file': 'x.csv', 'size': 2}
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
                          headers={'X-SimLIBS-Token': 'andor-http-test-token'})
        with urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode('utf-8'))

    def test_config_get_and_set(self):
        status, body = self.request('GET', '/api/experiment/andor/config')
        self.assertEqual(status, 200)
        self.assertIsNone(body['sdk_path'])
        status, body = self.request('POST', '/api/experiment/andor/config',
                                    {'sdk_path': 'C:\\SDK\\SDK3_x64.dll'})
        self.assertEqual(status, 200)
        self.assertEqual(body['sdk_path'], 'C:\\SDK\\SDK3_x64.dll')
        status, body = self.request('GET', '/api/experiment/andor/config')
        self.assertEqual(body['sdk_path'], 'C:\\SDK\\SDK3_x64.dll')

    def test_config_calibration_and_clear(self):
        status, _ = self.request('POST', '/api/experiment/andor/config', {
            'calibration': {'source': 'user', 'mode': 'linear2', 'pixel0': 0,
                            'nm0': 200, 'pixel1': 10, 'nm1': 300}})
        self.assertEqual(status, 200)
        status, body = self.request('GET', '/api/experiment/andor/config')
        self.assertEqual(body['calibration']['mode'], 'linear2')
        status, _ = self.request('POST', '/api/experiment/andor/config',
                                {'sdk_path': '  '})
        self.assertEqual(status, 200)
        status, body = self.request('GET', '/api/experiment/andor/config')
        self.assertIsNone(body['sdk_path'])

    def test_config_rejects_non_string(self):
        request = Request(self.url + '/api/experiment/andor/config',
                          data=json.dumps({'sdk_path': 123}).encode('utf-8'), method='POST',
                          headers={'X-SimLIBS-Token': 'andor-http-test-token'})
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 400)

    def test_missing_token_returns_401(self):
        request = Request(self.url + '/api/experiment/andor/config')
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 401)

    def test_probe_without_sdk_reports_not_found(self):
        status, body = self.request('GET', '/api/experiment/andor/probe')
        self.assertEqual(status, 200)
        self.assertFalse(body['found'])
        self.assertFalse(body['ok'])

    def test_status_connect_measure_stop_flow(self):
        status, body = self.request('GET', '/api/experiment/andor/status')
        self.assertEqual(status, 200)
        self.assertFalse(body['connected'])
        status, body = self.request('POST', '/api/experiment/andor/connect', {})
        self.assertEqual(status, 200)
        self.assertTrue(body['connected'])
        self.assertEqual(body['num_pixels'], 16)
        status, body = self.request('POST', '/api/experiment/andor/measure', {
            'mode': 'single', 'integration_time_us': 2500, 'acq_mode': 'spectral',
            'trigger_mode': 'software'})
        self.assertEqual(status, 200)
        for _ in range(200):
            if not self.mgr.acquiring:
                break
            time.sleep(0.02)
        status, body = self.request('GET', '/api/experiment/andor/status')
        self.assertEqual(body['frames_acquired'], 1)
        self.assertEqual(self.client.start_calls[0]['acq_mode'], 'spectral')
        self.assertEqual(self.client.start_calls[0]['integration_time_ms'], 2.5)
        status, body = self.request('POST', '/api/experiment/andor/stop', {})
        self.assertEqual(status, 200)
        status, body = self.request('POST', '/api/experiment/andor/dark', {
            'integration_time_ms': 2, 'averages': 1})
        self.assertEqual(status, 200)
        self.assertTrue(body['has_dark'])
        status, body = self.request('POST', '/api/experiment/andor/disconnect', {})
        self.assertEqual(status, 200)
        self.assertFalse(body['connected'])

    def test_measure_rejects_bad_acq_mode_type(self):
        request = Request(self.url + '/api/experiment/andor/measure',
                          data=json.dumps({'mode': 'single', 'acq_mode': 5}).encode('utf-8'),
                          method='POST',
                          headers={'X-SimLIBS-Token': 'andor-http-test-token'})
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 400)

    def test_send_to_browser(self):
        self.request('POST', '/api/experiment/andor/connect', {})
        self.request('POST', '/api/experiment/andor/measure',
                     {'mode': 'single', 'integration_time_us': 1000})
        for _ in range(200):
            if not self.mgr.acquiring:
                break
            time.sleep(0.02)
        status, body = self.request('POST', '/api/experiment/andor/send-to-browser',
                                    {'name': 'andor-spec.csv'})
        self.assertEqual(status, 200)
        self.store.ingest_bytes.assert_called_once()

    def test_sse_stream_first_frame(self):
        import http.client
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        conn.request('GET', '/api/experiment/andor/stream',
                     headers={'X-SimLIBS-Token': 'andor-http-test-token'})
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


if __name__ == '__main__':
    unittest.main()
