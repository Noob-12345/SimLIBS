"""实验设备连接、驱动与 INI 管理单元测试。纯 unittest，无 pytest。"""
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

from simlibs_ui.experiment_device_configs import (
    DeviceSettingsStore, scan_device_configs, read_device_config_file,
)


class DeviceSettingsStoreTests(unittest.TestCase):
    def test_init_does_not_create_dir(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data_dir = Path(tmp.name) / 'data'
        store = DeviceSettingsStore(data_dir=data_dir)
        self.assertFalse(data_dir.exists(), '__init__ should not create data dir')

    def test_persistence_roundtrip(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data_dir = Path(tmp.name) / 'data'
        store = DeviceSettingsStore(data_dir=data_dir)
        store.set_avantes_ini_dir(str(data_dir / 'ini'))
        store.set_thorlabs_config_dir(None)
        loaded = store.get()
        self.assertEqual(loaded['avantes_ini_dir'], str(data_dir / 'ini'))
        self.assertIsNone(loaded['thorlabs_config_dir'])

    def test_clear_avantes_ini_dir(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data_dir = Path(tmp.name) / 'data'
        store = DeviceSettingsStore(data_dir=data_dir)
        store.set_avantes_ini_dir('/some/path')
        store.set_avantes_ini_dir(None)
        self.assertIsNone(store.get()['avantes_ini_dir'])


class ScanDeviceConfigsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name) / 'data'
        self.store = DeviceSettingsStore(data_dir=self.data_dir)
        self.ini_dir = Path(self._tmp.name) / 'Avantes'
        self.ini_dir.mkdir()
        (self.ini_dir / 'user.ini').write_text('[settings]\nkey=value\n', encoding='utf-8')
        (self.ini_dir / 'readme.txt').write_text('not a config', encoding='utf-8')

    def test_finds_ini_files_and_ignores_others(self):
        self.store.set_avantes_ini_dir(str(self.ini_dir))
        result = scan_device_configs(self.store)
        files = [f for f in result['files'] if f['category'] == 'avantes']
        self.assertTrue(any(f['name'] == 'user.ini' for f in files))
        self.assertFalse(any(f['name'] == 'readme.txt' for f in files))

    def test_returns_settings_and_searched_dirs(self):
        result = scan_device_configs(self.store)
        self.assertIn('settings', result)
        self.assertIn('searched_dirs', result)
        self.assertIn('avantes', result['searched_dirs'])
        self.assertIn('thorlabs', result['searched_dirs'])


class ReadDeviceConfigFileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name) / 'data'
        self.store = DeviceSettingsStore(data_dir=self.data_dir)
        self.ini_dir = Path(self._tmp.name) / 'Avantes'
        self.ini_dir.mkdir()
        self.ini_file = self.ini_dir / 'user.ini'
        self.ini_file.write_text('hello world\n', encoding='utf-8')
        self.store.set_avantes_ini_dir(str(self.ini_dir))
        scan = scan_device_configs(self.store)
        self.file_id = scan['files'][0]['id']

    def test_reads_file_content(self):
        result = read_device_config_file(self.file_id, self.store)
        self.assertEqual(result['content'].replace(chr(13)+chr(10), chr(10)), 'hello world'+chr(10))
        self.assertFalse(result['truncated'])

    def test_truncation(self):
        big = self.ini_dir / 'big.ini'
        big.write_bytes(b'x' * 100000)
        scan = scan_device_configs(self.store)
        big_id = [f for f in scan['files'] if f['name'] == 'big.ini'][0]['id']
        result = read_device_config_file(big_id, self.store, max_bytes=1024)
        self.assertTrue(result['truncated'])
        self.assertEqual(len(result['content']), 1024)

    def test_unknown_id_rejected(self):
        with self.assertRaises(KeyError):
            read_device_config_file('nonexistent-id', self.store)


class DeviceConfigsRouteTests(unittest.TestCase):
    def setUp(self):
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'device-configs-test-token'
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
        class _StubApiError(Exception):
            def __init__(self, status, msg, code):
                super().__init__(msg)
                self.status = status
                self.message = msg
                self.code = code
            def to_dict(self):
                return {'error': self.message, 'code': self.code}
        stub_api.ApiError = _StubApiError
        self.addCleanup(lambda: sys.modules.pop('backend_api', None))
        self.addCleanup(lambda: sys.modules.pop('real_backend', None))
        spec = importlib.util.spec_from_file_location('device_configs_server', ROOT / 'web' / 'server.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.module.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def request(self, method, path, payload=None):
        data = json.dumps(payload).encode('utf-8') if payload is not None else None
        request = Request(self.url + path, data=data, method=method,
                          headers={'X-SimLIBS-Token': 'device-configs-test-token'})
        with urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode('utf-8'))

    def test_get_device_configs(self):
        status, body = self.request('GET', '/api/experiment/device-configs')
        self.assertEqual(status, 200)
        self.assertIn('files', body)
        self.assertIn('searched_dirs', body)

    def test_post_device_configs(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        status, body = self.request('POST', '/api/experiment/device-configs',
                                   {'avantes_ini_dir': tmp.name})
        self.assertEqual(status, 200)
        self.assertEqual(body['settings']['avantes_ini_dir'], tmp.name)

    def test_post_rejects_non_string(self):
        request = Request(self.url + '/api/experiment/device-configs',
                          data=json.dumps({'avantes_ini_dir': 123}).encode('utf-8'), method='POST',
                          headers={'X-SimLIBS-Token': 'device-configs-test-token'})
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 400)

    def test_preview_returns_content(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ini_dir = Path(tmp.name) / 'Avantes'
        ini_dir.mkdir()
        (ini_dir / 'test.ini').write_text('[section]\nkey=val\n', encoding='utf-8')
        with patch.object(self.module, 'DEVICE_SETTINGS') as mock_store:
            mock_store.get.return_value = {'avantes_ini_dir': str(ini_dir), 'thorlabs_config_dir': None}
            mock_store.set_avantes_ini_dir = MagicMock()
            mock_store.set_thorlabs_config_dir = MagicMock()
            status, body = self.request('GET', '/api/experiment/device-configs')
        file_id = body['files'][0]['id']
        with patch.object(self.module, 'DEVICE_SETTINGS') as mock_store2:
            mock_store2.get.return_value = {'avantes_ini_dir': str(ini_dir), 'thorlabs_config_dir': None}
            mock_store2.set_avantes_ini_dir = MagicMock()
            mock_store2.set_thorlabs_config_dir = MagicMock()
            status, body = self.request('GET', f'/api/experiment/device-configs/preview?id={file_id}')
        self.assertEqual(status, 200)
        self.assertIn('content', body)

    def test_preview_missing_id_returns_400(self):
        request = Request(self.url + '/api/experiment/device-configs/preview',
                          headers={'X-SimLIBS-Token': 'device-configs-test-token'})
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 400)

    def test_missing_token_returns_401(self):
        request = Request(self.url + '/api/experiment/device-configs')
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 401)


if __name__ == '__main__':
    unittest.main()