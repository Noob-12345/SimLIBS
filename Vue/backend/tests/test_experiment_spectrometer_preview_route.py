"""GET /api/experiment/spectrometer/preview-frames 路由单元测试。

只验证 server.py 的路由接线与参数校验：SPECTROMETER_MANAGER 被整体替换为
Mock，不触碰真实采集管理器、bridge 或硬件。纯 unittest，无 pytest。
"""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'web') not in sys.path:
    sys.path.insert(0, str(ROOT / 'web'))


class _StubApiError(Exception):
    """backend_api 桩模块中 ApiError 的替身（真实类带 status/message/code）。"""

    def __init__(self, status, message, code):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code

    def to_dict(self):
        return {'error': self.message, 'code': self.code}


class SpectrometerPreviewRouteTests(unittest.TestCase):
    """preview-frames 路由：鉴权、默认值、参数透传与 400 校验。"""

    def setUp(self):
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'spectrometer-preview-test-token'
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
        spec = importlib.util.spec_from_file_location(
            'spectrometer_preview_route_server', ROOT / 'web' / 'server.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.mgr = Mock()
        self.mgr.preview_frames.return_value = {
            'run_id': 'run-1',
            'wavelengths': [200.0, 201.0],
            'frames': [{'index': 0, 'intensities': [1.0, 2.0], 'acquired_at': 1.0}],
            'total': 1,
        }
        self._mgr_patch = patch.object(self.module, 'SPECTROMETER_MANAGER', self.mgr)
        self._mgr_patch.start()
        self.addCleanup(self._mgr_patch.stop)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.module.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def request(self, path):
        request = Request(self.url + path,
                          headers={'X-SimLIBS-Token': 'spectrometer-preview-test-token'})
        with urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode('utf-8'))

    def request_error(self, path):
        request = Request(self.url + path,
                          headers={'X-SimLIBS-Token': 'spectrometer-preview-test-token'})
        try:
            with urlopen(request, timeout=10):
                pass
        except HTTPError as exc:
            return exc.code, exc
        return None, None

    def test_defaults_run_id_none_after_zero_limit_32(self):
        status, body = self.request('/api/experiment/spectrometer/preview-frames')
        self.assertEqual(status, 200)
        self.mgr.preview_frames.assert_called_once_with(run_id=None, after=0, limit=32)
        self.assertEqual(body['run_id'], 'run-1')
        self.assertEqual(body['total'], 1)

    def test_forwards_run_id_after_and_limit(self):
        status, body = self.request(
            '/api/experiment/spectrometer/preview-frames?run_id=run-9&after=5&limit=3')
        self.assertEqual(status, 200)
        self.mgr.preview_frames.assert_called_once_with(run_id='run-9', after=5, limit=3)
        self.assertEqual(body['run_id'], 'run-1')

    def test_rejects_negative_after(self):
        code, _ = self.request_error(
            '/api/experiment/spectrometer/preview-frames?after=-1')
        self.assertEqual(code, 400)
        self.mgr.preview_frames.assert_not_called()

    def test_rejects_non_integer_after(self):
        code, _ = self.request_error(
            '/api/experiment/spectrometer/preview-frames?after=abc')
        self.assertEqual(code, 400)
        self.mgr.preview_frames.assert_not_called()

    def test_rejects_limit_below_one(self):
        code, _ = self.request_error(
            '/api/experiment/spectrometer/preview-frames?limit=0')
        self.assertEqual(code, 400)
        self.mgr.preview_frames.assert_not_called()

    def test_rejects_limit_above_64(self):
        code, _ = self.request_error(
            '/api/experiment/spectrometer/preview-frames?limit=65')
        self.assertEqual(code, 400)
        self.mgr.preview_frames.assert_not_called()

    def test_rejects_non_integer_limit(self):
        code, _ = self.request_error(
            '/api/experiment/spectrometer/preview-frames?limit=2.5')
        self.assertEqual(code, 400)
        self.mgr.preview_frames.assert_not_called()

    def test_empty_run_id_becomes_none(self):
        status, _ = self.request(
            '/api/experiment/spectrometer/preview-frames?run_id=')
        self.assertEqual(status, 200)
        self.mgr.preview_frames.assert_called_once_with(run_id=None, after=0, limit=32)

    def test_converts_spectrometer_error_to_400(self):
        self.mgr.preview_frames.side_effect = self.module.SpectrometerError('no saved run')
        code, _ = self.request_error('/api/experiment/spectrometer/preview-frames')
        self.assertEqual(code, 400)

    def test_none_payload_becomes_empty_shape(self):
        self.mgr.preview_frames.return_value = None
        status, body = self.request('/api/experiment/spectrometer/preview-frames')
        self.assertEqual(status, 200)
        self.assertEqual(body, {'run_id': None, 'wavelengths': [], 'frames': [], 'total': 0})

    def test_missing_token_returns_401(self):
        request = Request(self.url + '/api/experiment/spectrometer/preview-frames')
        with self.assertRaises(HTTPError) as ctx:
            urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 401)
        self.mgr.preview_frames.assert_not_called()


if __name__ == '__main__':
    unittest.main()
