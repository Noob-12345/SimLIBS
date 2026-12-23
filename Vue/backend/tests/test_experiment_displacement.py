# -*- coding: utf-8 -*-
"""位移传感器（松下 HG-C1100 / DAQ-280G）后端单元测试。纯 unittest，无 pytest。"""
import csv
import json
import math
import os
import tempfile
import sys
import time
import unittest
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for _path in (str(ROOT), str(ROOT / 'web')):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from simlibs_ui import experiment_displacement as ed


def _wait_for(manager, key, n, timeout=5.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = manager.status()
        if isinstance(last.get(key), int) and last[key] >= n:
            return last
        if key in ('ch1', 'ch2'):
            return last
        time.sleep(0.05)
    return last


def _make_manager(mode='single_cont', **cfg):
    tmp = tempfile.mkdtemp()
    config = ed.DisplacementConfig(data_dir=tmp)
    extra = {'rate': 48.8448} if mode == 'dual_cont' else {}
    config.update_config(dict({'mode': mode, 'smooth_window': 1}, **extra, **cfg))
    config.update_config({'port': 'COM9'})
    return ed.DisplacementManager(config=config), tmp

class _FakeSerialDAQ(ed._BaseDAQ):
    """无硬件测试桩：生成正弦 24 位 AD 字节流，替换真实 SerialDAQ280。"""

    def __init__(self, port, config=None):
        ed._BaseDAQ.__init__(self, port, config)
        self._ser = None

    def open(self):
        self._t0 = time.time()

    def close(self):
        self.stop()

    def _send_interrupt(self):
        pass

    def poll_once(self, channel, filter_samples, gain):
        t = time.time() - self._t0
        ad = ed.voltage_to_ad(2.5 + 0.1 * math.sin(t), gain)
        return ed.ad_to_voltage(ad, gain)

    def start_continuous(self, dual, channel, rate_or_filter, gain):
        self._gain = gain
        self._parser = ed.StreamParser(dual=dual)
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._gen_loop, args=(dual, rate_or_filter), daemon=True)
        self._thread.start()

    def _gen_loop(self, dual, rate_or_filter):
        interval = 1.0 / float(rate_or_filter) if rate_or_filter else 0.01
        next_t = 0.0
        while not self._stop.is_set():
            now = time.time() - self._t0
            if now >= next_t:
                ad1 = ed.voltage_to_ad(2.5 + 0.1 * math.sin(next_t), self._gain)
                if dual:
                    ad2 = ed.voltage_to_ad(2.5 + 0.2 * math.cos(next_t), self._gain)
                else:
                    ad2 = None
                chunk = bytes(((ad1 >> 16) & 0xFF, (ad1 >> 8) & 0xFF, ad1 & 0xFF))
                if ad2 is not None:
                    chunk += bytes(((ad2 >> 16) & 0xFF, (ad2 >> 8) & 0xFF, ad2 & 0xFF))
                for a1, a2 in self._parser.feed(chunk):
                    self._deliver(a1, a2)
                next_t += interval
                if next_t < now - 5 * interval:
                    next_t = now
            else:
                time.sleep(min(0.005, max(0.0, next_t - now)))


