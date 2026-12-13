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
        self.op_seq = 0
        self.home_calls = []
        self.stopped = False
        self.x_pos = 0.0
        self.y_pos = 0.0
        self.x_state = 0
        self.y_state = 0

    def init(self):
        pass

    def _validate_script_within_limits(self, lines):
        return None

    def exec(self, lines):
        self.op_seq += 1
        self.lines = list(lines)
        self.running = True
        # 模拟实际运动：设置 x_state=1
        self.x_state = 1
        self.x_pos = 1.0

    def home(self, axis):
        self.op_seq += 1
        self.home_calls.append(axis)

    def stop(self):
        self.op_seq += 1
        self.running = False
        self.stopped = True
        self.x_state = 0
        self.y_state = 0

    def read_status(self):
        return {'initialized': True, 'script_running': self.running, 'script_paused': self.paused,
                'x_state': self.x_state, 'y_state': self.y_state,
                'x_pos': self.x_pos, 'y_pos': self.y_pos}


class FakeSpec:
    def __init__(self):
        self.frames = 0
        self.measuring = False
        self.stopped = False
        self._stop_event = threading.Event()
        self._armed_event = threading.Event()
        self._armed_ok = False

    def start_measure(self, **kwargs):
        self.measuring = True
        self._armed_event.set()
        self._armed_ok = True  # 立即武装成功（兼容旧 fake）

    def stop(self):
        self.measuring = False
        self.stopped = True
        self._stop_event.set()
        self._armed_event.set()

    def wait_armed(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        while not self._armed_event.is_set():
            if self._stop_event.is_set():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            self._armed_event.wait(timeout=min(remaining, 0.05))
        return self._armed_ok

    def status(self):
        return {'frames_acquired': self.frames, 'last_error': None, 'measuring': self.measuring}

    def emit_frame(self):
        self.frames += 1


class FakeEnergy:
    def __init__(self):
        self.shots = 0
        self.connected = False
        self.paused = False
        self.collection_phase = None
        self.monitoring = False

    def start(self, **kwargs):
        self.connected = True
        self.monitoring = True

    def pause(self):
        self.paused = True
        self.monitoring = False

    def set_collection_phase(self, phase):
        self.collection_phase = phase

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


class ModernSpec:
    """现代光谱仪管理器：每次启动复位帧计数，stop 支持 run_id 条件停止。"""

    def __init__(self):
        self.frames = 0
        self.measuring = False
        self.stopped = False
        self.run_id = None
        self.requested_frames = 50
        self.last_error = None
        self._stop_event = threading.Event()
        self._armed_event = threading.Event()
        self._armed_ok = False
        self.stop_calls = []

    def start_measure(self, **kwargs):
        self.measuring = True
        self.run_id = 'run-1'
        self.frames = 0  # 现代管理器：每次 run 复位计数
        self.requested_frames = int(kwargs.get('frame_count', 50))
        self._armed_event.set()
        self._armed_ok = True
        return {'run_id': self.run_id, 'frame_count': self.requested_frames}

    def stop(self, run_id=None):
        self.stop_calls.append(run_id)
        if run_id is not None and run_id != self.run_id:
            return  # 拒绝停止无关/后续 run
        self.measuring = False
        self.stopped = True
        self._stop_event.set()
        self._armed_event.set()

    def wait_armed(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        while not self._armed_event.is_set():
            if self._stop_event.is_set():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            self._armed_event.wait(timeout=min(remaining, 0.05))
        return self._armed_ok

    def status(self):
        return {'frames_acquired': self.frames, 'last_error': self.last_error,
                'measuring': self.measuring, 'run_id': self.run_id,
                'frame_count': self.requested_frames}

    def emit_frame(self):
        self.frames += 1


class CoordinatorStateTests(unittest.TestCase):
    pass


class NoTokenModernSpec(ModernSpec):
    """现代管理器声明 run_id 但 start_measure 不返回 token。"""

    def start_measure(self, **kwargs):
        super().start_measure(**kwargs)
        return None  # 未返回 run_id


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
        self.assertEqual(self.coord.status()['phase'], 'pre_roll')
        self.assertTrue(self.energy.connected)
        self.assertTrue(self.spec.measuring)
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.assertTrue(self.stage.running)
        self.assertEqual(self.stage.lines, ['G,1,0,1'])
        self.spec.emit_frame()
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


class AutoHomeTests(unittest.TestCase):
    def setUp(self):
        self.stage = FakeStage()
        self.coord = ExperimentCoordinator(stage_manager=self.stage)
        self.coord.AUTO_HOME_DELAY_S = 0.08
        self.addCleanup(self.coord.shutdown)
        self.start_run()

    def start_run(self):
        self.coord.start('X,1', use_energymeter=False, use_spectrometer=False)

    def test_stopped_run_homes_both(self):
        self.coord.stop()
        self.assertTrue(_wait_for(lambda: self.stage.home_calls == ['both'], 1))
        self.assertIn('已自动触发', self.coord.status()['message'])

    def test_restart_cancels_home(self):
        self.coord.stop()
        self.start_run()
        time.sleep(0.16)
        self.assertEqual(self.stage.home_calls, [])

    def test_manual_stop_cancels_home(self):
        self.coord.stop()
        self.stage.stop()
        self.assertTrue(_wait_for(lambda: '新操作' in self.coord.status()['message'], 1))
        self.assertEqual(self.stage.home_calls, [])

    def test_shutdown_cancels_pending_home(self):
        self.coord.stop()
        self.coord.shutdown()
        time.sleep(0.16)
        self.assertEqual(self.stage.home_calls, [])

    def test_busy_stage_and_home_error(self):
        self.coord.stop()
        self.stage.x_state = 1
        time.sleep(0.16)
        self.assertEqual(self.stage.home_calls, [])
        self.start_run()
        self.coord.stop()
        with patch.object(self.stage, 'home', side_effect=RuntimeError('回零失败')):
            self.assertTrue(_wait_for(lambda: self.coord.status()['last_error'], 1))


class PreRollTests(unittest.TestCase):
    """回归：一键联合采集 1 秒预采集 + 能量 phase 标记。"""

    def setUp(self):
        self.stage = FakeStage()
        self.spec = FakeSpec()
        self.energy = FakeEnergy()
        self.watch = FakeWatch()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)

    def test_pre_roll_waits_1s_without_first_frame(self):
        # 无首帧：只在完整 1 秒后起台
        self.coord.start('G,1,0,1')
        self.assertEqual(self.coord.status()['phase'], 'pre_roll')
        self.assertFalse(self.stage.running)  # 1 秒内不起台
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running', timeout=3))
        self.assertTrue(self.stage.running)
        self.assertEqual(self.stage.lines, ['G,1,0,1'])

    def test_two_instruments_start_before_stage(self):
        # 两仪器先启动：能量计 + 光谱仪在位移平台运行前已采集
        self.coord.start('G,1,0,1')
        self.assertTrue(self.energy.connected)
        self.assertTrue(self.spec.measuring)
        self.assertFalse(self.stage.running)  # 平台尚未运行
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.assertTrue(self.stage.running)

    def test_force_libs_mode(self):
        # 直连光谱仪强制 mode=libs
        captured = {}
        orig = self.spec.start_measure
        def capture(**kw):
            captured.update(kw)
            return orig(**kw)
        self.spec.start_measure = capture
        self.coord.start('G,1,0,1', spec_params={'integration_time_ms': 2.0, 'averages': 3})
        self.assertEqual(captured.get('mode'), 'libs')
        self.assertEqual(captured.get('integration_time_ms'), 2.0)  # 保留原触发参数
        self.assertEqual(captured.get('averages'), 3)
        self.coord.stop()

    def test_phase_yellow_then_blue(self):
        # 首个实际运动前 pre_roll（黄），运动后 stage_moving（蓝）
        self.coord.start('G,1,0,1')
        self.assertEqual(self.energy.collection_phase, 'pre_roll')
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        # 等待 stage 确认运行后阶段切换
        deadline = time.time() + 3
        while time.time() < deadline and self.energy.collection_phase != 'stage_moving':
            time.sleep(0.02)
        self.assertEqual(self.energy.collection_phase, 'stage_moving')
        self.coord.stop()
        self.assertIsNone(self.energy.collection_phase)  # 释放阶段，保留历史

    def test_pre_roll_stop_platform_stationary(self):
        # 预采集内停止：平台始终静止，不误触发
        self.coord.start('G,1,0,1')
        self.assertFalse(self.stage.running)
        self.coord.stop()
        self.assertFalse(self.stage.running)  # 平台未运行
        self.assertEqual(self.stage.lines, [])  # exec 从未调用
        self.assertEqual(self.coord.status()['phase'], 'stopped')
        self.assertIsNone(self.energy.collection_phase)

    def test_start_failure_no_stage(self):
        # 启动失败：不在必需设备启动失败后驱动平台
        def boom(lines):
            raise RuntimeError('stage boom')
        self.stage.exec = boom
        self.coord.start('G,1,0,1')
        # 启动失败在协调线程异步发生，等待 error
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'error', timeout=4))
        self.assertFalse(self.stage.running)  # 平台未运行
        self.assertTrue(self.energy.paused)
        self.assertIsNone(self.energy.collection_phase)

    def test_repeated_run(self):
        # 重复运行：完成后可再次启动
        self.coord.start('G,1,0,1')
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.stage.running = False
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'completed'))
        # 再次启动
        self.coord.start('G,1,0,1')
        self.assertEqual(self.coord.status()['phase'], 'pre_roll')
        self.coord.stop()


