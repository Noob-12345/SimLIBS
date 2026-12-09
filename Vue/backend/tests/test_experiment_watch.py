"""Avantes 热目录联动（方案 A）后端单元测试（纯 unittest，零 pytest）。

覆盖：BrowserStore.ingest_bytes（CSV / AVS82 raw8 / 路径拒绝）、HotFolderWatcher
（基线不倒灌、写入稳定性门禁、忽略规则、坏文件不阻塞、import_latest、配置持久化、
shutdown 哨兵）、server.py 真实 Handler 鉴权与 /api/experiment/watch/* 全链路 + SSE。

运行：python -m unittest discover -s Vue/backend/tests -p test_experiment_watch.py -v
"""
import importlib.util
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from simlibs_ui.experiment_watch import (  # noqa: E402
    WATCH_CLOSE_SENTINEL, HotFolderWatcher, WatchError,
)
from simlibs_ui.spectrum_browser import BrowserStore  # noqa: E402


def _ava_soft_csv():
    """AvaSoft 8 风格 CSV：6 行表头 + 波长/强度数据。"""
    return (
        'Filename-->	sample.csv\n'
        'Date:	2026-12-08\n'
        'Instrument:	AvaSpec-ULS2048CL-EVO\n'
        'Scan mode:	reflection\n'
        'Integration time (ms):	10\n'
        'Averages:	1\n'
        'wavelength (nm),intensity\n'
        '200.0,1.0\n'
        '201.0,2.0\n'
        '202.0,3.0\n'
    )


def _build_avs82():
    """构造合法 AVS82 二进制（1 通道、3 节点、x 已校准 nm）。"""
    count = 3
    block = 312 + count * 16
    total = 6 + block + 10
    data = bytearray(total)
    data[0:5] = b'AVS82'
    data[5] = 1
    struct.pack_into('<I', data, 6, block)
    data[10] = 0
    data[11] = 0
    data[14:24] = b'SN000001\0\0'
    struct.pack_into('<HH', data, 89, 0, count - 1)
    struct.pack_into('<f', data, 93, 10.0)
    struct.pack_into('<I', data, 97, 0)
    struct.pack_into('<I', data, 101, 1)
    arrays = ([100.0, 101.0, 102.0], [1.0, 2.0, 3.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0])
    pos = 328
    for part in arrays:
        for value in part:
            struct.pack_into('<f', data, pos, value)
            pos += 4
    return bytes(data)


BAD_CSV = 'wavelength (nm),intensity\nabc,def\n'


class IngestBytesTests(unittest.TestCase):
    """BrowserStore.ingest_bytes：CSV / raw8 可入库，call() 仍拒绝任意路径。"""

    def test_csv_ingest_and_conversion_snapshot(self):
        store = BrowserStore()
        result = store.ingest_bytes('ava.csv', _ava_soft_csv().encode('utf-8'))
        key = result['info']['document']
        self.assertRegex(key, '^[0-9a-f]{32}$')
        self.assertEqual(result['info']['name'], 'ava.csv')
        self.assertEqual(result['selection']['unit'], 'nm')
        self.assertEqual(result['selection']['ys'], ['1'])
        self.assertEqual(len(result['measurement']['xs']), 3)
        snapshots = store.conversion_snapshot([key])
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0]['name'], 'ava.csv')
        self.assertIsNotNone(snapshots[0]['selection'])

    def test_raw8_ingest(self):
        store = BrowserStore()
        result = store.ingest_bytes('shot.raw8', _build_avs82())
        key = result['info']['document']
        self.assertRegex(key, '^[0-9a-f]{32}$')
        self.assertEqual(result['selection']['frame'], '0')
        self.assertEqual(result['selection']['curves'], ['scope'])
        self.assertEqual(result['measurement']['unit'], 'nm')
        self.assertEqual(len(result['measurement']['xs']), 3)
        self.assertIsNotNone(store.documents[key][1].get('_selection'))

    def test_call_still_rejects_path(self):
        store = BrowserStore()
        with self.assertRaises(ValueError):
            store.call('import', {'path': 'C:/x/y.csv'}, {})


