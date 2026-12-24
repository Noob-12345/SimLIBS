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
    build_one_click_export_xlsx, build_xlsx, _has_exportable_data,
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
        self.assertEqual(shot_rows[0][5], 1)
        self.assertEqual(shot_rows[0][6], 1)
        self.assertEqual(shot_rows[0][7], 0.5)
        self.assertEqual(shot_rows[1][10], 0.3)
        self.assertIn("sequence", json.dumps(rows, ensure_ascii=False))


    def test_interleaved_no_pulse_shot_numbers_and_std(self):
        class InterleavedEnergy(RealSchemaEnergy):
            def __init__(self):
                super().__init__()
                self._trend = [
                    {'value': 0.0, 'timestamp': '2026-12-24T10:00:01', 'no_pulse': True, 'phase': 'pre_roll'},
                    {'value': 2.0, 'timestamp': '2026-12-24T10:00:02', 'spec_frame_index': 1, 'stage_x': 0.5, 'match_basis': 'sequence'},
                    {'value': 0.0, 'timestamp': '2026-12-24T10:00:03', 'no_pulse': True, 'phase': 'pre_roll'},
                    {'value': 4.0, 'timestamp': '2026-12-24T10:00:04', 'spec_frame_index': 2, 'stage_x': 1.0, 'match_basis': 'sequence'},
                ]

        coordinator = FakeCoordinator(stats=None, timeline=[])
        spectrometer = RealSchemaSpectrometer()
        energymeter = InterleavedEnergy()
        displacement = FakeDisplacement()
        _, data = build_one_click_export_xlsx(
            coordinator, spectrometer, energymeter, None, displacement)
        rows = _sheet_rows(data, 'xl/worksheets/sheet2.xml')

        def _find(rows, needle):
            return [row for row in rows if needle in (row or [])]

        valid_rows = _find(rows, chr(0x6709)+chr(0x6548)+chr(0x8109)+chr(0x51b2))
        no_pulse_rows = _find(rows, chr(0x65e0)+chr(0x8109)+chr(0x51b2)+' ('+chr(0x7b49)+chr(0x5f85)+')')
        self.assertEqual([row[0] for row in valid_rows], [1.0, 2.0])
        for row in no_pulse_rows:
            self.assertNotIsInstance(row[0], (int, float))
        # std 只统计真实脉冲 [2.0, 4.0]，排除 no_pulse 的 0.0
        self.assertAlmostEqual(_kv_value(rows, chr(0x6837)+chr(0x672c)+chr(0x6807)+chr(0x51c6)+chr(0x5dee)), 1.41421356, places=6)

    def test_high_res_adc_none_peak_25000_not_saturated(self):
        spectrometer = _NoHighResSpectrometer()
        spectrometer._frames = [
            {'index': 1, 'intensities': [10.0, 25000.0, 30.0],
             'acquired_at': 1001.0, 'timestamp_label': '2026-12-24T10:00:01'},
        ]
        _, data = build_one_click_export_xlsx(
            self.coordinator, spectrometer, self.energymeter, None, self.displacement)
        rows = _sheet_rows(data, 'xl/worksheets/sheet1.xml')
        frame_rows = [r for r in rows if r and isinstance(r[0], (int, float)) and not isinstance(r[0], bool) and r[0] == 1.0]
        self.assertEqual(len(frame_rows), 1)
        self.assertEqual(frame_rows[0][2], 0.0)  # saturated=False
    def test_stage_displacement_from_started_at_and_v2(self):
        coordinator = _StartedAtCoordinator(stats=None, timeline=[
            (1000.0, 0.0, 0.0, False, False),
            (1006.0, 1.0, 0.0, True, False),
        ])
        spectrometer = RealSchemaSpectrometer()
        energymeter = RealSchemaEnergy()
        displacement = RealSchemaDisplacement()
        _, data = build_one_click_export_xlsx(
            coordinator, spectrometer, energymeter, None, displacement)
        rows = _sheet_rows(data, 'xl/worksheets/sheet3.xml')
        sample_rows = [r for r in rows
                       if r and isinstance(r[0], (int, float)) and not isinstance(r[0], bool)
                       and r[0] >= 1]
        self.assertEqual(len(sample_rows), 2)
        self.assertEqual(sample_rows[0][2], 0.5)
        self.assertEqual(sample_rows[0][10], 1.5)
        self.assertEqual(sample_rows[1][10], 2.5)


