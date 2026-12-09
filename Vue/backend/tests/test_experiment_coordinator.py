"""一键联合采集协调器单元测试：状态机 + HTTP/SSE 路由。纯 unittest。"""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError
import http.client

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from simlibs_ui.experiment_coordinator import (
    COORDINATOR_CLOSE_SENTINEL, CoordinatorError, ExperimentCoordinator,
)


def _wait_for(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class FakeStage:
    def __init__(self):
        self.running = False
        self.paused = False
        self.lines = []
        self.stopped = False

    def init(self):
        pass

    def _validate_script_within_limits(self, lines):
        return None

    def exec(self, lines):
        self.lines = list(lines)
        self.running = True

    def stop(self):
        self.running = False
        self.stopped = True

    def read_status(self):
        return {'script_running': self.running, 'script_paused': self.paused}


class FakeSpec:
    def __init__(self):
        self.frames = 0
        self.measuring = False
        self.stopped = False

    def start_measure(self, **kwargs):
        self.measuring = True

    def stop(self):
        self.measuring = False
        self.stopped = True

    def status(self):
        return {'frames_acquired': self.frames, 'last_error': None, 'measuring': self.measuring}

    def emit_frame(self):
        self.frames += 1


class FakeEnergy:
    def __init__(self):
        self.shots = 0
        self.connected = False
        self.paused = False

    def start(self, **kwargs):
        self.connected = True

    def pause(self):
        self.paused = True

    def stop(self):
        self.connected = False

    def status(self):
        return {'shot_count': self.shots, 'connected': self.connected, 'paused': self.paused}

    def emit_shot(self):
        self.shots += 1


class FakeWatch:
    def __init__(self):
        self.count = 0

    def status(self):
        return {'imported_count': self.count}

    def import_latest(self, directory=None):
        self.count += 1
        return self.status()


class CoordinatorStateTests(unittest.TestCase):
    def setUp(self):
        self.stage = FakeStage()
        self.spec = FakeSpec()
        self.energy = FakeEnergy()
        self.watch = FakeWatch()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)

    def test_full_flow_completed(self):
        self.coord.start('G,1,0,1')
        self.assertEqual(self.coord.status()['phase'], 'waiting_spectrum')
        self.assertTrue(self.energy.connected)
        self.assertTrue(self.spec.measuring)
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.assertTrue(self.stage.running)
        self.assertEqual(self.stage.lines, ['G,1,0,1'])
        self.energy.emit_shot()
        self.stage.running = False
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'completed'))
        self.assertTrue(self.spec.stopped)
        self.assertTrue(self.energy.paused)
        self.assertEqual(self.coord.status()['spec_frames_delta'], 1)
        self.assertEqual(self.coord.status()['energy_shots_delta'], 1)

    def test_stop_is_atomic(self):
        self.coord.start('G,1,0,1')
        self.assertFalse(self.stage.stopped)
        self.coord.stop()
        self.assertEqual(self.coord.status()['phase'], 'stopped')
        self.assertTrue(self.stage.stopped)
        self.assertTrue(self.spec.stopped)
        self.assertTrue(self.energy.paused)

    def test_start_validation_and_limit(self):
        with self.assertRaises(CoordinatorError):
            self.coord.start('   ')
        self.coord.start('G,100000,0,1')  # 软限位预检由 FakeStage 不拦截，仅验证流程不崩
        self.coord.stop()

    def test_spec_start_failure_rolls_back(self):
        def boom(**kwargs):
            raise RuntimeError('spec boom')
        self.spec.start_measure = boom
        with self.assertRaises(CoordinatorError):
            self.coord.start('G,1,0,1')
        self.assertEqual(self.coord.status()['phase'], 'error')
        self.assertTrue(self.energy.paused)

    def test_spectrometer_error_stops_coordinator(self):
        self.coord.start('G,1,0,1')
        self.spec.status = lambda: {'frames_acquired': 0, 'last_error': '光谱仪采集异常'}
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'error'))
        self.assertTrue(self.energy.paused)

    def test_sse_broadcast_and_shutdown_sentinel(self):
        q = self.coord.subscribe()
        self.coord.start('G,1,0,1')
        item = q.get(timeout=3)
        self.assertIn('phase', item)
        self.coord.shutdown()
        got = None
        deadline = time.time() + 3
        while time.time() < deadline:
            try:
                if q.get(timeout=0.5) is COORDINATOR_CLOSE_SENTINEL:
                    got = True
                    break
            except Exception:
                break
        self.assertIsNotNone(got)


class _StubApiError(Exception):
    def __init__(self, status, message, code):
        self.status = status
        self.message = message
        self.code = code


class CoordinatorHttpTests(unittest.TestCase):
    def setUp(self):
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'coordinator-http-test-token'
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
        spec = importlib.util.spec_from_file_location('coordinator_http_server', ROOT / 'web' / 'server.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

        self.stage = FakeStage()
        self.spec = FakeSpec()
        self.energy = FakeEnergy()
        self.watch = FakeWatch()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)
        self._patch = patch.object(self.module, 'EXPERIMENT_COORDINATOR', self.coord)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.module.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def request(self, method, path, payload=None):
        data = json.dumps(payload).encode('utf-8') if payload is not None else None
        req = Request(self.url + path, data=data, method=method,
                      headers={'X-SimLIBS-Token': 'coordinator-http-test-token'})
        with urlopen(req, timeout=15) as response:
            return response.status, json.loads(response.read().decode('utf-8'))

    def test_start_status_stop(self):
        status, body = self.request('GET', '/api/experiment/one-click/status')
        self.assertEqual(status, 200)
        self.assertEqual(body['phase'], 'idle')
        status, body = self.request('POST', '/api/experiment/one-click/start',
                                    {'stage_script': 'G,1,0,1'})
        self.assertEqual(status, 200)
        self.assertEqual(body['phase'], 'waiting_spectrum')
        self.assertTrue(_wait_for(lambda: self.spec.measuring))
        status, body = self.request('POST', '/api/experiment/one-click/stop', {})
        self.assertEqual(status, 200)
        self.assertEqual(body['phase'], 'stopped')

    def test_sse_first_frame_and_401(self):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        conn.request('GET', '/api/experiment/one-click/stream',
                     headers={'X-SimLIBS-Token': 'coordinator-http-test-token'})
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
        req = Request(self.url + '/api/experiment/one-click/status')
        with self.assertRaises(HTTPError) as ctx:
            urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 401)


if __name__ == '__main__':
    unittest.main()