class ProtocolTests(unittest.TestCase):

    def test_command_frame(self):
        frame = ed.build_command(ed.CHANNEL_AI1, ed.MODE_SINGLE_POLL, 0xE0, 1)
        self.assertEqual(frame, bytes([0xAA, 0x01, 0x00, 0xE0, 0x00, 0x00, 0xBB]))
        frame2 = ed.build_command(ed.CHANNEL_AI1_AI2, ed.MODE_CONTINUOUS, 0x82, 4)
        self.assertEqual(frame2[0], 0xAA)
        self.assertEqual(frame2[1], 0x11)
        self.assertEqual(frame2[2], 0x02)
        self.assertEqual(frame2[4], 0x02)
        self.assertEqual(frame2[6], 0xBB)

    def test_interrupt_frame(self):
        self.assertEqual(ed.build_interrupt(), bytes([0xAA, 0x00, 0x00, 0x00, 0x00, 0x00, 0xBB]))

    def test_channel_and_filter_bytes(self):
        self.assertEqual(ed.channel_byte(1, False), 0x01)
        self.assertEqual(ed.channel_byte(2, False), 0x02)
        self.assertEqual(ed.channel_byte(1, True), 0x11)
        self.assertEqual(ed.filter_byte(30), 0xA1)
        self.assertEqual(ed.filter_samples_of(0xA1), 30)
        self.assertEqual(ed.rate_byte(98.1543, False), 0x82)
        self.assertEqual(ed.rate_byte(48.8448, True), 0x82)

    def test_invalid_protocol(self):
        with self.assertRaises(ed.ProtocolError):
            ed.build_command(0x01, 0x05, 0xE0, 1)
        with self.assertRaises(ed.ProtocolError):
            ed.build_command(0x01, 0x00, 0xE0, 3)
        with self.assertRaises(ed.ProtocolError):
            ed.filter_byte(7)
        with self.assertRaises(ed.ProtocolError):
            ed.rate_byte(123.0, False)

    def test_voltage_conversion(self):
        self.assertAlmostEqual(ed.ad_to_voltage(0), 0.0, places=6)
        self.assertAlmostEqual(ed.ad_to_voltage(ed.AD_MIDPOINT), -((ed.AD_RESOLUTION - ed.AD_MIDPOINT) / ed.AD_RESOLUTION) * 10.0, places=6)
        self.assertAlmostEqual(ed.ad_to_voltage(ed.AD_MIDPOINT - 1), ((ed.AD_MIDPOINT - 1) / ed.AD_RESOLUTION) * 10.0, places=6)
        # 中点以上为负电压
        self.assertLess(ed.ad_to_voltage(ed.AD_MIDPOINT + 100), 0)

    def test_voltage_distance_conversion(self):
        d = ed.voltage_to_distance(2.5, 0.0, 5.0, -35.0, 35.0)
        self.assertAlmostEqual(d, 0.0, places=6)
        d = ed.voltage_to_distance(5.0, 0.0, 5.0, -35.0, 35.0)
        self.assertAlmostEqual(d, 35.0, places=6)
        d = ed.voltage_to_distance(0.0, 0.0, 5.0, -35.0, 35.0)
        self.assertAlmostEqual(d, -35.0, places=6)
        self.assertTrue(ed.distance_in_range(10.0, 35.0, -35.0))
        self.assertFalse(ed.distance_in_range(40.0, 35.0, -35.0))

    def test_stream_parser_single_fragment(self):
        p = ed.StreamParser(dual=False)
        self.assertEqual(p.feed(bytes([0x00, 0x00])), [])
        self.assertEqual(p.feed(bytes([0x01])), [(1, None)])
        self.assertEqual(p.pending(), 0)

    def test_stream_parser_dual_fragment(self):
        p = ed.StreamParser(dual=True)
        self.assertEqual(p.feed(bytes([0x00, 0x00])), [])
        self.assertEqual(p.feed(bytes([0x01, 0x00, 0x00, 0x02])), [(1, 2)])

    def test_formula_safe(self):
        self.assertEqual(ed.evaluate_formula('ch1 + ch2', 1.0, 2.0, 0.5, 0.5), 3.0)
        self.assertEqual(ed.evaluate_formula('abs(ch1 - ch2)', 1.0, 4.0, 0.5, 0.5), 3.0)
        self.assertEqual(ed.evaluate_formula('(v1 + v2) * 2', 1.0, 2.0, 0.5, 0.5), 2.0)

    def test_formula_rejects_dangerous(self):
        for expr in ['__import__("os")', 'open("x")', 'ch1; os.system("ls")', 'exec("x")', 'ch1 if ch2 else ch2']:
            with self.assertRaises(ed.FormulaError):
                ed.evaluate_formula(expr, 1.0, 2.0, 0.5, 0.5)
        with self.assertRaises(ed.FormulaError):
            ed.evaluate_formula('ch1 / 0', 1.0, 2.0, 0.5, 0.5)