class PreRollTimingTests(unittest.TestCase):
    """回归：预采集计时从两仪器启动后开始；exec 返回但平台静止保持黄；实际运动变蓝；长启动停止。"""

    def setUp(self):
        self.stage = FakeStage()
        self.spec = FakeSpec()
        self.energy = FakeEnergy()
        self.watch = FakeWatch()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)

    def test_mono_start_after_both_instruments(self):
        # _mono_start 在两仪器启动后才记录
        captured = {}
        orig_energy_start = self.energy.start
        def slow_energy_start(**kw):
            time.sleep(0.3)  # 模拟慢启动
            captured['energy_started'] = time.monotonic()
            return orig_energy_start(**kw)
        self.energy.start = slow_energy_start
        self.coord.start('G,1,0,1')
        # _mono_start 应在能量计启动后、光谱仪启动后
        self.assertIsNotNone(self.coord._mono_start)
        self.assertGreaterEqual(self.coord._mono_start, captured['energy_started'])
        self.coord.stop()

    def test_exec_returns_but_stationary_keeps_yellow(self):
        # exec 返回但平台静止（x_state=0, 坐标未变）→ 保持 pre_roll（黄）
        class StationaryStage(FakeStage):
            def exec(self, lines):
                self.lines = list(lines)
                self.running = True
                # 不设置 x_state=1，平台静止
                self.x_state = 0
                self.x_pos = 0.0
        self.stage = StationaryStage()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)
        self.coord.start('G,1,0,1')
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running', timeout=3))
        # 等待足够久确认平台静止时仍保持 pre_roll
        time.sleep(0.5)
        self.assertEqual(self.energy.collection_phase, 'pre_roll')  # 仍黄
        self.coord.stop()

    def test_actual_movement_switches_blue(self):
        # 实际运动（x_state=1 或坐标改变）→ 变蓝
        self.coord.start('G,1,0,1')
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running', timeout=3))
        deadline = time.time() + 3
        while time.time() < deadline and self.energy.collection_phase != 'stage_moving':
            time.sleep(0.02)
        self.assertEqual(self.energy.collection_phase, 'stage_moving')  # 变蓝
        self.coord.stop()

    def test_stop_during_slow_startup(self):
        # 能量计慢启动期间停止：不再启动光谱仪
        class SlowEnergy(FakeEnergy):
            def start(self, **kw):
                time.sleep(0.5)  # 慢启动
                return super().start(**kw)
        self.energy = SlowEnergy()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)
        # 在另一个线程启动，然后立即停止
        t = threading.Thread(target=lambda: self.coord.start('G,1,0,1'), daemon=True)
        t.start()
        time.sleep(0.1)  # 能量计还在慢启动中
        self.coord.stop()
        t.join(timeout=3)
        self.assertEqual(self.coord.status()['phase'], 'stopped')
        self.assertFalse(self.spec.measuring)  # 光谱仪未启动
        self.assertIsNone(self.energy.collection_phase)  # 阶段已释放


