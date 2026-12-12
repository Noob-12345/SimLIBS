"""单仪器控制台与后端路由的针对性测试。

只验证 server.py 的实验集成路由接线：各仪器管理器整体替换为 Mock，
不触碰真实采集管理器、bridge 或硬件。重点检查单设备操作不会向其他仪器
下发，以及 SSE 事件形状与 server.py 一致。纯 unittest，无 pytest。
"""
import importlib.util
import json
import os
import queue
import sys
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
    def __init__(self, status, message, code):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code

    def to_dict(self):
        return {'error': self.message, 'code': self.code}


class InstrumentControlsRouteTests(unittest.TestCase):
    def setUp(self):
        backend = MagicMock()
        backend.engine_status.return_value = {'local': {'ready': True, 'elements': [], 'csv_count': 0, 'root': 'x', 'issues': {}, 'error': None}}
        backend.get_settings.return_value = {'python': ''}
        stub_api = MagicMock()
        stub_real = MagicMock()
        stub_real.RealBackend.return_value = backend
        stub_api.ApiError = _StubApiError
        env_patch = patch.dict(os.environ, {'SIMLIBS_SESSION_TOKEN': 'fixture-token'})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        saved_backend_api = sys.modules.pop('backend_api', None)
        saved_real_backend = sys.modules.pop('real_backend', None)
        sys.modules['backend_api'] = stub_api
        sys.modules['real_backend'] = stub_real
        def restore_stub_modules():
            sys.modules.pop('backend_api', None)
            sys.modules.pop('real_backend', None)
            if saved_backend_api is not None:
                sys.modules['backend_api'] = saved_backend_api
            if saved_real_backend is not None:
                sys.modules['real_backend'] = saved_real_backend
        self.addCleanup(restore_stub_modules)
        spec = importlib.util.spec_from_file_location('instrument_controls_server', ROOT / 'web' / 'server.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

        self.spec = Mock()
        self.spec.status.return_value = {'connected': True, 'acquiring': False, 'phase': 'idle'}
        self.spec_queue = queue.Queue()
        self.spec_queue.put(self.spec.status.return_value)
        self.spec_queue.put(self.module.SPECTROMETER_CLOSE_SENTINEL)
        self.spec.subscribe.return_value = self.spec_queue
        self.spec.start_measure.return_value = {'connected': True, 'acquiring': True, 'phase': 'acquiring'}
        self.spec.stop.return_value = {'connected': True, 'acquiring': False, 'phase': 'idle'}
        self.spec.capture_dark.return_value = {'connected': True, 'has_dark': True}
        self.spec.disconnect.return_value = {'connected': False}
        self.spec.send_to_browser.return_value = {'exported': True, 'name': 'fixture', 'frames': 50}

        self.energy = Mock()
        self.energy.status.return_value = {'connected': True, 'monitoring': False}
        self.energy_queue = queue.Queue()
        self.energy_queue.put(self.energy.status.return_value)
        self.energy_queue.put(self.module.ENERGYMETER_CLOSE_SENTINEL)
        self.energy.subscribe.return_value = self.energy_queue
        self.energy.start.return_value = {'connected': True, 'monitoring': True}
        self.energy.pause.return_value = {'connected': True, 'paused': True}
        self.energy.stop.return_value = {'connected': True, 'monitoring': False}
        self.energy.clear.return_value = {'connected': True, 'shot_count': 0}
        self.energy.update_params.return_value = {'connected': True}

        self.stage = Mock()
        self.stage.read_status.return_value = {'initialized': True, 'x_pos': 0, 'y_pos': 0}
        self.stage_queue = queue.Queue()
        self.stage_queue.put(self.stage.read_status.return_value)
        self.stage_queue.put(self.module.CLOSE_SENTINEL)
        self.stage.subscribe.return_value = self.stage_queue
        self.stage.move_xy.return_value = None
        self.stage.stop.return_value = None

        self.andor = Mock()
        self.andor.status.return_value = {'connected': False}

        self.coordinator = Mock()
        self.coordinator.status.return_value = {'active': False}

        for name, value in {
            'SPECTROMETER_MANAGER': self.spec,
            'ENERGYMETER_MANAGER': self.energy,
            'STAGE_MANAGER': self.stage,
            'ANDOR_MANAGER': self.andor,
            'EXPERIMENT_COORDINATOR': self.coordinator,
        }.items():
            patcher = patch.object(self.module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.module.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def request_json(self, path, method='GET', body=None):
        data = None if body is None else json.dumps(body).encode('utf-8')
        request = Request(self.url + path, data=data, method=method,
                          headers={'Content-Type': 'application/json', 'X-SimLIBS-Token': 'fixture-token'})
        try:
            with urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode('utf-8'))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode('utf-8'))

    def first_sse_payload(self, path):
        request = Request(self.url + path, headers={'X-SimLIBS-Token': 'fixture-token'})
        with urlopen(request, timeout=10) as response:
            self.assertIn('text/event-stream', response.headers['Content-Type'])
            for raw in response:
                line = raw.decode('utf-8').strip()
                if line.startswith('data:'):
                    return json.loads(line[5:].strip())
        self.fail('SSE 流没有 data 事件')

    def test_spectrometer_measure_only_touches_spectrometer(self):
        status, body = self.request_json('/api/experiment/spectrometer/measure', 'POST', {
            'mode': 'single', 'integration_time_ms': 1.05, 'averages': 2,
            'trigger_mode': 'software', 'trigger_edge': 'rising', 'delay_us': 10,
            'frame_count': 20, 'interval_ms': 100,
        })
        self.assertEqual(status, 200)
        self.spec.start_measure.assert_called_once()
        call = self.spec.start_measure.call_args
        self.assertEqual(call.kwargs['mode'], 'single')
        self.assertEqual(call.kwargs['integration_time_ms'], 1.05)
        self.assertEqual(call.kwargs['averages'], 2)
        self.assertEqual(call.kwargs['frame_count'], 20)
        self.energy.start.assert_not_called()
        self.stage.move_xy.assert_not_called()
        self.andor.start_measure.assert_not_called()
        self.assertEqual(body['phase'], 'acquiring')

    def test_spectrometer_stop_dark_disconnect_only_touches_spectrometer(self):
        for path in ('/api/experiment/spectrometer/stop', '/api/experiment/spectrometer/dark',
                     '/api/experiment/spectrometer/disconnect'):
            status, _ = self.request_json(path, 'POST', {})
            self.assertEqual(status, 200)
        self.spec.stop.assert_called_once()
        self.spec.capture_dark.assert_called_once()
        self.spec.disconnect.assert_called_once()
        self.energy.stop.assert_not_called()
        self.stage.stop.assert_not_called()

    def test_spectrometer_send_to_browser_contract(self):
        status, body = self.request_json('/api/experiment/spectrometer/send-to-browser', 'POST',
                                         {'name': 'fixture-run', 'all_frames': True})
        self.assertEqual(status, 200)
        self.spec.send_to_browser.assert_called_once()
        call = self.spec.send_to_browser.call_args
        self.assertIs(call.args[0], self.module.SPECTRUM_BROWSER)
        self.assertEqual(call.kwargs['name'], 'fixture-run')
        self.assertTrue(call.kwargs['all_frames'])
        self.assertTrue(body['exported'])

    def test_energy_start_pause_stop_clear_only_touches_energy(self):
        for path, body in (
            ('/api/experiment/energymeter/start', {'wavelength_nm': 500, 'mode': 'energy'}),
            ('/api/experiment/energymeter/pause', {}),
            ('/api/experiment/energymeter/stop', {}),
            ('/api/experiment/energymeter/clear', {}),
        ):
            status, _ = self.request_json(path, 'POST', body)
            self.assertEqual(status, 200)
        self.energy.start.assert_called_once()
        self.energy.pause.assert_called_once()
        self.energy.stop.assert_called_once()
        self.energy.clear.assert_called_once()
        self.spec.start_measure.assert_not_called()
        self.stage.move_xy.assert_not_called()

    def test_stage_move_and_stop_only_touches_stage(self):
        status, body = self.request_json('/api/experiment/move_xy', 'POST', {'x': 3.5, 'y': 4.5})
        self.assertEqual(status, 200)
        self.stage.move_xy.assert_called_once_with(3.5, 4.5)
        self.assertEqual(body, {'x': 3.5, 'y': 4.5})
        status, _ = self.request_json('/api/experiment/stop', 'POST', {})
        self.assertEqual(status, 200)
        self.stage.stop.assert_called_once()
        self.spec.stop.assert_not_called()
        self.energy.stop.assert_not_called()

    def test_spectrometer_sse_first_event_is_wrapped_status(self):
        payload = self.first_sse_payload('/api/experiment/spectrometer/stream')
        self.assertEqual(payload['type'], 'status')
        self.assertIn('status', payload)
        self.assertEqual(payload['status']['phase'], 'idle')

    def test_energy_sse_first_event_is_wrapped_status(self):
        payload = self.first_sse_payload('/api/experiment/energymeter/stream')
        self.assertEqual(payload['type'], 'status')
        self.assertIn('status', payload)

    def test_stage_sse_first_event_is_raw_status(self):
        payload = self.first_sse_payload('/api/experiment/stream')
        self.assertIsInstance(payload, dict)
        self.assertIn('initialized', payload)


if __name__ == '__main__':
    unittest.main()
