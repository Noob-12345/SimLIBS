# -*- coding: utf-8 -*-
"""一键联合采集实验数据导出单元测试：3 表 .xlsx 工作簿 + 导出端点。纯 unittest。"""
import importlib.util
import io
import json
import sys
import tempfile
import threading
import time
import unittest
import zipfile
import xml.etree.ElementTree as ET
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from simlibs_ui.experiment_export import (
    build_one_click_export_xlsx, build_xlsx,
)

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


class FakeCoordinator:
    def __init__(self, stage_params=None, script='G,1,0,1', stats=None,
                 timeline=None, polled=None, last_x=1.0, last_y=2.0):
        self._stage_params = stage_params or {
            'x_speed': 2.0, 'y_speed': 1.0, 'x_acc': 10.0, 'y_acc': 10.0,
        }
        self._last_stage_script = script
        self._last_stage_x = last_x
        self._last_stage_y = last_y
        self._polled = polled or []
        self._timeline = timeline or []
        self._stats = stats
        self._active = False

    def status(self):
        return {
            'phase': 'stopped', 'active': self._active, 'busy': False,
            'started_at': 1000.0, 'stage_started_at': 1000.0, 'ended_at': 1010.0,
            'message': '一键联合采集完成',
            'stage_start_x': 0.0, 'stage_start_y': 0.0,
            'spec_frames_delta': 3,
        }

    def get_displacement_stats(self, spec_run_id=None):
        return self._stats

    def get_motion_timeline(self):
        return list(self._timeline)


class FakeSpectrometer:
    def __init__(self, frames=None, wavelengths=None, applied=None, run_id='run-1'):
        self.run_id = run_id
        self.wavelengths = wavelengths or [500.0, 501.0, 502.0]
        self._applied = applied or {
            'mode': 'libs', 'trigger_mode': 'hardware', 'trigger_edge': 'rising',
            'integration_time_ms': 12.5, 'delay_us': 500.0, 'averages': 3,
            'frame_interval_ms': 100.0, 'subtract_dark': True,
        }
        self._frames = list(frames) if frames is not None else [
            {'index': 1, 'acquired_at': 1001.0, 'saturated': False,
             'intensities': [10.0, 20.0, 30.0], 'dark_intensities': [1.0, 1.0, 1.0]},
            {'index': 2, 'acquired_at': 1002.0, 'saturated': True,
             'intensities': [40.0, 50.0, 60.0], 'dark_intensities': [1.0, 1.0, 1.0]},
        ]

    def status(self):
        return {
            'run_id': self.run_id, 'frames_acquired': len(self._frames),
            'frame_count': 3, 'driver': 'Avantes', 'model': 'AvaSpec-ULS2048',
            'serial_number': 'SN-1', 'pixel_count': 2048,
            'wavelength_nm_min': 500.0, 'wavelength_nm_max': 502.0,
            'wavelength_range_nm': [500.0, 502.0],
            'applied_settings': self._applied,
        }

    def read_latest(self):
        return {'run_id': self.run_id, 'wavelengths': self.wavelengths,
                'dark_intensities': [1.0, 1.0, 1.0], 'applied_settings': self._applied,
                'latest_frame': self._frames[-1]}

    def preview_frames(self, run_id=None, after=0, limit=256):
        return list(self._frames)


class FakeEnergy:
    def __init__(self, history=None):
        self._history = history if history is not None else [
            {'value': 2.0, 'timestamp': 1001.5, 'spec_frame_index': 1,
             'spec_sub_shot_index': 1, 'stage_x': 0.5, 'stage_y': 0.0,
             'displacement_mm': 0.1, 'displacement_ch2_mm': None,
             'match_basis': 'sequence'},
            {'value': 4.0, 'timestamp': 1002.5, 'spec_frame_index': 2,
             'spec_sub_shot_index': 2, 'stage_x': 1.0, 'stage_y': 0.0,
             'displacement_mm': 0.2, 'displacement_ch2_mm': 0.3,
             'match_basis': 'sequence'},
        ]

    def status(self):
        return {
            'model': 'QE8', 'serial_number': 'SN-E1', 'sensor_name': 'sensor',
            'mode': 'energy', 'unit': 'mJ', 'wavelength_nm': 1064.0,
            'range_value': 2.0, 'range_current': 2.0, 'trigger_threshold': 50.0,
            'avg_count': 3, 'association_basis': 'sequence',
            'shot_count': 2, 'expected_shots': 6, 'mean': 3.0, 'std': 1.41421356,
            'rsd': 47.140452, 'min': 2.0, 'max': 4.0,
            'history': list(self._history),
        }