class StopAtDeadlineTests(unittest.TestCase):
    """回归：stop 在 deadline 检查与 exec 之间完成时平台不迟发运动。"""

    def setUp(self):
        self.stage = FakeStage()
        self.spec = FakeSpec()
        self.energy = FakeEnergy()
        self.watch = FakeWatch()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)

    def test_stop_at_deadline_no_late_exec(self):
        # 在 deadline 到达时立即 stop：exec 不应发出
        # 用慢 stage.exec 模拟在 deadline 与 exec 之间的窗口
        exec_called = []
        orig_exec = self.stage.exec
        def slow_exec(lines):
            exec_called.append(True)
            time.sleep(0.3)  # 模拟 exec 阻塞
            return orig_exec(lines)
        self.stage.exec = slow_exec
        # 在另一线程启动，1 秒后停止
        t = threading.Thread(target=lambda: self.coord.start('G,1,0,1'), daemon=True)
        t.start()
        # 等待进入 pre_roll 后等待接近 1 秒
        _wait_for(lambda: self.coord.status()['phase'] == 'pre_roll')
        time.sleep(0.9)  # 接近 deadline
        self.coord.stop()  # 在 deadline 附近停止
        t.join(timeout=5)
        # exec 可能已被调用（race 窗口内），但 stop 后平台应已停止
        if exec_called:
            # exec 被调用了，但 stop 已调用 stage.stop()
            self.assertFalse(self.stage.running)  # 平台最终静止
        else:
            self.assertEqual(self.stage.lines, [])  # exec 从未调用
        self.assertEqual(self.coord.status()['phase'], 'stopped')
        self.assertIsNone(self.energy.collection_phase)

    def test_stop_during_slow_energy_start(self):
        # 能量计慢启动期间 stop：光谱仪不应启动
        class SlowEnergy(FakeEnergy):
            def start(self, **kw):
                time.sleep(0.5)
                return super().start(**kw)
        self.energy = SlowEnergy()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)
        t = threading.Thread(target=lambda: self.coord.start('G,1,0,1'), daemon=True)
        t.start()
        time.sleep(0.1)  # 能量计还在慢启动
        self.coord.stop()
        t.join(timeout=5)
        self.assertEqual(self.coord.status()['phase'], 'stopped')
        self.assertFalse(self.spec.measuring)  # 光谱仪未启动
        # 能量计 start 可能已完成（connected=True），但 start() 检查 stop 后不启动光谱仪
        self.assertIsNone(self.energy.collection_phase)

    def test_stop_during_slow_spec_start(self):
        # 光谱仪慢启动期间 stop：能量计应已 pause
        class SlowSpec(FakeSpec):
            def start_measure(self, **kw):
                time.sleep(0.5)
                return super().start_measure(**kw)
        self.spec = SlowSpec()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)
        t = threading.Thread(target=lambda: self.coord.start('G,1,0,1'), daemon=True)
        t.start()
        time.sleep(0.1)  # 能量计已启动，光谱仪还在慢启动
        self.coord.stop()
        t.join(timeout=5)
        self.assertEqual(self.coord.status()['phase'], 'stopped')
        self.assertFalse(self.spec.measuring)  # 光谱仪启动后被 stop
        self.assertTrue(self.energy.paused)  # 能量计已 pause
        self.assertIsNone(self.energy.collection_phase)