class RealSchemaSpectrometer:
    """模拟真实 SpectrometerManager：preview_frames 返回 dict 而非 list。"""

    def __init__(self, run_id="real-run"):
        self.run_id = run_id
        self.wavelengths = [200.0, 201.0, 202.0]
        self.dark_intensities = [1.0, 1.0, 1.0]
        self._frames = [
            {"index": 1, "intensities": [10.0, 20.0, 30.0],
             "acquired_at": 1001.0, "timestamp_label": "2026-12-24T10:00:01"},
            {"index": 2, "intensities": [40.0, 50.0, 60.0],
             "acquired_at": 1002.0, "timestamp_label": "2026-12-24T10:00:02"},
        ]

    def status(self):
        return {
            "run_id": self.run_id, "frames_acquired": 2, "frame_count": 2,
            "driver": "Avantes", "user_friendly_name": "AvaSpec-ULS2048CL-EVO-RS",
            "serial_number": "SN-R", "num_pixels": 2048,
            "wavelength_min_nm": 200.0, "wavelength_max_nm": 202.0,
            "interval_ms": 100.0, "high_res_adc": False,
            "wavelengths": list(self.wavelengths),
            "intensities": [30.0, 50.0, 60.0],
            "last_acquired_at": 1002.0, "saturated": False,
            "applied_settings": {"frame_interval_ms": 100.0},
        }

    def read_latest(self):
        return None

    def preview_frames(self, run_id=None, after=0, limit=100000):
        return {"run_id": self.run_id, "wavelengths": list(self.wavelengths),
                "frames": [dict(frame) for frame in self._frames],
                "total": len(self._frames)}


class RealSchemaEnergy:
    """真实 EnergyMeterManager.status() 键名 + 前段 trend_history 等待点。"""

    def __init__(self):
        self._trend = [
            {"value": 0.0, "timestamp": "2026-12-24T10:00:01", "no_pulse": True,
             "phase": "pre_roll"},
            {"value": 2.0, "timestamp": "2026-12-24T10:00:02", "spec_frame_index": 1,
             "stage_x": 0.5, "match_basis": "sequence"},
            {"value": 4.0, "timestamp": "2026-12-24T10:00:03", "spec_frame_index": 2,
             "stage_x": 1.0, "match_basis": "sequence"},
        ]

    def status(self):
        return {
            "model_name": "QE8-Pro", "serial_number": "SN-E", "sensor_name": "sensor",
            "mode": "energy", "display_unit": "mJ", "unit": "mJ", "wavelength_nm": 1064.0,
            "range_value": 2.0, "range_current": 2.0, "trigger_threshold": 50.0,
            "avg_count": 3, "shot_count": 2, "expected_shots": 6, "mean": 3.0,
            "rsd_percent": 47.140452, "min_value": 2.0, "max_value": 4.0,
            "history": [], "trend_history": list(self._trend),
        }


class RealSchemaDisplacement:
    """真实 8 元组采样 (t, d1_tared, d1_raw, v1, d2_tared, d2_raw, v2, formula)。"""

    def __init__(self):
        self._samples = [
            (1000.5, 0.1, 0.1, 0.5, 0.2, 0.2, 1.5, "ch1+ch2"),
            (1006.0, 0.3, 0.3, 0.7, 0.4, 0.4, 2.5, "ch1+ch2"),
        ]

    def status(self):
        return {"running": True, "port": "COM9", "mode": "single_cont", "rate": 98.0,
                "filter": 30, "smooth_window": 1,
                "ch1": {"distance_mm": 0.2, "tare_mm": 0.0},
                "ch2": {"distance_mm": None, "tare_mm": 0.0}}

    def get_config(self):
        return {"port": "COM9", "mode": "single_cont", "rate": 98.0, "filter": 30,
                "smooth_window": 1, "sensor": {"dual_formula": "ch1+ch2"}}

    def get_history_range_full(self, start_ts, end_ts=None):
        return [s for s in self._samples if s[0] >= float(start_ts) - 1e-9]


class _StartedAtCoordinator(FakeCoordinator):
    def status(self):
        status = super().status()
        status["started_at"] = 1000.0
        status["stage_started_at"] = 1005.0
        return status


def _kv_value(rows, key):
    for row in rows:
        if row and row[0] == key:
            return row[1]
    return None


class _EmptyRealSpectrometer(RealSchemaSpectrometer):
    def status(self):
        status = super().status()
        status["intensities"] = []
        status["saturated"] = False
        return status


class _NoHighResSpectrometer(RealSchemaSpectrometer):
    def status(self):
        status = super().status()
        status.pop('high_res_adc', None)
        return status


