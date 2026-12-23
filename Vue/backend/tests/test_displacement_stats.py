# -*- coding: utf-8 -*-
"""一键联合采集位移传感器标准差单元测试。

覆盖：
- DisplacementManager.get_history_range 时间窗过滤与归零。
- 总体 / X 轴 / Y 轴 样本标准差（ddof=1）计算与混合区间分类。
- get_history_range 回退到轮询样本；纯 X 扫描时 y.count==0 且 y.std_mm is None。
- get_displacement_stats(spec_run_id) 匹配 / 不匹配 run_id。
- running 阶段结束 finalize 并绑定 spec_run_id。
"""
import math
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from simlibs_ui import experiment_displacement as ed
from simlibs_ui.experiment_coordinator import ExperimentCoordinator


class _FakeStage:
    def __init__(self):
        self.running = False
        self.x_state = 0
        self.y_state = 0
        self.x_pos = 0.0
        self.y_pos = 0.0
        self.homing = False
        self.paused = False
        self.stopped = False

    def _validate_script_within_limits(self, lines):
        return None

    def exec(self, lines):
        self.running = True

    def stop(self):
        self.running = False
        self.stopped = True

    def read_status(self):
        return {'initialized': True, 'script_running': self.running,
                'script_paused': self.paused, 'homing': self.homing,
                'x_state': self.x_state, 'y_state': self.y_state,
                'x_pos': self.x_pos, 'y_pos': self.y_pos}


class _FakeSpec:
    def __init__(self):
        self.frames = 0
        self.measuring = False
        self.run_id = None
        self.requested = 1

    def start_measure(self, **kwargs):
        self.measuring = True
        self.run_id = 'run-xyz'
        self.requested = int(kwargs.get('frame_count', 1))
        return {'run_id': self.run_id, 'frame_count': self.requested}

    def wait_armed(self, timeout=5.0):
        return True

    def stop(self):
        self.measuring = False

    def status(self):
        return {'frames_acquired': self.frames, 'last_error': None,
                'measuring': self.measuring, 'run_id': self.run_id,
                'frame_count': 1, 'acquiring': self.measuring}


class _FakeDisplacement:
    """可注入 get_history_range 的位移桩；无该属性时走轮询回退。"""

    def __init__(self, samples=None, mode='history', ch1_distance=None):
        self._samples = list(samples or [])
        self._mode = mode
        self._ch1 = ch1_distance

    def status(self):
        ch1 = {'distance_mm': self._ch1 if self._ch1 is not None else 0.0}
        return {'running': True, 'connected': True, 'ch1': ch1, 'mode': 'single_cont'}

    def get_history_range(self, start_ts, end_ts=None):
        if self._mode != 'history':
            raise AttributeError('no get_history_range')
        return list(self._samples)