class ConfigTests(unittest.TestCase):

    def test_persistence_and_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ed.DisplacementConfig(data_dir=tmp)
            data = cfg.get_config()
            self.assertEqual(data['mode'], 'single_cont')
            self.assertEqual(data['rate'], 98.1543)
            self.assertEqual(data['filter'], 30)
            self.assertEqual(data['gain'], 1)
            self.assertEqual(data['smooth_window'], 1)
            self.assertEqual(data['sensor']['dual_formula'], 'ch1 + ch2')
            self.assertEqual(data['sensor']['ch1']['distance_min'], -35.0)
            self.assertEqual(data['sensor']['ch1']['distance_max'], 35.0)
            path = Path(tmp) / 'displacement_config.json'
            self.assertFalse(path.exists())
            cfg.update_config({'port': 'COM4'})
            self.assertTrue(path.is_file())
            on_disk = json.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(on_disk['rate'], 98.1543)
            self.assertEqual(on_disk['port'], 'COM4')
            reloaded = ed.DisplacementConfig(data_dir=tmp)
            self.assertEqual(reloaded.get_config()['port'], 'COM4')

    def test_update_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ed.DisplacementConfig(data_dir=tmp)
            cfg.update_config({'mode': 'dual_cont'})
            self.assertEqual(cfg.get_config()['rate'], 48.8448)
            cfg.update_config({'mode': 'dual_cont', 'channel': 2, 'rate': 48.8448, 'smooth_window': 10})
            data = cfg.get_config()
            self.assertEqual(data['mode'], 'dual_cont')
            self.assertEqual(data['channel'], 2)
            self.assertEqual(data['smooth_window'], 10)
            with self.assertRaises(ed.DisplacementError):
                cfg.update_config({'mode': 'bogus'})
            with self.assertRaises(ed.DisplacementError):
                cfg.update_config({'channel': 3})
            with self.assertRaises(ed.DisplacementError):
                cfg.update_config({'smooth_window': 7})
            with self.assertRaises(ed.DisplacementError):
                cfg.update_config({'gain': 5})
            with self.assertRaises(ed.DisplacementError):
                cfg.update_config({'rate': 123.45})
            with self.assertRaises(ed.DisplacementError):
                cfg.update_config({'sensor': {'dual_formula': '__import__("os").system("echo hi")'}})
            with self.assertRaises(ed.DisplacementError):
                cfg.update_config({'sensor': {'ch1': {'vout_min': 5.0, 'vout_max': 5.0}}})


class ManagerTests(unittest.TestCase):

    def setUp(self):
        patcher = patch.object(ed, 'SerialDAQ280', _FakeSerialDAQ)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _manager(self, mode='single_cont', **cfg):
        tmp = tempfile.mkdtemp()
        config = ed.DisplacementConfig(data_dir=tmp)
        extra = {'rate': 48.8448} if mode == 'dual_cont' else {}
        config.update_config(dict({'mode': mode, 'smooth_window': 1}, **extra, **cfg))
        config.update_config({'port': 'COM9'})
        return ed.DisplacementManager(config=config), tmp

    def test_single_cont(self):
        manager, _ = self._manager()
        self.addCleanup(manager.stop)
        manager.start()
        status = _wait_for(manager, 'sample_count', 3)
        self.assertTrue(status['running'])
        self.assertEqual(status['mode'], 'single_cont')
        self.assertGreater(len(status['history']), 0)
        self.assertIsNotNone(status['ch1']['distance_mm'])

    def test_dual_cont(self):
        manager, _ = self._manager(mode='dual_cont')
        self.addCleanup(manager.stop)
        manager.start()
        status = _wait_for(manager, 'sample_count', 3)
        self.assertEqual(status['mode'], 'dual_cont')
        self.assertIsNotNone(status['ch2']['distance_mm'])
        self.assertIsNotNone(status['formula'])

    def test_single_poll(self):
        manager, _ = self._manager(mode='single_poll')
        self.addCleanup(manager.stop)
        manager.start()
        status = _wait_for(manager, 'sample_count', 3)
        self.assertEqual(status['mode'], 'single_poll')
        self.assertGreater(len(status['history']), 0)

    def test_tare_and_reset(self):
        manager, _ = self._manager()
        self.addCleanup(manager.stop)
        manager.start()
        _wait_for(manager, 'sample_count', 3)
        raw = manager.status()['ch1']['raw_distance_mm']
        manager.tare(1)
        self.assertAlmostEqual(manager.status()['ch1']['tare_mm'], raw, places=6)
        manager.reset_tare()
        self.assertEqual(manager.status()['ch1']['tare_mm'], 0.0)
        with self.assertRaises(ed.DisplacementError):
            manager.tare('bad')

    def test_csv_raw_recording(self):
        manager, tmp = self._manager()
        self.addCleanup(manager.stop)
        out = os.path.join(tmp, 'rec')
        manager.start_recording(output_dir=out)
        manager.start()
        _wait_for(manager, 'sample_count', 3)
        manager.stop_recording()
        files = [f for f in os.listdir(out) if f.endswith('.csv')]
        self.assertEqual(len(files), 1)
        path = os.path.join(out, files[0])
        with open(path, 'rb') as fh:
            head = fh.read(3)
        self.assertEqual(head, b'\xef\xbb\xbf')
        with open(path, encoding='utf-8-sig', newline='') as fh:
            rows = list(csv.DictReader(fh))
        self.assertGreater(len(rows), 0)
        self.assertIn('time_s', rows[0])
        self.assertIn('ch1_distance_mm', rows[0])
        self.assertIn('formula', rows[0])
        # 单通道模式下 ch2 应为空
        self.assertEqual(rows[0]['ch2_distance_mm'], '')