class RealSchemaExportTests(unittest.TestCase):
    def setUp(self):
        self.coordinator = FakeCoordinator(stats=None, timeline=[])
        self.spectrometer = RealSchemaSpectrometer()
        self.energymeter = FakeEnergy()
        self.displacement = FakeDisplacement()

    def test_real_spectrometer_dict_preview_frames(self):
        _, data = build_one_click_export_xlsx(
            self.coordinator, self.spectrometer, self.energymeter, None, self.displacement)
        rows = _sheet_rows(data, "xl/worksheets/sheet1.xml")
        self.assertEqual(_kv_value(rows, "光谱仪型号"), "AvaSpec-ULS2048CL-EVO-RS")
        self.assertEqual(_kv_value(rows, "像素数"), 2048)
        self.assertEqual(_kv_value(rows, "波长范围 (nm)"), "[200.0, 202.0]")
        self.assertEqual(_kv_value(rows, "帧间隔 (ms)"), 100.0)
        header = next(r for r in rows if r and r[0] == "波长 (nm)")
        self.assertIn("Frame 1 (counts)", header)
        self.assertIn("Frame 2 (counts)", header)
        self.assertIn("Dark (counts)", header)
        data_row = next(r for r in rows if r and r[0] == 200.0)
        self.assertEqual(data_row[1:4], [10.0, 40.0, 1.0])
        self.assertEqual(_kv_value(rows, "全局峰值强度 (counts)"), 60.0)

    def test_real_spectrometer_manager_instance(self):
        from simlibs_ui.experiment_spectrometer import SpectrometerManager, _SpecRun
        manager = SpectrometerManager()
        manager.run_id = "real-instance"
        manager.user_friendly_name = "AvaSpec-ULS2048CL-EVO-RS"
        manager.num_pixels = 2048
        manager.wavelengths = [200.0, 201.0, 202.0]
        run = _SpecRun(
            generation=1, mode="libs", frame_count=2, trigger_mode="software",
            submitted_settings={"averages": 1}, interval_ms=100.0, subtract_dark=False,
            wavelengths=[200.0, 201.0, 202.0], dark_intensities=[1.0, 1.0, 1.0])
        manager.run = run
        manager._preview_wavelengths = [200.0, 201.0, 202.0]
        manager._on_frame(run, [10.0, 20.0, 30.0], 1001000, 12.0)
        manager._on_frame(run, [40.0, 50.0, 60.0], 1002000, 24.0)
        _, data = build_one_click_export_xlsx(
            self.coordinator, manager, self.energymeter, None, self.displacement)
        rows = _sheet_rows(data, "xl/worksheets/sheet1.xml")
        joined = json.dumps(rows, ensure_ascii=False)
        self.assertIn("Frame 1 (counts)", joined)
        self.assertIn("Frame 2 (counts)", joined)
        self.assertIn("AvaSpec-ULS2048CL-EVO-RS", joined)
        self.assertIn("2048", joined)

    def test_empty_preview_frames_has_no_exportable_data(self):
        empty = _EmptyRealSpectrometer()
        empty._frames = []
        coordinator = FakeCoordinator(stats=None, timeline=[])
        self.assertFalse(_has_exportable_data(
            empty, FakeEnergy(history=[]), FakeDisplacement(samples=[], running=False),
            coordinator))
        with self.assertRaises(ValueError):
            build_one_click_export_xlsx(
                coordinator, empty, FakeEnergy(history=[]), None,
                FakeDisplacement(samples=[], running=False))

    def test_real_energy_schema_and_pre_roll_points(self):
        coordinator = FakeCoordinator(stats=None, timeline=[])
        spectrometer = RealSchemaSpectrometer()
        energymeter = RealSchemaEnergy()
        displacement = FakeDisplacement()
        _, data = build_one_click_export_xlsx(
            coordinator, spectrometer, energymeter, None, displacement)
        rows = _sheet_rows(data, "xl/worksheets/sheet2.xml")
        self.assertEqual(_kv_value(rows, "设备型号"), "QE8-Pro")
        self.assertEqual(_kv_value(rows, "显示单位"), "mJ")
        self.assertEqual(_kv_value(rows, "RSD (%)"), 47.140452)
        self.assertEqual(_kv_value(rows, "最小值"), 2.0)
        self.assertEqual(_kv_value(rows, "最大值"), 4.0)
        self.assertAlmostEqual(_kv_value(rows, "样本标准差"), 1.41421356, places=6)
        joined = json.dumps(rows, ensure_ascii=False)
        self.assertIn("Pulse Status", joined)
        self.assertIn("Phase", joined)
        self.assertIn("无脉冲 (等待)", joined)
        self.assertIn("有效脉冲", joined)
        self.assertIn("pre_roll", joined)

        def _find(rows, needle):
            return [row for row in rows if needle in (row or [])]

        no_pulse_rows = _find(rows, "无脉冲 (等待)")
        valid_rows = _find(rows, "有效脉冲")
        self.assertEqual(len(no_pulse_rows), 1)
        self.assertEqual(len(valid_rows), 2)
        self.assertEqual([row[0] for row in valid_rows], [1.0, 2.0])
        self.assertNotIsInstance(no_pulse_rows[0][0], (int, float))
        self.assertIn(0.0, no_pulse_rows[0])
        self.assertIn(0.002, valid_rows[0])

    def test_stage_displacement_from_started_at_and_v2(self):
        coordinator = _StartedAtCoordinator(stats=None, timeline=[
            (1000.0, 0.0, 0.0, False, False),
            (1006.0, 1.0, 0.0, True, False),
        ])
        spectrometer = RealSchemaSpectrometer()
        energymeter = RealSchemaEnergy()
        displacement = RealSchemaDisplacement()
        _, data = build_one_click_export_xlsx(
            coordinator, spectrometer, energymeter, None, displacement)
        rows = _sheet_rows(data, "xl/worksheets/sheet3.xml")
        sample_rows = [r for r in rows
                       if r and isinstance(r[0], (int, float)) and not isinstance(r[0], bool)
                       and r[0] >= 1]
        self.assertEqual(len(sample_rows), 2)
        self.assertEqual(sample_rows[0][2], 0.5)
        self.assertEqual(sample_rows[0][10], 1.5)
        self.assertEqual(sample_rows[1][10], 2.5)



if __name__ == '__main__':
    unittest.main()