class FakeDisplacement:
    def __init__(self, samples=None, config=None, running=True):
        self._samples = samples if samples is not None else [
            (1000.5, 0.1, 0.1, 0.5, None, None, None, 'ch1'),
            (1000.8, 0.2, 0.2, 0.6, None, None, None, 'ch1'),
            (1001.5, 0.3, 0.3, 0.7, None, None, None, 'ch1'),
        ]
        self._config = config or {
            'port': 'COM9', 'mode': 'single_cont', 'rate': 98.1543, 'filter': 30,
            'smooth_window': 1, 'sensor': {
                'ch1': {'vout_min': 0.0, 'vout_max': 5.0, 'distance_min': -35.0,
                        'distance_max': 35.0, 'upper_limit': 35.0, 'lower_limit': -35.0},
                'ch2': {'vout_min': 0.0, 'vout_max': 5.0, 'distance_min': -35.0,
                        'distance_max': 35.0, 'upper_limit': 35.0, 'lower_limit': -35.0},
                'dual_formula': 'ch1 + ch2',
            },
        }
        self._running = running

    def status(self):
        return {'running': self._running, 'port': self._config.get('port'),
                'mode': self._config.get('mode'), 'rate': self._config.get('rate'),
                'filter': self._config.get('filter'),
                'smooth_window': self._config.get('smooth_window'),
                'ch1': {'distance_mm': 0.2, 'tare_mm': 0.0},
                'ch2': {'distance_mm': None, 'tare_mm': 0.0}}

    def get_config(self):
        return json.loads(json.dumps(self._config))

    def get_history_range_full(self, start_ts, end_ts=None):
        return list(self._samples)


def _sheet_rows(zip_bytes, part):
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        xml_bytes = archive.read(part)
    root = ET.fromstring(xml_bytes)
    rows = []
    for row in root.findall('m:sheetData/m:row', NS):
        values = []
        for cell in row.findall('m:c', NS):
            inline = cell.find('m:is/m:t', NS)
            if inline is not None:
                values.append(inline.text or '')
                continue
            value = cell.find('m:v', NS)
            if value is None:
                values.append('')
            else:
                text = value.text or ''
                try:
                    values.append(float(text))
                except ValueError:
                    values.append(text)
        rows.append(values)
    return rows


class _StubApiError(Exception):
    def __init__(self, status, message, code):
        self.status = status
        self.message = message
        self.code = code

    def to_dict(self):
        return {'error': {'code': self.code, 'message': self.message}}