class ProbeTests(unittest.TestCase):

    def _fake_ports(self, entries, transport='win32'):
        ports = [ed._classify_serial_port(d, desc, hw) for d, desc, hw in entries]
        ports.sort(key=ed._port_sort_key)
        rec = next((p['device'] for p in ports if p['is_ftdi']), None) or next((p['device'] for p in ports if p['is_daq280']), None)
        for p in ports:
            p['recommended'] = bool(rec and p['device'] == rec)
        return {'transport': transport, 'ports': ports, 'recommended_port': rec, 'warning': None}

    def test_bluetooth_only_ports_not_detected_as_daq280(self):
        fake = self._fake_ports([
            ('COM3', r'\Device\BthModem1', r'\Device\BthModem1'),
            ('COM4', '蓝牙链接上的标准串行 (COM4)', r'BTHENUM\{00001101}'),
        ])
        self.assertIsNone(fake['recommended_port'])
        with patch.object(ed, 'list_serial_ports', return_value=fake):
            result = ed.probe_daq280_displacement(config={'port': ''})
        self.assertEqual(result['state'], 'error')
        self.assertFalse(result['ready'])
        self.assertEqual(result['devices'], [])
        self.assertTrue(any('已忽略' in line for line in result['evidence']))

    def test_ftdi_vcp_port_detected_alongside_bluetooth(self):
        fake = self._fake_ports([
            ('COM3', r'\Device\BthModem1', r'\Device\BthModem1'),
            ('COM5', r'\Device\VCP0', r'\Device\VCP0'),
        ])
        self.assertEqual(fake['recommended_port'], 'COM5')
        with patch.object(ed, 'list_serial_ports', return_value=fake):
            result = ed.probe_daq280_displacement(config={'port': ''})
        self.assertEqual(result['state'], 'ok')
        self.assertTrue(result['ready'])
        self.assertEqual(len(result['devices']), 1)
        self.assertEqual(result['devices'][0]['device'], 'COM5')

    def test_configured_port_exists(self):
        fake = self._fake_ports([('COM5', 'USB Serial Port (COM5)', r'FTDIBUS\VID_0403+PID_6001')])
        with patch.object(ed, 'list_serial_ports', return_value=fake):
            result = ed.probe_daq280_displacement(config={'port': 'COM5'})
        self.assertEqual(result['id'], 'displacement')
        self.assertEqual(result['state'], 'ok')
        self.assertTrue(result['ready'])

    def test_configured_bluetooth_port_rejected(self):
        fake = self._fake_ports([('COM3', r'\Device\BthModem1', r'\Device\BthModem1')])
        with patch.object(ed, 'list_serial_ports', return_value=fake):
            result = ed.probe_daq280_displacement(config={'port': 'COM3'})
        self.assertEqual(result['state'], 'error')
        self.assertFalse(result['ready'])

    def test_configured_port_missing(self):
        fake = self._fake_ports([])
        with patch.object(ed, 'list_serial_ports', return_value=fake):
            result = ed.probe_daq280_displacement(config={'port': 'COM999'})
        self.assertEqual(result['state'], 'error')
        self.assertFalse(result['ready'])

    def test_manager_running_reports_ok(self):
        manager, _ = _make_manager()
        self.addCleanup(manager.stop)
        with patch.object(ed, 'SerialDAQ280', _FakeSerialDAQ):
            manager.start()
        _wait_for(manager, 'sample_count', 1)
        result = ed.probe_daq280_displacement(manager=manager)
        self.assertEqual(result['state'], 'ok')
        self.assertTrue(result['ready'])

    def test_probe_is_readonly(self):
        for _ in range(3):
            result = ed.probe_daq280_displacement(config={'port': ''})
            self.assertIsInstance(result, dict)