class StopThenRestartRaceTests(unittest.TestCase):
    """确定性回归：stop 完成后旧循环阻塞在 read_status，新轮 start 后旧线程释放，
    不应执行新轮 exec。"""

    def test_old_loop_does_not_take_over_new_round(self):
        entered = threading.Event()
        release = threading.Event()
        exec_count = []

        class BlockedStage(FakeStage):
            def read_status(self):
                entered.set()
                release.wait(timeout=10)  # 阻塞在 read_status
                return {'script_running': False, 'script_paused': False,
                        'x_state': 0, 'y_state': 0, 'x_pos': 0.0, 'y_pos': 0.0}

            def exec(self, lines):
                exec_count.append(list(lines))
                return super().exec(lines)

        stage = BlockedStage()
        spec = FakeSpec()
        energy = FakeEnergy()
        watch = FakeWatch()
        coord = ExperimentCoordinator(
            stage_manager=stage, spectrometer_manager=spec,
            energymeter_manager=energy, watch_manager=watch)

        # 第一轮：启动协调器
        coord.start('G,1,0,1')
        # 等待旧循环进入 read_status 阻塞
        self.assertTrue(_wait_for(lambda: entered.is_set(), timeout=5))
        # 确认旧循环已阻塞在 read_status（exec 尚未调用）
        self.assertEqual(len(exec_count), 0)

        # 停止第一轮
        coord.stop()
        self.assertEqual(coord.status()['phase'], 'stopped')
        # 旧循环仍在 read_status 内阻塞（release 之前）
        self.assertEqual(len(exec_count), 0)

        # 第二轮：启动新轮
        coord.start('G,2,0,1')
        # 旧循环的 read_status 仍阻塞（release 未调用）
        self.assertEqual(len(exec_count), 0)
        self.assertEqual(coord.status()['phase'], 'pre_roll')

        # 释放旧 read_status：旧线程应检测代次不匹配后退出，不执行 exec
        release.set()
        time.sleep(0.3)  # 等待旧线程退出
        self.assertEqual(len(exec_count), 0)  # 旧线程未执行 exec

        # 新轮正常运行：等待新轮 exec 执行
        # 新轮 _loop 线程会执行 exec
        deadline = time.time() + 5
        while time.time() < deadline and len(exec_count) == 0:
            time.sleep(0.02)
        self.assertEqual(len(exec_count), 1)  # 只执行一次
        self.assertEqual(exec_count[0], ['G,2,0,1'])  # 执行的是新轮脚本
        coord.stop()