class WatcherTests(unittest.TestCase):
    """HotFolderWatcher：基线、稳定性门禁、忽略规则、坏文件、import_latest、配置、shutdown。"""

    def _make_watcher(self, data_dir):
        return HotFolderWatcher(BrowserStore(), poll_interval=0.05,
                                stable_ticks=2, data_dir=data_dir)

    def _wait_import(self, watcher, name=None, timeout=6.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = watcher.status()
            if name is None:
                if st['imported_count'] >= 1:
                    return st
            elif st['last_file'] == name:
                return st
            time.sleep(0.02)
        return watcher.status()

    def test_start_records_baseline_no_backfill(self):
        with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as watch:
            watcher = self._make_watcher(data)
            (Path(watch) / 'old.csv').write_text(_ava_soft_csv(), encoding='utf-8')
            st = watcher.start(watch)
            self.assertTrue(st['watching'])
            self.assertEqual(st['imported_count'], 0)
            self.assertIsNone(st['last_file'])
            time.sleep(0.3)
            self.assertEqual(watcher.status()['imported_count'], 0)
            watcher.shutdown()

    def test_new_csv_auto_imported_after_stable(self):
        with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as watch:
            watcher = self._make_watcher(data)
            watcher.start(watch)
            (Path(watch) / 'new.csv').write_text(_ava_soft_csv(), encoding='utf-8')
            st = self._wait_import(watcher, 'new.csv')
            self.assertEqual(st['last_file'], 'new.csv')
            self.assertEqual(st['imported_count'], 1)
            self.assertIsNone(st['last_error'])
            watcher.shutdown()

    def test_new_raw8_auto_imported(self):
        with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as watch:
            watcher = self._make_watcher(data)
            watcher.start(watch)
            (Path(watch) / 'shot.raw8').write_bytes(_build_avs82())
            st = self._wait_import(watcher, 'shot.raw8')
            self.assertEqual(st['last_file'], 'shot.raw8')
            self.assertEqual(st['imported_count'], 1)
            watcher.shutdown()

    def test_continuously_written_file_not_imported_midway(self):
        with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as watch:
            watcher = HotFolderWatcher(BrowserStore(), poll_interval=0.2,
                                      stable_ticks=2, data_dir=data)
            watcher.start(watch)
            path = Path(watch) / 'live.csv'
            path.write_text('wavelength (nm),intensity\n', encoding='utf-8')
            for i in range(1, 8):
                time.sleep(0.03)
                rows = ''.join(f'{200 + j}.0,{v}.0\n' for j, v in enumerate(range(1, i + 1)))
                path.write_text('wavelength (nm),intensity\n' + rows, encoding='utf-8')
                self.assertEqual(watcher.status()['imported_count'], 0)
            st = self._wait_import(watcher, 'live.csv')
            self.assertEqual(st['last_file'], 'live.csv')
            watcher.shutdown()

    def test_ignores_tmp_lock_unknown_empty(self):
        with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as watch:
            watcher = self._make_watcher(data)
            watcher.start(watch)
            (Path(watch) / 'good.csv').write_text(_ava_soft_csv(), encoding='utf-8')
            (Path(watch) / 'draft.tmp').write_text(_ava_soft_csv(), encoding='utf-8')
            (Path(watch) / '~$lock.csv').write_text(_ava_soft_csv(), encoding='utf-8')
            (Path(watch) / 'notes.txt').write_text('hello', encoding='utf-8')
            (Path(watch) / 'empty.csv').write_text('', encoding='utf-8')
            st = self._wait_import(watcher, 'good.csv')
            self.assertEqual(st['last_file'], 'good.csv')
            self.assertEqual(st['imported_count'], 1)
            watcher.shutdown()

    def test_bad_file_records_error_and_continues(self):
        with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as watch:
            watcher = self._make_watcher(data)
            watcher.start(watch)
            (Path(watch) / 'bad.csv').write_text(BAD_CSV, encoding='utf-8')
            time.sleep(0.3)
            st = watcher.status()
            self.assertIsNotNone(st['last_error'])
            self.assertIn('bad.csv', st['last_error'])
            self.assertEqual(st['imported_count'], 0)
            (Path(watch) / 'good.csv').write_text(_ava_soft_csv(), encoding='utf-8')
            st = self._wait_import(watcher, 'good.csv')
            self.assertEqual(st['last_file'], 'good.csv')
            self.assertEqual(st['imported_count'], 1)
            watcher.shutdown()

    def test_import_latest(self):
        with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as watch:
            watcher = self._make_watcher(data)
            (Path(watch) / 'a.csv').write_text(_ava_soft_csv(), encoding='utf-8')
            time.sleep(0.05)
            (Path(watch) / 'b.csv').write_text(_ava_soft_csv(), encoding='utf-8')
            result = watcher.import_latest(watch)
            self.assertEqual(result['file'], 'b.csv')
            self.assertEqual(result['status']['imported_count'], 1)
            self.assertIn('payload', result)
            with self.assertRaises(WatchError):
                watcher.import_latest(str(Path(watch).parent))

    def test_import_latest_corrupt_file_raises_watch_error(self):
        with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as watch:
            watcher = self._make_watcher(data)
            (Path(watch) / 'bad.csv').write_text(BAD_CSV, encoding='utf-8')
            with self.assertRaises(WatchError):
                watcher.import_latest(watch)
            watcher.shutdown()

    def test_config_persistence_reload(self):
        with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as watch:
            watcher = self._make_watcher(data)
            watcher.start(watch)
            cfg = Path(data) / 'watch_config.json'
            self.assertTrue(cfg.is_file())
            self.assertEqual(json.loads(cfg.read_text(encoding='utf-8'))['directory'], watch)
            reloaded = self._make_watcher(data)
            # 启动重载持久化目录：__init__ 已回填 _directory（路径仍存在）。
            self.assertEqual(reloaded._directory, Path(watch).resolve())
            self.assertEqual(reloaded._load_config(), watch)
            st = reloaded.start(None)   # 重载目录
            self.assertTrue(st['watching'])
            self.assertEqual(st['directory'], watch)
            watcher.shutdown()
            reloaded.shutdown()

    def test_shutdown_stops_thread_and_sentinel(self):
        with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as watch:
            watcher = self._make_watcher(data)
            watcher.start(watch)
            q = watcher.subscribe()
            watcher.shutdown()
            deadline = time.monotonic() + 2
            sentinel = None
            while time.monotonic() < deadline:
                item = q.get(timeout=0.5)
                if item is WATCH_CLOSE_SENTINEL:
                    sentinel = item
                    break
            self.assertIs(sentinel, WATCH_CLOSE_SENTINEL)
            self.assertIsNone(watcher._poll_thread)
            self.assertFalse(watcher.status()['watching'])

    def test_validate_directory_rejects(self):
        watcher = self._make_watcher(tempfile.mkdtemp())
        for bad in ('', 'https://x/y', 'relative/dir', 'C:/does-not-exist-xyz'):
            with self.assertRaises(WatchError):
                watcher._validate_directory(bad)


class WatchApiTests(unittest.TestCase):
    """server.py 真实 Handler：鉴权 + /api/experiment/watch/* 全链路 + SSE。"""

    _module = None

    def setUp(self):
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'test-token'
        self.backend = Mock()
        self.backend.engine_status.return_value = {'engine_label': 'mock'}
        if WatchApiTests._module is None:
            spec = importlib.util.spec_from_file_location(
                'watch_server', BACKEND_DIR / 'web' / 'server.py')
            web_dir = str(BACKEND_DIR / 'web')
            if web_dir not in sys.path:
                sys.path.insert(0, web_dir)
            with patch.dict('sys.modules', {'real_backend': Mock()}):
                WatchApiTests._module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(WatchApiTests._module)
        self.module = WatchApiTests._module
        self.module.BACKEND = self.backend
        self._tmp = tempfile.TemporaryDirectory()
        self._watcher = self.module.HOT_FOLDER_WATCHER
        self._orig_data_dir = self._watcher._data_dir
        self._orig_config = self._watcher._config_path
        self._watcher._data_dir = Path(self._tmp.name)
        self._watcher._config_path = self._watcher._data_dir / 'watch_config.json'
        self._watcher.shutdown()
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.module.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = 'http://127.0.0.1:%d' % self.server.server_port

    def tearDown(self):
        self._watcher._data_dir = self._orig_data_dir
        self._watcher._config_path = self._orig_config
        self._watcher.shutdown()
        self._tmp.cleanup()

    def _headers(self, token='test-token', origin=None):
        headers = {'Content-Type': 'application/json'}
        if token is not None:
            headers['X-SimLIBS-Token'] = token
        if origin is not None:
            headers['Origin'] = origin
        return headers

    def _request(self, method, path, body=None, **header_kw):
        data = json.dumps(body).encode('utf-8') if body is not None else None
        request = Request(self.url + path, data=data, headers=self._headers(**header_kw), method=method)
        try:
            with urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode('utf-8'))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode('utf-8'))

    def test_missing_token_returns_401(self):
        status, body = self._request('GET', '/api/experiment/watch/status', token=None)
        self.assertEqual(status, 401)
        self.assertIn('error', body)

    def test_untrusted_origin_returns_403(self):
        status, body = self._request('GET', '/api/experiment/watch/status', origin='http://evil.example')
        self.assertEqual(status, 403)

    def test_status_start_stop_import_latest_routes(self):
        with tempfile.TemporaryDirectory() as watch:
            status, body = self._request('GET', '/api/experiment/watch/status')
            self.assertEqual(status, 200)
            self.assertFalse(body['watching'])

            status, body = self._request('POST', '/api/experiment/watch/start', {'directory': watch})
            self.assertEqual(status, 200)
            self.assertTrue(body['watching'])

            status, body = self._request('POST', '/api/experiment/watch/import-latest', {'directory': watch})
            self.assertEqual(status, 400)
            self.assertEqual(body['error']['code'], 'watch_error')

            (Path(watch) / 's.csv').write_text(_ava_soft_csv(), encoding='utf-8')
            status, body = self._request('POST', '/api/experiment/watch/import-latest', {'directory': watch})
            self.assertEqual(status, 200)
            self.assertEqual(body['file'], 's.csv')

            status, body = self._request('POST', '/api/experiment/watch/stop', {})
            self.assertEqual(status, 200)
            self.assertFalse(body['watching'])

    def test_import_latest_corrupt_file_http_400(self):
        with tempfile.TemporaryDirectory() as watch:
            status, body = self._request('POST', '/api/experiment/watch/start', {'directory': watch})
            self.assertEqual(status, 200)
            (Path(watch) / 'bad.csv').write_text(BAD_CSV, encoding='utf-8')
            status, body = self._request('POST', '/api/experiment/watch/import-latest', {'directory': watch})
            self.assertEqual(status, 400)
            self.assertEqual(body['error']['code'], 'watch_error')

    def test_stream_initial_and_spectrum_push(self):
        with tempfile.TemporaryDirectory() as watch:
            frames = []

            def reader():
                request = Request(self.url + '/api/experiment/watch/stream', headers=self._headers())
                with urlopen(request, timeout=30) as response:
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline:
                        line = response.readline().decode('utf-8')
                        if not line:
                            break
                        if line.startswith('data:'):
                            frames.append(json.loads(line[5:].strip()))
                            if any(f.get('type') == 'spectrum' for f in frames):
                                return

            thread = threading.Thread(target=reader, daemon=True)
            thread.start()
            time.sleep(0.3)
            self._request('POST', '/api/experiment/watch/start', {'directory': watch})
            (Path(watch) / 's.csv').write_text(_ava_soft_csv(), encoding='utf-8')
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not any(f.get('type') == 'spectrum' for f in frames):
                time.sleep(0.05)
            self.assertTrue(any(f.get('type') == 'spectrum' for f in frames))
            self.assertEqual(frames[0]['type'], 'status')
            spec = next(f for f in frames if f.get('type') == 'spectrum')
            self.assertEqual(spec['file'], 's.csv')
            self.assertIn('payload', spec)
            thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