class MockRemovalTests(unittest.TestCase):

    def test_start_requires_port_even_with_stale_mock_config(self):
        tmp = tempfile.mkdtemp()
        config = ed.DisplacementConfig(data_dir=tmp)
        config.update_config({'mock': True})
        manager = ed.DisplacementManager(config=config)
        self.addCleanup(manager.stop)
        with self.assertRaises(ed.DisplacementError):
            manager.start()

    def test_config_ignores_stale_mock_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = ed.DisplacementConfig(data_dir=tmp)
            data = config.update_config({'mock': True, 'port': 'COM4'})
            self.assertNotIn('mock', data)
            self.assertNotIn('mock', config.get_config())

    def test_status_has_no_mock_field(self):
        manager = ed.DisplacementManager()
        self.assertNotIn('mock', manager.status())

    def test_probe_guidance_has_no_mock_text(self):
        ports = [ed._classify_serial_port('', '', '')]
        fake = {'transport': 'none', 'ports': ports, 'recommended_port': None, 'warning': None}
        with patch.object(ed, 'list_serial_ports', return_value=fake):
            result = ed.probe_daq280_displacement(config={'port': ''})
        self.assertNotIn('Mock', result['guidance'])
        self.assertNotIn('模拟模式', result['guidance'])


class ServerRouteTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'test-displacement-token'
        os.environ['SIMLIBS_DATA_DIR'] = tempfile.mkdtemp()
        import importlib.util
        from unittest.mock import MagicMock
        backend = MagicMock()
        backend.engine_status.return_value = {'local': {'ready': True, 'elements': ['H'], 'csv_count': 1, 'root': 'x', 'issues': {}, 'error': None}}
        backend.get_settings.return_value = {'python': ''}
        stub_api = MagicMock()
        stub_real = MagicMock()
        stub_real.RealBackend.return_value = backend
        sys.modules['backend_api'] = stub_api
        class _StubApiError(Exception):
            def __init__(self, status, message, code):
                super().__init__(message)
                self.status = status
                self.message = message
                self.code = code

            def to_dict(self):
                return {'error': self.code, 'message': self.message}
        stub_api.ApiError = _StubApiError
        sys.modules['real_backend'] = stub_real
        web_dir = os.path.join(str(ROOT), 'web')
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        spec = importlib.util.spec_from_file_location('displacement_route_server', os.path.join(web_dir, 'server.py'))
        cls.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.server)
        # 隔离路由测试的配置与管理器到临时目录，绝不污染工作区 data/displacement_config.json
        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls._isolated_config = ed.DisplacementConfig(data_dir=cls._tmp_dir.name)
        cls._isolated_manager = ed.DisplacementManager(config=cls._isolated_config)
        cls.server.DISPLACEMENT_CONFIG = cls._isolated_config
        cls.server.DISPLACEMENT_MANAGER = cls._isolated_manager
        cls.handler = cls.server.Handler
        cls._serial_patcher = patch.object(ed, 'SerialDAQ280', _FakeSerialDAQ)
        cls._serial_patcher.start()
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', 0), cls.handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = 'http://127.0.0.1:%d' % cls.httpd.server_port

    @classmethod
    def tearDownClass(cls):
        cls._serial_patcher.stop()
        cls._isolated_manager.shutdown()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._tmp_dir.cleanup()
        sys.modules.pop('backend_api', None)
        sys.modules.pop('real_backend', None)

    def _request(self, path, method='GET', body=None):
        url = 'http://127.0.0.1:0' + path
        data = json.dumps(body).encode('utf-8') if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header('Content-Type', 'application/json')
        req.add_header('X-SimLIBS-Token', 'test-displacement-token')
        return urllib.request.urlopen(req, timeout=5)

    def _direct(self, handler, path, body=None):
        data = json.dumps(body).encode('utf-8') if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method='POST' if body is not None else 'GET')
        req.add_header('Content-Type', 'application/json')
        req.add_header('X-SimLIBS-Token', 'test-displacement-token')
        resp = urllib.request.urlopen(req, timeout=5)
        return {'code': resp.status}, resp.read(), {}

    def test_get_status_ports_config(self):
        handler = self.handler
        status, _, hdrs = self._direct(handler, '/api/experiment/displacement/status')
        self.assertEqual(status['code'], 200)
        status, _, _ = self._direct(handler, '/api/experiment/displacement/ports')
        self.assertEqual(status['code'], 200)
        status, _, _ = self._direct(handler, '/api/experiment/displacement/config')
        self.assertEqual(status['code'], 200)
        self.assertEqual(self._isolated_config.get_config()['mode'], 'single_cont')

    def test_post_config_and_validation(self):
        handler = self.handler
        status, _, _ = self._direct(handler, '/api/experiment/displacement/config', {'smooth_window': 10})
        self.assertEqual(status['code'], 200)
        try:
            self._direct(handler, '/api/experiment/displacement/config', {'mode': 'bogus'})
            self.fail('非法配置应返回 400')
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 400)
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 400)

    def test_post_start_stop(self):
        handler = self.handler
        status, _, _ = self._direct(handler, '/api/experiment/displacement/start', {'port': 'COM9', 'mode': 'single_cont'})
        self.assertEqual(status['code'], 200)
        status, _, _ = self._direct(handler, '/api/experiment/displacement/stop', {})
        self.assertEqual(status['code'], 200)

    def test_post_start_without_port_returns_400(self):
        handler = self.handler
        self._isolated_config.update_config({'port': ''})
        try:
            self._direct(handler, '/api/experiment/displacement/start', {'mock': True})
            self.fail('未提供端口应返回 400')
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 400)

    def test_post_tare_and_recording(self):
        handler = self.handler
        self._direct(handler, '/api/experiment/displacement/start', {'port': 'COM9', 'mode': 'single_cont'})
        deadline = time.time() + 5
        while time.time() < deadline:
            st, _, _ = self._direct(handler, '/api/experiment/displacement/status')
            time.sleep(0.1)
        status, _, _ = self._direct(handler, '/api/experiment/displacement/tare', {'channel': 1})
        self.assertEqual(status['code'], 200)
        status, _, _ = self._direct(handler, '/api/experiment/displacement/recording', {'action': 'start', 'output_dir': tempfile.mkdtemp()})
        self.assertEqual(status['code'], 200)
        status, _, _ = self._direct(handler, '/api/experiment/displacement/recording', {'action': 'stop'})
        self.assertEqual(status['code'], 200)
        self._direct(handler, '/api/experiment/displacement/stop', {})

    def test_auth_required(self):
        req = urllib.request.Request(self.url + '/api/experiment/displacement/status')
        try:
            urllib.request.urlopen(req, timeout=5)
            self.fail('未带令牌应返回 401')
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 401)