class SlowStartArmingTests(unittest.TestCase):
    """回归：慢能量 start 在 stop 后返回需 pause；光谱仪 start_scan >1s 武装确认。"""

    def setUp(self):
        self.stage = FakeStage()
        self.spec = FakeSpec()
        self.energy = FakeEnergy()
        self.watch = FakeWatch()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)

    def test_slow_energy_start_after_stop_pauses(self):
        # 能量计 start 阻塞期间 stop 调用，start 返回后 coordinator 应 pause
        class SlowEnergy(FakeEnergy):
            def start(self, **kw):
                time.sleep(0.3)  # 模拟慢启动
                return super().start(**kw)
        self.energy = SlowEnergy()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)
        t = threading.Thread(target=lambda: self.coord.start('G,1,0,1'), daemon=True)
        t.start()
        time.sleep(0.05)  # 能量计还在慢启动
        self.coord.stop()
        t.join(timeout=5)
        self.assertEqual(self.coord.status()['phase'], 'stopped')
        self.assertTrue(self.energy.paused)  # start 返回后被 pause
        self.assertFalse(self.energy.monitoring)  # 不再采集
        self.assertIsNone(self.energy.collection_phase)  # 阶段已释放
        self.assertFalse(self.spec.measuring)  # 光谱仪未启动

    def test_slow_spec_arming_waits_before_mono_start(self):
        # 光谱仪 start_scan >1s：coordinator 应等待武装完成后才设 _mono_start
        class SlowSpec(FakeSpec):
            def __init__(self):
                super().__init__()
                self._armed_event.clear()
                self._armed_ok = False
            def start_measure(self, **kwargs):
                self.measuring = True
                time.sleep(0.5)  # 模拟慢 start_scan
                self._armed_event.set()
                self._armed_ok = True
        self.spec = SlowSpec()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)
        self.coord.start('G,1,0,1')
        # _mono_start 应在光谱仪武装完成后（0.5s 后）才设置
        self.assertIsNotNone(self.coord._mono_start)
        self.coord.stop()

    def test_spec_arming_failure_stops_coordinator(self):
        # 光谱仪 start_scan 失败：coordinator 应停止
        class FailSpec(FakeSpec):
            def __init__(self):
                super().__init__()
                self._armed_event.clear()
            def start_measure(self, **kwargs):
                self.measuring = True
                self._armed_event.set()  # 即使失败也设置（模拟 finally）
            def wait_armed(self, timeout=5.0):
                return False  # 模拟武装失败
        self.spec = FailSpec()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)
        self.coord.start('G,1,0,1')
        self.assertEqual(self.coord.status()['phase'], 'error')
        self.assertIsNone(self.energy.collection_phase)