class ExportWorkbookTests(unittest.TestCase):
    def setUp(self):
        self.stats = {
            'overall': {'count': 2, 'std_mm': 0.0707106781, 'mean_mm': 0.15,
                        'min_mm': 0.1, 'max_mm': 0.2},
            'x': {'count': 2, 'std_mm': 0.0707106781, 'mean_mm': 0.15,
                  'min_mm': 0.1, 'max_mm': 0.2},
            'y': {'count': 0, 'std_mm': None, 'mean_mm': None,
                  'min_mm': None, 'max_mm': None},
            'spec_run_id': 'run-1',
        }
        self.timeline = [
            (1000.0, 0.0, 0.0, False, False),
            (1000.6, 1.0, 0.0, True, False),
            (1001.2, 1.0, 2.0, False, True),
        ]
        self.coordinator = FakeCoordinator(stats=self.stats, timeline=self.timeline)
        self.spectrometer = FakeSpectrometer()
        self.energymeter = FakeEnergy()
        self.displacement = FakeDisplacement()

    def test_workbook_structure_and_sheet_names(self):
        filename, data = build_one_click_export_xlsx(
            self.coordinator, self.spectrometer, self.energymeter,
            None, self.displacement)
        self.assertTrue(filename.endswith('.xlsx'))
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            self.assertIn('[Content_Types].xml', names)
            self.assertIn('_rels/.rels', names)
            self.assertIn('xl/workbook.xml', names)
            self.assertIn('xl/_rels/workbook.xml.rels', names)
            self.assertIn('xl/styles.xml', names)
            self.assertIn('xl/worksheets/sheet1.xml', names)
            self.assertIn('xl/worksheets/sheet2.xml', names)
            self.assertIn('xl/worksheets/sheet3.xml', names)
            workbook = archive.read('xl/workbook.xml').decode('utf-8')
        self.assertIn('name="Spectrometer"', workbook)
        self.assertIn('name="EnergyMeter"', workbook)
        self.assertIn('name="StageAndDisplacement"', workbook)

    def test_spectrometer_sheet_content(self):
        _, data = build_one_click_export_xlsx(
            self.coordinator, self.spectrometer, self.energymeter,
            None, self.displacement)
        rows = _sheet_rows(data, 'xl/worksheets/sheet1.xml')
        joined = json.dumps(rows, ensure_ascii=False)
        self.assertIn('积分时间 (ms)', joined)
        self.assertIn('12.5', joined)
        self.assertIn('触发模式', joined)
        self.assertIn('hardware', joined)
        # 全分辨率波长列 + Frame 1/2 列 + Dark 列
        header = None
        for row in rows:
            if row and row[0] == '波长 (nm)':
                header = row
                break
        self.assertIsNotNone(header)
        self.assertIn('Frame 1 (counts)', header)
        self.assertIn('Frame 2 (counts)', header)
        self.assertIn('Dark (counts)', header)
        data_row = next(r for r in rows if r and r[0] == 500.0)
        self.assertEqual(data_row[1:4], [10.0, 40.0, 1.0])
        # 逐帧元数据行
        frame_rows = [r for r in rows
                     if r and isinstance(r[0], (int, float)) and not isinstance(r[0], bool) and r[0] in (1, 2)]
        self.assertEqual([r[0] for r in frame_rows], [1.0, 2.0])
        self.assertIn(1.0, [r[2] for r in frame_rows if len(r) > 2])  # 框 2 饱和

    def test_energymeter_sheet_content(self):
        _, data = build_one_click_export_xlsx(
            self.coordinator, self.spectrometer, self.energymeter,
            None, self.displacement)
        rows = _sheet_rows(data, 'xl/worksheets/sheet2.xml')
        joined = json.dumps(rows, ensure_ascii=False)
        self.assertIn('平均值', joined)
        self.assertIn('样本标准差', joined)
        self.assertIn('RSD (%)', joined)
        self.assertIn('2.0', joined)      # mean
        self.assertIn('47.140452', joined)  # rsd
        # 逐发行：连续帧号与坐标
        shot_rows = [r for r in rows if r and isinstance(r[0], (int, float)) and r[0] >= 1]
        self.assertGreaterEqual(len(shot_rows), 2)
        self.assertEqual([r[0] for r in shot_rows[:2]], [1, 2])
        self.assertEqual(shot_rows[0][5], 1)   # Spec Frame #
        self.assertEqual(shot_rows[0][6], 1)   # Sub-Shot #
        self.assertEqual(shot_rows[0][7], 0.5)  # Stage X
        self.assertEqual(shot_rows[1][10], 0.3)  # Displacement CH2
        self.assertIn('sequence', json.dumps(rows, ensure_ascii=False))

    def test_stage_displacement_sheet_content(self):
        _, data = build_one_click_export_xlsx(
            self.coordinator, self.spectrometer, self.energymeter,
            None, self.displacement)
        rows = _sheet_rows(data, 'xl/worksheets/sheet3.xml')
        joined = json.dumps(rows, ensure_ascii=False)
        self.assertIn('x_speed', joined)
        self.assertIn('2.0', joined)
        self.assertIn('起始坐标 X (mm)', joined)
        self.assertIn('执行的 stage_lines 脚本', joined)
        self.assertIn('传感器型号', joined)
        self.assertIn('HG-C1100 · DAQ-280G', joined)
        self.assertIn('双通道公式', joined)
        self.assertIn('ch1 + ch2', joined)
        self.assertIn('总体 标准差 (mm)', joined)
        self.assertIn('X 轴运动 标准差 (mm)', joined)
        self.assertIn('Y 轴运动 标准差 (mm)', joined)
        # 对齐后的位移行：Sample # / Motion Axis / CH1 距离
        sample_rows = [r for r in rows if r and isinstance(r[0], (int, float)) and r[0] >= 1]
        self.assertGreaterEqual(len(sample_rows), 2)
        self.assertEqual([r[0] for r in sample_rows[:2]], [1, 2])
        self.assertIn('X', [r[5] for r in sample_rows])
        self.assertIn('Y', [r[5] for r in sample_rows])
        self.assertEqual(sample_rows[0][6], 0.1)  # CH1 Distance
        self.assertEqual(sample_rows[0][3], 0.0)  # Stage X at t=1000.5 -> timeline[0] x=0.0
        self.assertEqual(sample_rows[1][3], 1.0)  # Stage X at t=1000.8 -> timeline[1] x=1.0
        self.assertEqual(sample_rows[2][3], 1.0)  # Stage X at t=1001.5 -> timeline[2] x=1.0

    def test_graceful_without_energy_and_displacement(self):
        empty_energy = FakeEnergy(history=[])
        empty_displacement = FakeDisplacement(samples=[], running=False)
        _, data = build_one_click_export_xlsx(
            self.coordinator, self.spectrometer, empty_energy,
            None, empty_displacement)
        rows2 = _sheet_rows(data, 'xl/worksheets/sheet2.xml')
        joined2 = json.dumps(rows2, ensure_ascii=False)
        self.assertIn('本轮未启用或无能量计数据', joined2)
        rows3 = _sheet_rows(data, 'xl/worksheets/sheet3.xml')
        joined3 = json.dumps(rows3, ensure_ascii=False)
        self.assertIn('本轮未启用或无位移传感器数据', joined3)

    def test_value_error_when_nothing_to_export(self):
        empty_spec = FakeSpectrometer(frames=[])
        empty_energy = FakeEnergy(history=[])
        empty_displacement = FakeDisplacement(samples=[], running=False)
        coordinator = FakeCoordinator(stats=None, timeline=[])
        with self.assertRaises(ValueError):
            build_one_click_export_xlsx(coordinator, empty_spec, empty_energy,
                                       None, empty_displacement)