class DisplacementTimeWindowTests(unittest.TestCase):
    def _manager(self, **cfg):
        tmp = tempfile.mkdtemp()
        config = ed.DisplacementConfig(data_dir=tmp)
        config.update_config(dict({'mode': 'single_cont', 'smooth_window': 1}, **cfg))
        return ed.DisplacementManager(config=config), tmp

    def _seed_history(self, manager, count, span_seconds):
        now = time.time()
        for i in range(count):
            t_abs = now - span_seconds + (span_seconds * i / max(1, count - 1))
            manager._history.append({'t': t_abs, 't_abs': t_abs, 'd1': float(i),
                                    'v1': 2.5, 'd2': None, 'v2': None, 'formula': None})

    def test_default_time_window_and_options(self):
        manager, _ = self._manager()
        status = manager.status()
        self.assertEqual(status['time_window_s'], 30.0)
        self.assertEqual(status['options']['time_windows'], [5, 10, 30, 60, 120, 300])

    def test_update_config_clamps_and_validates_time_window(self):
        manager, _ = self._manager()
        manager.update_config({'time_window_s': 0.5})
        self.assertEqual(manager.status()['time_window_s'], 1.0)
        manager.update_config({'time_window_s': 400})
        self.assertEqual(manager.status()['time_window_s'], 300.0)
        with self.assertRaises(ed.DisplacementError):
            manager._config.update_config({'time_window_s': 'abc'})

    def test_visible_history_respects_window(self):
        manager, _ = self._manager(time_window_s=30)
        self._seed_history(manager, 41, 40.0)
        visible = manager._visible_history_locked()
        self.assertGreater(len(visible), 0)
        self.assertLessEqual(visible[-1]['t'] - visible[0]['t'], 30.0 + 1e-6)
        manager.update_config({'time_window_s': 5})
        visible5 = manager._visible_history_locked()
        self.assertLessEqual(visible5[-1]['t'] - visible5[0]['t'], 5.0 + 1e-6)
        self.assertLessEqual(len(visible5), ed._STATUS_HISTORY_MAX)

    def test_switching_window_keeps_buffer_and_changes_span(self):
        manager, _ = self._manager(time_window_s=30)
        self._seed_history(manager, 41, 40.0)
        buffer_len = len(manager._history)
        wide = manager.status()['history']
        self.assertGreater(len(wide), 0)
        manager.update_config({'time_window_s': 5})
        narrow = manager.status()['history']
        self.assertLessEqual(narrow[-1]['t'] - narrow[0]['t'], 5.0 + 1e-6)
        self.assertEqual(len(manager._history), buffer_len)

    def test_old_data_retained_beyond_5s(self):
        manager, _ = self._manager(time_window_s=30)
        now = time.time()
        manager._history.append({'t': now - 20.0, 't_abs': now - 20.0, 'd1': 1.0,
                                 'v1': 2.5, 'd2': None, 'v2': None, 'formula': None})
        manager._history.append({'t': now, 't_abs': now, 'd1': 2.0,
                                 'v1': 2.5, 'd2': None, 'v2': None, 'formula': None})
        visible = manager._visible_history_locked()
        self.assertEqual(len(visible), 2)

    def test_pump_once_retains_data_older_than_5s(self):
        manager, _ = self._manager(time_window_s=30)
        manager.smooth_window = 1
        now = time.time()
        manager._history.append({'t': now - 20.0, 't_abs': now - 20.0, 'd1': 1.0,
                                 'v1': 2.5, 'd2': None, 'v2': None, 'formula': None})

        class _StubDriver(object):
            def drain(self):
                return [ed.Sample(t=now, ad1=0, v1=2.5, d1=2.0)]

        manager._driver = _StubDriver()
        manager._pump_once()
        self.assertEqual(len(manager._history), 2)
        self.assertAlmostEqual(manager._history[0]['t_abs'], now - 20.0, places=3)

    def test_downsampled_visible_history_spans_full_window(self):
        self.assertIn('time_window_s', ed.DEFAULT_CONFIG)
        self.assertNotIn('time_window_s', ed.DEFAULT_CONFIG['sensor'])
        manager, _ = self._manager(time_window_s=60)
        manager.update_config({'time_window_s': 60})
        self._seed_history(manager, 2400, 60.0)
        visible = manager.status()['history']
        self.assertLessEqual(len(visible), ed._STATUS_HISTORY_MAX)
        self.assertGreater(len(visible), 100)
        self.assertAlmostEqual(visible[0]['t'], manager._history[0]['t'], places=4)
        self.assertAlmostEqual(visible[-1]['t'], manager._history[-1]['t'], places=4)


if __name__ == '__main__':
    unittest.main()