class SlowStartRestartTests(unittest.TestCase):
    """确定性回归：旧 start 在 energy.start 被 Event 阻塞；stop 完成；
    新 start 返回 CoordinatorError；放行旧 energy.start 后新一轮正常开始。"""

    def test_slow_energy_start_blocks_restart(self):
        entered = threading.Event()
        release = threading.Event()
        spec_starts = []

        class BlockedEnergy(FakeEnergy):
            def start(self, **kw):
                entered.set()
                release.wait(timeout=10)
                return super().start(**kw)

        class RecordingSpec(FakeSpec):
            def start_measure(self, **kwargs):
                spec_starts.append(kwargs.get('delay_us'))
                return super().start_measure(**kwargs)

        energy = BlockedEnergy()
        spec = RecordingSpec()
        stage = FakeStage()
        watch = FakeWatch()
        coord = ExperimentCoordinator(
            stage_manager=stage, spectrometer_manager=spec,
            energymeter_manager=energy, watch_manager=watch)

        t = threading.Thread(target=lambda: coord.start('G,1,0,1'), daemon=True)
        t.start()
        self.assertTrue(_wait_for(lambda: entered.is_set(), timeout=5))

        coord.stop()
        self.assertEqual(coord.status()['phase'], 'stopped')

        with self.assertRaises(CoordinatorError):
            coord.start('G,2,0,1', spec_params={'delay_us': 2})
        self.assertEqual(spec_starts, [])

        release.set()
        t.join(timeout=5)

        self.assertEqual(coord.status()['phase'], 'stopped')

        coord.start('G,3,0,1')
        self.assertEqual(coord.status()['phase'], 'pre_roll')
        self.assertEqual(len(spec_starts), 1)  # 只调用一次（新一轮）
        coord.stop()