class ExportEndpointTests(unittest.TestCase):
    def setUp(self):
        os_environ_token = None
        import os
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'export-test-token'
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
        spec = importlib.util.spec_from_file_location('export_http_server', ROOT / 'web' / 'server.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

        self.coordinator = FakeCoordinator(stats=None, timeline=[])
        self.spectrometer = FakeSpectrometer(frames=[])
        self.energymeter = FakeEnergy(history=[])
        self.displacement = FakeDisplacement(samples=[], running=False)
        self._patches = [
            patch.object(self.module, 'EXPERIMENT_COORDINATOR', self.coordinator),
            patch.object(self.module, 'SPECTROMETER_MANAGER', self.spectrometer),
            patch.object(self.module, 'ENERGYMETER_MANAGER', self.energymeter),
            patch.object(self.module, 'STAGE_MANAGER', MagicMock()),
            patch.object(self.module, 'DISPLACEMENT_MANAGER', self.displacement),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.module.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = 'http://127.0.0.1:%d' % self.server.server_port

    def test_export_empty_returns_400(self):
        req = Request(self.url + '/api/experiment/one-click/export', data=b'{}',
                      method='POST', headers={'X-SimLIBS-Token': 'export-test-token'})
        with self.assertRaises(HTTPError) as ctx:
            urlopen(req, timeout=15)
        self.assertEqual(ctx.exception.code, 400)

    def test_export_active_returns_400(self):
        self.coordinator._active = True
        req = Request(self.url + '/api/experiment/one-click/export', data=b'{}',
                      method='POST', headers={'X-SimLIBS-Token': 'export-test-token'})
        with self.assertRaises(HTTPError) as ctx:
            urlopen(req, timeout=15)
        self.assertEqual(ctx.exception.code, 400)

    def test_export_success_returns_xlsx(self):
        self.spectrometer = FakeSpectrometer()
        self.energymeter = FakeEnergy()
        self.displacement = FakeDisplacement()
        self.coordinator = FakeCoordinator(
            stats={'overall': {'count': 1, 'std_mm': 0.0, 'mean_mm': 0.1,
                               'min_mm': 0.1, 'max_mm': 0.1},
                   'x': {'count': 1, 'std_mm': 0.0, 'mean_mm': 0.1,
                         'min_mm': 0.1, 'max_mm': 0.1},
                   'y': {'count': 0, 'std_mm': None, 'mean_mm': None,
                         'min_mm': None, 'max_mm': None}},
            timeline=[(1000.0, 0.0, 0.0, False, False)])
        for p in self._patches:
            p.stop()
        self._patches = [
            patch.object(self.module, 'EXPERIMENT_COORDINATOR', self.coordinator),
            patch.object(self.module, 'SPECTROMETER_MANAGER', self.spectrometer),
            patch.object(self.module, 'ENERGYMETER_MANAGER', self.energymeter),
            patch.object(self.module, 'STAGE_MANAGER', MagicMock()),
            patch.object(self.module, 'DISPLACEMENT_MANAGER', self.displacement),
        ]
        for p in self._patches:
            p.start()
        req = Request(self.url + '/api/experiment/one-click/export', data=b'{}',
                      method='POST', headers={'X-SimLIBS-Token': 'export-test-token'})
        with urlopen(req, timeout=30) as response:
            self.assertEqual(response.status, 200)
            self.assertIn('spreadsheetml', response.headers.get('Content-Type'))
            self.assertIn('attachment', response.headers.get('Content-Disposition', ''))
            body = response.read()
        self.assertEqual(response.headers.get('Content-Disposition',
                        '').split('filename="')[1].split('"')[0].endswith('.xlsx'), True)
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            self.assertIn('xl/workbook.xml', archive.namelist())


if __name__ == '__main__':
    unittest.main()