class DisplacementHistoryRangeTests(unittest.TestCase):
    def _manager(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        config = ed.DisplacementConfig(data_dir=tmp)
        config.update_config({'mode': 'single_cont', 'smooth_window': 1, 'port': 'COM9'})
        return ed.DisplacementManager(config=config)

    def test_history_range_filters_and_tares(self):
        mgr = self._manager()
        now = time.time()
        mgr._history.extend([
            {'t': now - 5.0, 't_abs': now - 5.0, 'd1': 10.0, 'v1': 2.5,
             'd2': None, 'v2': None, 'formula': None},
            {'t': now - 2.0, 't_abs': now - 2.0, 'd1': 12.0, 'v1': 2.5,
             'd2': None, 'v2': None, 'formula': None},
            {'t': now - 1.0, 't_abs': now - 1.0, 'd1': None, 'v1': 2.5,
             'd2': None, 'v2': None, 'formula': None},
            {'t': now - 0.5, 't_abs': now - 0.5, 'd1': 11.0, 'v1': 2.5,
             'd2': None, 'v2': None, 'formula': None},
        ])
        mgr._last_raw_d1 = 10.0
        mgr.tare(1)
        raw = mgr.status()['ch1']['raw_distance_mm']
        out = mgr.get_history_range(now - 3.0, now - 0.5)
        self.assertEqual(len(out), 2)
        self.assertAlmostEqual(out[0][0], now - 2.0, places=3)
        self.assertAlmostEqual(out[1][0], now - 0.5, places=3)
        self.assertAlmostEqual(out[0][1], 2.0, places=6)
        # 窗口外样本被排除
        out_all = mgr.get_history_range(now - 10.0)
        self.assertEqual(len(out_all), 3)


class ComputeStatsTests(unittest.TestCase):
    def test_mixed_intervals_overall_x_y_std(self):
        coord = ExperimentCoordinator()
        timeline = [
            (100.0, True, False), (101.0, True, False),
            (102.0, False, True), (103.0, False, True),
            (104.0, False, False), (105.0, True, True),
        ]
        samples = [(100.5, 1.0), (101.5, 2.0), (102.5, 3.0),
                   (103.5, 4.0), (104.5, 5.0), (105.5, 6.0)]
        stats = coord._compute_displacement_stats(samples, timeline)
        self.assertEqual(stats['overall']['count'], 6)
        self.assertAlmostEqual(stats['overall']['mean_mm'], 3.5, places=6)
        self.assertAlmostEqual(stats['overall']['std_mm'], math.sqrt(3.5), places=6)
        self.assertEqual(stats['x']['count'], 2)
        self.assertAlmostEqual(stats['x']['std_mm'], math.sqrt(0.5), places=6)
        self.assertEqual(stats['y']['count'], 2)
        self.assertAlmostEqual(stats['y']['std_mm'], math.sqrt(0.5), places=6)
        # 双轴与空闲样本不计入 X/Y，但计入总体
        self.assertEqual(stats['x']['min_mm'], 1.0)
        self.assertEqual(stats['y']['max_mm'], 4.0)

    def test_single_sample_std_is_none(self):
        coord = ExperimentCoordinator()
        stats = coord._compute_displacement_stats([(1.0, 5.0)], [(1.0, True, False)])
        self.assertEqual(stats['x']['count'], 1)
        self.assertIsNone(stats['x']['std_mm'])
        self.assertEqual(stats['x']['mean_mm'], 5.0)
        self.assertEqual(stats['y']['count'], 0)
        self.assertIsNone(stats['y']['std_mm'])

    def test_pure_x_scan_y_empty(self):
        coord = ExperimentCoordinator()
        timeline = [(1.0, True, False), (2.0, True, False), (3.0, True, False)]
        samples = [(1.5, 1.0), (2.5, 2.0), (3.5, 3.0)]
        stats = coord._compute_displacement_stats(samples, timeline)
        self.assertEqual(stats['x']['count'], 3)
        self.assertEqual(stats['y']['count'], 0)
        self.assertIsNone(stats['y']['std_mm'])
        self.assertAlmostEqual(stats['x']['std_mm'], math.sqrt(1.0), places=6)


class FinalizeStatsTests(unittest.TestCase):
    def _coord(self, displacement):
        stage = _FakeStage()
        spec = _FakeSpec()
        coord = ExperimentCoordinator(stage_manager=stage, spectrometer_manager=spec,
                                     displacement_manager=displacement)
        coord._stage_started_at = 1000.0
        coord._owned_spec_run_id = 'run-xyz'
        coord._displacement_motion_timeline = [
            (1000.0, True, False), (1000.2, True, False),
            (1000.4, False, True), (1000.6, False, True),
            (1000.8, False, False),
        ]
        return coord

    def test_finalize_binds_spec_run_id(self):
        samples = [(1000.1, 1.0), (1000.3, 2.0), (1000.5, 3.0), (1000.7, 4.0)]
        disp = _FakeDisplacement(samples=samples, ch1_distance=1.0)
        coord = self._coord(disp)
        coord._finalize_displacement_stats(end_ts=1001.0)
        stats = coord.get_displacement_stats()
        self.assertIsNotNone(stats)
        self.assertEqual(stats['spec_run_id'], 'run-xyz')
        self.assertEqual(stats['overall']['count'], 4)
        self.assertEqual(stats['x']['count'], 2)
        self.assertEqual(stats['y']['count'], 2)
        # 匹配 run_id 返回统计；不匹配返回 None
        self.assertIsNotNone(coord.get_displacement_stats('run-xyz'))
        self.assertIsNone(coord.get_displacement_stats('run-other'))

    def test_finalize_uses_polled_fallback_without_history(self):
        # 无 get_history_range 的桩 -> 走轮询回退样本
        class _NoHistoryDisplacement(_FakeDisplacement):
            def get_history_range(self, start_ts, end_ts=None):
                raise AttributeError('unsupported')
        disp = _NoHistoryDisplacement(mode='polled', ch1_distance=2.0)
        coord = self._coord(disp)
        coord._displacement_polled_samples = [
            (1000.1, 1.0), (1000.3, 2.0), (1000.5, 3.0),
        ]
        coord._finalize_displacement_stats(end_ts=1001.0)
        stats = coord.get_displacement_stats()
        self.assertEqual(stats['overall']['count'], 3)
        self.assertEqual(stats['x']['count'], 2)
        self.assertEqual(stats['y']['count'], 1)

    def test_finalize_is_idempotent(self):
        disp = _FakeDisplacement(samples=[(1000.1, 1.0)], ch1_distance=1.0)
        coord = self._coord(disp)
        coord._finalize_displacement_stats(end_ts=1001.0)
        first = coord.get_displacement_stats()
        coord._finalize_displacement_stats(end_ts=2000.0)
        second = coord.get_displacement_stats()
        self.assertEqual(first, second)


class RunningLoopIntegrationTests(unittest.TestCase):
    def test_running_loop_records_motion_and_finalizes(self):
        stage = _FakeStage()
        spec = _FakeSpec()
        disp = _FakeDisplacement(mode='history', ch1_distance=1.0)
        coord = ExperimentCoordinator(stage_manager=stage, spectrometer_manager=spec,
                                     displacement_manager=disp)
        # get_history_range 依据 start_ts 生成跨越 X/Y/空闲/双轴的样本
        def fake_history(start_ts, end_ts=None):
            base = start_ts
            return [
                (base + 0.05, 1.0), (base + 0.15, 2.0),   # X
                (base + 0.35, 3.0), (base + 0.45, 4.0),   # Y
                (base + 0.55, 5.0),                        # idle
                (base + 0.65, 6.0),                        # dual
            ]
        disp.get_history_range = fake_history

        coord.start('G,1,0,1', spec_params={'frame_count': 50})
        self.assertEqual(coord.status()['phase'], 'waiting_spectrum')
        spec.frames = 1
        # 触发首帧进入 running
        deadline = time.time() + 5
        while coord.status()['phase'] != 'running' and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(coord.status()['phase'], 'running')

        # 先 X 移动，再 Y 移动，最后自然结束
        stage.x_state = 1
        stage.y_state = 0
        time.sleep(0.35)
        stage.x_state = 0
        stage.y_state = 1
        time.sleep(0.35)
        stage.running = False
        deadline = time.time() + 5
        while coord.status()['phase'] != 'completed' and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(coord.status()['phase'], 'completed')

        stats = coord.get_displacement_stats()
        self.assertIsNotNone(stats)
        self.assertEqual(stats['overall']['count'], 6)
        self.assertGreater(stats['x']['count'], 0)
        self.assertGreater(stats['y']['count'], 0)
        self.assertIsNotNone(stats['x']['std_mm'])
        self.assertIsNotNone(stats['y']['std_mm'])


if __name__ == '__main__':
    unittest.main()