class ModernRunLifecycleTests(unittest.TestCase):
    """现代光谱仪管理器：run 计数复位、run 所有权条件停止、运行阶段错误。"""

    def setUp(self):
        self.stage = FakeStage()
        self.spec = ModernSpec()
        self.energy = FakeEnergy()
        self.watch = FakeWatch()
        self.coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=self.spec,
            energymeter_manager=self.energy, watch_manager=self.watch)

    def test_modern_manager_count_resets_per_run(self):
        # 现代管理器每次 run 复位帧计数：delta 等于本轮帧数，不叠加历史
        self.coord.start('G,1,0,1', spec_params={'frame_count': 3})
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.spec.emit_frame()
        self.spec.emit_frame()
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['spec_frames_delta'] == 3))
        self.coord.stop()

    def test_stop_does_not_stop_unrelated_later_run(self):
        # 协调器 stop 只停自己拥有的 run；run_id 已切换到后续直连 run 时不误停
        self.coord.start('G,1,0,1', spec_params={'frame_count': 3})
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        # 模拟外部启动了一个新的直接 run
        self.spec.run_id = 'run-9'
        self.spec.frames = 99
        self.coord.stop()
        self.assertEqual(self.spec.stop_calls, ['run-1'])  # 携带本 run 的 run_id
        self.assertFalse(self.spec.stopped)  # 现代管理器拒绝停止无关 run
        self.assertEqual(self.coord.status()['phase'], 'stopped')

    def test_uses_start_return_run_id_before_replacement(self):
        # start_measure 返回立即被替换为新 run：协调器采纳返回的 run-1，不采纳外来 run-9
        self.coord.start('G,1,0,1', spec_params={'frame_count': 3})
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.spec.run_id = 'run-9'
        self.spec.frames = 99
        self.coord.stop()
        self.assertEqual(self.spec.stop_calls, ['run-1'])
        self.assertFalse(self.spec.stopped)

    def test_modern_manager_without_returned_token_refuses_unsafe_stop(self):
        # 现代管理器声明 run_id 但未返回 token：拒绝不安全清理
        spec = NoTokenModernSpec()
        spec.start_measure(frame_count=3)
        coord = ExperimentCoordinator(
            stage_manager=self.stage, spectrometer_manager=spec,
            energymeter_manager=self.energy, watch_manager=self.watch)
        coord.start('G,1,0,1', spec_params={'frame_count': 3})
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        spec.last_error = '采集超时'
        self.assertFalse(_wait_for(lambda: coord.status()['phase'] == 'error', timeout=1.0))
        coord.stop()
        self.assertEqual(spec.stop_calls, [])  # 拒绝不安全清理

    def test_pre_roll_error_fails_flow(self):
        # pre_roll 阶段本 run 返回错误 → 准确失败并清理
        self.coord.start('G,1,0,1', spec_params={'frame_count': 3})
        self.spec.last_error = '采集超时：设备未返回任何光谱数据'
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'error'))
        self.assertIn('采集超时', self.coord.status()['last_error'])
        self.assertTrue(self.spec.stopped)
        self.assertTrue(self.energy.paused)
        self.assertIsNone(self.energy.collection_phase)

    def test_running_stage_error_fails_flow(self):
        # running 阶段本 run 返回错误 → 准确失败并清理本 run 设备
        self.coord.start('G,1,0,1', spec_params={'frame_count': 3})
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.spec.last_error = '轮询连续失败：设备无响应'
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'error'))
        self.assertIn('轮询连续失败', self.coord.status()['last_error'])
        self.assertTrue(self.spec.stopped)
        self.assertTrue(self.energy.paused)
        self.assertIsNone(self.energy.collection_phase)

    def test_running_stage_error_on_other_run_ignored(self):
        # running 阶段：错误属于无关 run → 不误失败本协调器
        self.coord.start('G,1,0,1', spec_params={'frame_count': 3})
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.spec.run_id = 'run-9'
        self.spec.last_error = '无关 run 错误'
        time.sleep(0.5)
        self.assertNotEqual(self.coord.status()['phase'], 'error')
        self.coord.stop()

    def test_requested_frame_count_stops_spectrometer_only(self):
        # 达到请求光谱帧数：仅停光谱仪，位移平台继续
        self.coord.start('G,1,0,1', spec_params={'frame_count': 2})
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.spec.emit_frame()
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.spec.stopped))
        self.assertTrue(self.stage.running)  # 平台未被停止
        self.assertFalse(self.energy.paused)  # 能量计未被停止
        self.coord.stop()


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
        self.assertEqual(body['phase'], 'pre_roll')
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
