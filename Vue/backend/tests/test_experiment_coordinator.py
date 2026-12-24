"""One-click coordinator unit tests: first-frame state machine + HTTP/SSE routes. Pure unittest."""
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

from simlibs_ui import experiment_energymeter as em
from simlibs_ui import experiment_coordinator as coord_mod
from simlibs_ui.experiment_coordinator import (
    COORDINATOR_CLOSE_SENTINEL, CoordinatorError, ExperimentCoordinator, _CoordinatorQueue,
)


def _wait_for(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class FakeClock:
    """Controllable monotonic clock for deterministic auto-home timing tests."""

    def __init__(self, start=1000.0):
        self.now_value = float(start)

    def now(self):
        return self.now_value

    def advance(self, seconds):
        self.now_value += float(seconds)


class FakeTimeModule:
    """Patched into the coordinator module: monotonic() is controllable,
    time.time() mirrors the same fake clock so ended_at stays deterministic."""

    def __init__(self, clock):
        self._clock = clock

    def monotonic(self):
        return self._clock.now()

    def time(self):
        return self._clock.now()

    def __getattr__(self, name):
        return getattr(time, name)


class FakeStage:
    def __init__(self):
        self.running = False
        self.paused = False
        self.lines = []
        self.op_seq = 0
        self.home_calls = []
        self.stopped = False
        self.stop_seq = None
        self.home_seq = None
        self.stop_calls = 0
        self.homing = False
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
        self.x_state = 1
        self.x_pos = 1.0

    def home(self, axis):
        self.op_seq += 1
        self.home_calls.append(axis)
        self.home_seq = self.op_seq

    def stop(self):
        self.stop_calls += 1
        self.op_seq += 1
        self.running = False
        self.stopped = True
        self.x_state = 0
        self.y_state = 0
        self.stop_seq = self.op_seq

    def read_status(self):
        return {'initialized': True, 'script_running': self.running, 'script_paused': self.paused,
                'x_state': self.x_state, 'y_state': self.y_state,
                'x_pos': self.x_pos, 'y_pos': self.y_pos, 'homing': self.homing}


class FakeSpec:
    def __init__(self, defer_armed=False):
        self.frames = 0
        self.measuring = False
        self.stopped = False
        self.frame_limit = 50
        self._stop_event = threading.Event()
        self._armed_event = threading.Event()
        self._armed_ok = False
        self._defer_armed = defer_armed
        self._sub_shots = []

    def start_measure(self, **kwargs):
        self.measuring = True
        if not self._defer_armed:
            self.release_armed()

    def release_armed(self, ok=True):
        self._armed_ok = ok
        self._armed_event.set()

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
        return {'frames_acquired': self.frames, 'last_error': None, 'measuring': self.measuring,
                'frame_count': self.frame_limit}

    def emit_frame(self):
        self.frames += 1
        self._sub_shots.append((time.monotonic(), 'label-%d' % self.frames))

    def get_sub_shots(self, run_id=None):
        return list(self._sub_shots)


class FakeEnergy:
    def __init__(self):
        self.shots = 0
        self.connected = False
        self.paused = False
        self.collection_phase = None
        self.monitoring = False
        self.calls = []
        self.history = []

    def start_deferred(self, **kwargs):
        self.calls.append(('start_deferred', kwargs))
        self.connected = True
        self.monitoring = True
        self.paused = False
        return self.status()

    def start(self, **kwargs):
        self.calls.append(('start', kwargs))
        self.connected = True
        self.monitoring = True

    def release_deferred_gate(self, **kwargs):
        self.calls.append(('release_deferred_gate', kwargs))
        return self.status()

    def pause(self):
        self.paused = True
        self.monitoring = False

    def set_collection_phase(self, phase):
        self.collection_phase = phase

    def set_shot_meta_provider(self, provider):
        self.provider = provider

    def set_sub_shot_provider(self, provider, averages_target=None):
        self.provider = provider
        self.averages_target = averages_target

    def sync_sub_shots(self, shot_meta=None):
        self.calls.append(('sync_sub_shots', shot_meta))
        return False

    def cancel_deferred_gate(self):
        self.calls.append(('cancel_deferred_gate',))
        return self.status()

    def stop(self):
        self.connected = False

    def status(self):
        return {'shot_count': self.shots, 'connected': self.connected, 'paused': self.paused,
                'history': list(self.history)}

    def is_connected(self):
        return self.connected

    def emit_shot(self):
        self.shots += 1
        self.history.append({'value': float(self.shots), 'one_click': True,
                             'spec_frame_index': 1, 'spec_sub_shot_index': 1})


class FakeWatch:
    def __init__(self):
        self.count = 0

    def status(self):
        return {'imported_count': self.count}

    def import_latest(self, directory=None):
        self.count += 1
        return self.status()


class ModernSpec:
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
        self._sub_shots = []

    def start_measure(self, **kwargs):
        self.measuring = True
        self.run_id = 'run-1'
        self.frames = 0
        self.requested_frames = int(kwargs.get('frame_count', 50))
        self._armed_event.set()
        self._armed_ok = True
        return {'run_id': self.run_id, 'frame_count': self.requested_frames}

    def stop(self, run_id=None):
        self.stop_calls.append(run_id)
        if run_id is not None and run_id != self.run_id:
            return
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
        self._sub_shots.append((time.monotonic(), 'label-%d' % self.frames))

    def get_sub_shots(self, run_id=None):
        return list(self._sub_shots)

def make_coord(stage=None, spec=None, energy=None, watch=None):
    stage = stage or FakeStage()
    spec = spec or FakeSpec()
    energy = energy or FakeEnergy()
    watch = watch or FakeWatch()
    return ExperimentCoordinator(
        stage_manager=stage, spectrometer_manager=spec,
        energymeter_manager=energy, watch_manager=watch), stage, spec, energy, watch


class CoordinatorStateTests(unittest.TestCase):
    def setUp(self):
        self.coord, self.stage, self.spec, self.energy, self.watch = make_coord()

    def test_full_flow_completed(self):
        self.coord.start('G,1,0,1')
        self.assertEqual(self.coord.status()['phase'], 'waiting_spectrum')
        self.assertTrue(self.energy.connected)
        self.assertTrue(self.spec.measuring)
        self.assertFalse(self.stage.running)
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.assertTrue(self.stage.running)
        self.assertEqual(self.stage.lines, ['G,1,0,1'])
        self.spec.emit_frame()
        self.energy.emit_shot()
        self.stage.running = False
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'completed'))
        self.assertTrue(self.spec.stopped)
        self.assertTrue(self.energy.paused)
        self.assertEqual(self.coord.status()['spec_frames_delta'], 2)
        self.assertEqual(self.coord.status()['energy_shots_delta'], 1)
        self.assertEqual(self.stage.home_calls, [])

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
        self.coord.start('G,100000,0,1')
        self.coord.stop()

    def test_start_requires_spectrometer(self):
        with self.assertRaises(CoordinatorError):
            self.coord.start('G,1,0,1', use_spectrometer=False)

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
        self.spec.status = lambda: {'frames_acquired': 0, 'last_error': 'spectrometer boom'}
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

    def test_running_stage_homing_stops_without_stage_stop(self):
        """running 阶段平台进入回零（script_running=False, homing=True）：
        协调器停止光谱仪与能量计并退出，绝不 stage.stop()。"""
        class HomeStage(FakeStage):
            def __init__(self):
                super().__init__()
                self.homing = False
            def read_status(self):
                st = super().read_status()
                st['homing'] = self.homing
                return st
        coord, stage, spec, energy, watch = make_coord(stage=HomeStage())
        coord.start('G,1,0,1')
        spec.emit_frame()
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        self.assertTrue(stage.running)
        stage.homing = True
        stage.running = False
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'stopped'))
        self.assertEqual(coord.status()['message'], '位移平台正在回零，已停止联合采集')
        self.assertFalse(stage.stopped)
        self.assertTrue(spec.stopped)
        self.assertTrue(energy.paused)


class NoAutoHomeTests(unittest.TestCase):
    """One-click collection must never trigger automatic dual-axis homing."""

    def setUp(self):
        self.coord, self.stage, self.spec, self.energy, self.watch = make_coord()
        self.addCleanup(self.coord.shutdown)

    def test_completed_does_not_home(self):
        self.coord.start('G,1,0,1')
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.stage.running = False
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'completed'))
        time.sleep(0.2)
        self.assertEqual(self.stage.home_calls, [])

    def test_stop_does_not_home(self):
        self.coord.start('G,1,0,1')
        self.coord.stop()
        time.sleep(0.2)
        self.assertEqual(self.stage.home_calls, [])

    def test_overspeed_script_rejected_before_instruments(self):
        class RejectingStage(FakeStage):
            def _validate_script_within_limits(self, lines):
                raise RuntimeError('X axis would exceed limits')
        coord, stage, spec, energy, watch = make_coord(stage=RejectingStage())
        with self.assertRaises(CoordinatorError) as ctx:
            coord.start('G,100000,0,1')
        self.assertIn('预检', str(ctx.exception))
        self.assertFalse(spec.measuring)
        self.assertFalse(energy.connected)


class FirstFrameTests(unittest.TestCase):
    def setUp(self):
        self.coord, self.stage, self.spec, self.energy, self.watch = make_coord()

    def test_no_first_frame_stays_waiting(self):
        self.coord.start('G,1,0,1')
        self.assertEqual(self.coord.status()['phase'], 'waiting_spectrum')
        time.sleep(1.1)
        self.assertEqual(self.coord.status()['phase'], 'waiting_spectrum')
        self.assertFalse(self.stage.running)
        self.assertEqual(self.stage.lines, [])
        self.coord.stop()

    def test_start_clears_energy_history_and_pushes_params(self):
        self.coord.start('G,1,0,1', energy_params={'wavelength_nm': 1064})
        start_calls = [c for c in self.energy.calls if c[0] == 'start']
        self.assertTrue(start_calls)
        self.assertEqual(start_calls[0][1].get('wavelength_nm'), 1064)
        self.assertFalse(start_calls[0][1].get('defer_display'))
        self.assertTrue(start_calls[0][1].get('clear_history'))
        self.assertEqual(self.energy.collection_phase, 'pre_roll')
        self.assertTrue(self.energy.monitoring)
        self.coord.stop()

    def test_one_click_with_averages_starts_live_monitoring(self):
        # averages=5 同样必须实时可见启动（defer_display=False），绝不静默 start_deferred
        self.coord.start('G,1,0,1', spec_params={'averages': 5})
        start_calls = [c for c in self.energy.calls if c[0] == 'start']
        self.assertTrue(start_calls)
        self.assertFalse(start_calls[0][1].get('defer_display'))
        self.assertFalse(any(c[0] == 'start_deferred' for c in self.energy.calls))
        self.assertEqual(self.energy.collection_phase, 'pre_roll')
        self.assertTrue(self.energy.monitoring)
        self.coord.stop()

    def test_two_round_clears_previous_spectrum_and_energy(self):
        """两轮采集：第二轮 start_measure 清上轮光谱显示数据，
        start_deferred(clear_history=True) 清能量统计。"""
        self.coord.start('G,1,0,1')
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.stage.running = False
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'completed'))
        self.coord.stop()
        # 第二轮：start_measure 被调用（内部清光谱显示数据），
        # start_deferred(clear_history=True) 清能量统计
        start_calls = self.spec.start_measure.__self__ if hasattr(self.spec.start_measure, '__self__') else None
        energy_calls_before = len(self.energy.calls)
        self.coord.start('G,1,0,1')
        self.assertEqual(self.coord.status()['phase'], 'waiting_spectrum')
        self.assertGreater(len(self.energy.calls), energy_calls_before)
        start_calls = [c for c in self.energy.calls if c[0] == 'start' and c[1].get('clear_history')]
        self.assertTrue(start_calls)
        self.coord.stop()

    def test_rejected_start_does_not_clear_old_data(self):
        """运行中重复点击启动：不得清掉旧数据。"""
        self.coord.start('G,1,0,1')
        energy_calls_before = len(self.energy.calls)
        with self.assertRaises(CoordinatorError):
            self.coord.start('G,1,0,1')
        self.assertEqual(len(self.energy.calls), energy_calls_before)
        self.coord.stop()

    def test_force_libs_mode(self):
        captured = {}
        orig = self.spec.start_measure

        def capture(**kw):
            captured.update(kw)
            return orig(**kw)
        self.spec.start_measure = capture
        self.coord.start('G,1,0,1', spec_params={'integration_time_ms': 2.0, 'averages': 3})
        self.assertEqual(captured.get('mode'), 'libs')
        self.assertEqual(captured.get('trigger_mode'), 'hardware')
        self.assertEqual(captured.get('integration_time_ms'), 2.0)
        self.coord.stop()

    def test_first_frame_starts_energy_and_stage(self):
        self.coord.start('G,1,0,1')
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.assertTrue(self.stage.running)
        self.assertEqual(self.stage.lines, ['G,1,0,1'])
        self.assertEqual(self.energy.collection_phase, 'stage_moving')
        self.coord.stop()

    def test_running_stop_does_not_home(self):
        self.coord.start('G,1,0,1')
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.coord.stop()
        time.sleep(0.2)
        self.assertEqual(self.stage.home_calls, [])

    def test_waiting_stop_no_home_and_no_stage(self):
        self.coord.start('G,1,0,1')
        self.coord.stop()
        self.assertFalse(self.stage.running)
        self.assertEqual(self.stage.lines, [])
        time.sleep(0.2)
        self.assertEqual(self.stage.home_calls, [])

    def test_soft_limit_interrupt_no_home(self):
        self.coord.start('G,1,0,1')
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.stage.paused = True
        self.stage.running = False
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'stopped'))
        time.sleep(0.2)
        self.assertEqual(self.stage.home_calls, [])

    def test_spec_arming_timeout_fails(self):
        class FailSpec(FakeSpec):
            def wait_armed(self, timeout=5.0):
                return False
        coord, stage, _spec, energy, watch = make_coord(spec=FailSpec())
        coord.start('G,1,0,1')
        self.assertEqual(coord.status()['phase'], 'error')
        self.assertIsNone(energy.collection_phase)

    def test_running_spec_error_stops_stage_and_energy(self):
        self.coord.start('G,1,0,1')
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.spec.status = lambda: {'frames_acquired': 0, 'last_error': 'poll failed'}
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'error'))
        self.assertTrue(self.stage.stopped)
        self.assertTrue(self.energy.paused)

    def test_run_id_ownership_isolation(self):
        spec = ModernSpec()
        coord, stage, _spec, energy, watch = make_coord(spec=spec)
        coord.start('G,1,0,1', spec_params={'frame_count': 3})
        spec.emit_frame()
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        spec.run_id = 'run-9'
        spec.frames = 99
        coord.stop()
        self.assertEqual(spec.stop_calls, ['run-1'])
        self.assertFalse(spec.stopped)

    def test_repeated_run(self):
        self.coord.start('G,1,0,1')
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.stage.running = False
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'completed'))
        self.coord.start('G,1,0,1')
        self.assertEqual(self.coord.status()['phase'], 'waiting_spectrum')
        self.coord.stop()

    def test_requested_frame_count_completes_stops_all_and_homes(self):
        clock = self._patch_clock()
        self.spec.frame_limit = 2
        self.coord.start('G,1,0,1', spec_params={'frame_count': 2})
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.assertTrue(self.stage.running)
        self.assertFalse(self.energy.paused)
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'waiting_home'))
        status = self.coord.status()
        self.assertTrue(status['active'])
        self.assertTrue(self.spec.stopped)
        self.assertTrue(self.energy.paused)
        self.assertTrue(self.stage.stopped)
        self.assertFalse(self.stage.running)
        # 5 秒前不得回零
        clock.advance(4.9)
        time.sleep(0.3)
        self.assertEqual(self.stage.home_calls, [])
        self.assertEqual(self.coord.status()['phase'], 'waiting_home')
        self.assertIn('秒后自动双轴回零', self.coord.status()['message'])
        # 到时仅一次双轴回零
        clock.advance(0.2)
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'completed'))
        self.assertEqual(self.stage.home_calls, ['both'])
        self.assertLess(self.stage.stop_seq, self.stage.home_seq)
        status = self.coord.status()
        self.assertFalse(status['active'])
        self.assertEqual(status['spec_frames_delta'], 2)
        self.assertIn('已启动双轴回零', status['message'])

    def test_requested_frame_count_home_failure_still_completes(self):
        class BrokenHomeStage(FakeStage):
            def home(self, axis):
                raise RuntimeError('home boom')
        stage = BrokenHomeStage()
        coord, _stage, spec, energy, watch = make_coord(stage=stage)
        clock = FakeClock()
        patcher = patch.object(coord_mod, 'time', FakeTimeModule(clock))
        patcher.start()
        self.addCleanup(patcher.stop)
        spec.frame_limit = 2
        coord.start('G,1,0,1', spec_params={'frame_count': 2})
        spec.emit_frame()
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        spec.emit_frame()
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'waiting_home'))
        clock.advance(5.1)
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'completed'))
        status = coord.status()
        self.assertFalse(status['active'])
        self.assertTrue(spec.stopped)
        self.assertTrue(energy.paused)
        self.assertTrue(stage.stopped)
        self.assertIn('双轴归零失败', status['message'])

    def _patch_clock(self):
        clock = FakeClock()
        patcher = patch.object(coord_mod, 'time', FakeTimeModule(clock))
        patcher.start()
        self.addCleanup(patcher.stop)
        return clock

    def _run_to_waiting_home(self, frame_count=2):
        self.spec.frame_limit = frame_count
        self.coord.start('G,1,0,1', spec_params={'frame_count': frame_count})
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'waiting_home'))

    def test_waiting_home_stop_cancels_home(self):
        self._patch_clock()
        self._run_to_waiting_home()
        self.coord.stop()
        time.sleep(0.3)
        self.assertEqual(self.stage.home_calls, [])
        self.assertEqual(self.coord.status()['phase'], 'stopped')
        self.assertFalse(self.coord.status()['active'])
        # waiting_home stop must not call stage.stop() again (no double stop)
        self.assertEqual(self.stage.stop_calls, 1)

    def test_waiting_home_final_message_shows_sequential_association(self):
        clock = self._patch_clock()
        self.spec.frame_limit = 2
        self.coord.start('G,1,0,1', spec_params={'frame_count': 2})
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        # shots emitted before reaching target (during running); devices stopped in waiting
        self.energy.emit_shot()
        self.energy.emit_shot()
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'waiting_home'))
        clock.advance(5.1)
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'completed'))
        self.assertIn('按顺序关联 2/2 发', self.coord.status()['message'])

    def test_provider_registration_failure_is_loud(self):
        class NoProviderEnergy(FakeEnergy):
            def set_sub_shot_provider(self, provider, averages_target=None):
                raise RuntimeError('no provider')
        stage = FakeStage()
        coord, _stage, spec, energy, watch = make_coord(stage=stage)
        energy = NoProviderEnergy()
        coord = ExperimentCoordinator(
            stage_manager=stage, spectrometer_manager=spec,
            energymeter_manager=energy, watch_manager=watch)
        spec.frame_limit = 2
        coord.start('G,1,0,1', spec_params={'frame_count': 2})
        spec.emit_frame()
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'error'))
        self.assertIn('子发匹配注册失败', coord.status()['message'])

    def test_stage_stop_failure_reports_error(self):
        class BrokenStopStage(FakeStage):
            def stop(self):
                raise RuntimeError('stop boom')
        clock = FakeClock()
        patcher = patch.object(coord_mod, 'time', FakeTimeModule(clock))
        patcher.start()
        self.addCleanup(patcher.stop)
        stage = BrokenStopStage()
        coord, _stage, spec, energy, watch = make_coord(stage=stage)
        spec.frame_limit = 2
        coord.start('G,1,0,1', spec_params={'frame_count': 2})
        spec.emit_frame()
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        spec.emit_frame()
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'error'))
        coord.stop()
        status = coord.status()
        self.assertEqual(status['phase'], 'error')
        self.assertIn('位移平台停止失败', status['message'])
        self.assertIn('已取消自动回零', status['message'])
        self.assertEqual(stage.home_calls, [])

    def test_waiting_home_new_stage_op_cancels_home(self):
        self._patch_clock()
        self._run_to_waiting_home()
        self.stage.exec(['G,1,0,1'])
        time.sleep(0.3)
        self.assertEqual(self.stage.home_calls, [])
        self.assertEqual(self.coord.status()['phase'], 'completed')
        self.assertIn('已取消自动双轴回零', self.coord.status()['message'])

    def test_waiting_home_manual_home_cancels_auto_home(self):
        self._patch_clock()
        self._run_to_waiting_home()
        self.stage.home('x')
        time.sleep(0.3)
        self.assertEqual(self.stage.home_calls, ['x'])
        self.assertEqual(self.coord.status()['phase'], 'completed')
        self.assertIn('已取消自动双轴回零', self.coord.status()['message'])

    def test_waiting_home_new_round_cancels_home(self):
        self._patch_clock()
        self._run_to_waiting_home()
        self.coord.start('G,1,0,1', spec_params={'frame_count': 2})
        time.sleep(0.3)
        self.assertEqual(self.stage.home_calls, [])
        self.assertEqual(self.coord.status()['phase'], 'waiting_spectrum')
    def test_run_id_mismatch_does_not_complete(self):
        spec = ModernSpec()
        coord, stage, _spec, energy, watch = make_coord(spec=spec)
        coord.start('G,1,0,1', spec_params={'frame_count': 3})
        spec.emit_frame()
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        spec.run_id = 'run-9'
        spec.frames = 99
        time.sleep(0.3)
        status = coord.status()
        self.assertEqual(status['phase'], 'running')
        self.assertTrue(status['active'])
        self.assertFalse(stage.stopped)
        self.assertEqual(stage.home_calls, [])
        self.assertFalse(spec.stopped)
        self.assertFalse(energy.paused)
        coord.stop()


    def test_energy_params_with_duration_s_runs_through(self):
        self.coord.start('G,1,0,1', energy_params={'duration_s': 5.0, 'wavelength_nm': 1064})
        self.spec.emit_frame()
        self.assertTrue(_wait_for(lambda: self.coord.status()['phase'] == 'running'))
        start_calls = [c for c in self.energy.calls if c[0] == 'start']
        self.assertTrue(start_calls)
        self.assertNotIn('duration_s', start_calls[0][1])
        release_calls = [c for c in self.energy.calls if c[0] == 'release_deferred_gate']
        self.assertTrue(release_calls)
        self.assertEqual(release_calls[0][1].get('duration_s'), 5.0)
        self.coord.stop()
    def test_real_acquiring_false_stops_without_first_frame(self):
        class AcquiringSpec(FakeSpec):
            def status(self):
                return {'frames_acquired': self.frames, 'last_error': None,
                        'acquiring': self.measuring, 'run_id': 'run-x', 'frame_count': self.frame_limit}
        coord, stage, spec, energy, watch = make_coord(spec=AcquiringSpec())
        coord.start('G,1,0,1')
        spec.measuring = False  # 真实 SpectrometerManager 采集停止时 acquiring=False
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'stopped'))
        self.assertEqual(coord.status()['message'], '光谱仪已停止，未收到首帧光谱')
        coord.stop()


class NaturalFinishSyncTests(unittest.TestCase):
    """Stage script finishes naturally before requested_spec_frames: the coordinator
    must sync sub-shots before pausing/cancelling the energy gate, and the
    completed status must reflect the synced shot count."""

    def test_natural_finish_syncs_sub_shots_before_pause(self):
        class RecordingEnergy(FakeEnergy):
            def __init__(self):
                super().__init__()
                self.call_order = []

            def sync_sub_shots(self, shot_meta=None):
                self.call_order.append('sync_sub_shots')
                # 模拟撮合成功：把缓冲读数提升为已计数发数
                self.shots += 1
                self.history.append({'value': float(self.shots), 'one_click': True})
                return True

            def pause(self):
                self.call_order.append('pause')
                super().pause()

            def cancel_deferred_gate(self):
                self.call_order.append('cancel_deferred_gate')
                super().cancel_deferred_gate()

            def stop(self):
                self.call_order.append('stop')
                super().stop()

        class FinishingStage(FakeStage):
            def exec(self, lines):
                super().exec(lines)
                self._finished = True

            def read_status(self):
                st = super().read_status()
                if getattr(self, '_finished', False):
                    st['script_running'] = False
                return st

        stage = FinishingStage()
        spec = FakeSpec()
        energy = RecordingEnergy()
        coord, _stage, _spec, _energy, _watch = make_coord(stage=stage, spec=spec, energy=energy)
        coord.start('G,1,0,1', spec_params={'frame_count': 10})
        spec.emit_frame()
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        spec.emit_frame()  # 第二帧，仍低于目标 10 帧，走自然结束路径
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'completed'))
        status = coord.status()
        self.assertEqual(status['phase'], 'completed')
        self.assertIn('sync_sub_shots', energy.call_order)
        sync_idx = energy.call_order.index('sync_sub_shots')
        pause_idx = energy.call_order.index('pause')
        cancel_idx = energy.call_order.index('cancel_deferred_gate')
        self.assertLess(sync_idx, pause_idx)
        self.assertLess(sync_idx, cancel_idx)
        self.assertEqual(status['energy_shots_delta'], energy.shots)
        self.assertGreater(status['energy_shots_delta'], 0)
        self.assertIn('一键联合采集完成', status['message'])


class SlowStartupRaceTests(unittest.TestCase):
    def test_stop_during_slow_energy_start(self):
        class SlowEnergy(FakeEnergy):
            def start(self, **kw):
                time.sleep(0.5)
                return super().start(**kw)
        coord, stage, spec, energy, watch = make_coord(energy=SlowEnergy())
        t = threading.Thread(target=lambda: coord.start('G,1,0,1'), daemon=True)
        t.start()
        time.sleep(0.1)
        coord.stop()
        t.join(timeout=5)
        self.assertEqual(coord.status()['phase'], 'stopped')
        self.assertFalse(spec.measuring)

    def test_stop_during_slow_spec_start(self):
        class SlowSpec(FakeSpec):
            def start_measure(self, **kw):
                time.sleep(0.5)
                return super().start_measure(**kw)
        coord, stage, spec, energy, watch = make_coord(spec=SlowSpec())
        t = threading.Thread(target=lambda: coord.start('G,1,0,1'), daemon=True)
        t.start()
        time.sleep(0.1)
        coord.stop()
        t.join(timeout=5)
        self.assertEqual(coord.status()['phase'], 'stopped')
        self.assertFalse(spec.measuring)
        self.assertTrue(energy.paused)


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

        self.coord, self.stage, self.spec, self.energy, self.watch = make_coord()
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


class RecordingClient(em.MockEnergyMeterClient):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.calls = []


class _DictSpec:
    """Minimal spectrometer stub whose status() returns a fixed dict."""

    def __init__(self, status):
        self._status = dict(status)

    def status(self):
        return dict(self._status)


class ShotMetaAveragingTests(unittest.TestCase):
    """averages_target > 1 时每 N 发平均 1 帧，脉冲应归属对应光谱帧。"""

    def _make(self, status, requested_frames=0):
        coord = ExperimentCoordinator(
            stage_manager=FakeStage(), spectrometer_manager=_DictSpec(status),
            energymeter_manager=FakeEnergy(), watch_manager=FakeWatch())
        coord._use_spec = True
        coord._base_spec = 0
        coord._requested_spec_frames = requested_frames
        return coord

    def test_avg_target_one_keeps_legacy_behavior(self):
        coord = self._make({'frames_acquired': 3, 'measuring': True})
        self.assertEqual(coord._shot_meta()['spec_frame_index'], 3)

    def test_first_frame_just_completed_is_frame_1(self):
        coord = self._make({'frames_acquired': 1, 'averages_target': 10,
                            'averages_progress': 0, 'acquiring': True,
                            'last_acquired_at': time.time()})
        self.assertEqual(coord._shot_meta()['spec_frame_index'], 1)

    def test_accumulating_next_frame_is_frames_plus_1(self):
        for progress in range(1, 10):
            coord = self._make({'frames_acquired': 1, 'averages_target': 10,
                                'averages_progress': progress, 'acquiring': True})
            self.assertEqual(coord._shot_meta()['spec_frame_index'], 2,
                             msg='progress=%d' % progress)

    def test_second_frame_just_completed_stays_frame_2(self):
        coord = self._make({'frames_acquired': 2, 'averages_target': 10,
                            'averages_progress': 0, 'acquiring': True,
                            'last_acquired_at': time.time()})
        self.assertEqual(coord._shot_meta()['spec_frame_index'], 2)

    def test_third_group_first_shot_after_gap_is_frame_3(self):
        coord = self._make({'frames_acquired': 2, 'averages_target': 10,
                            'averages_progress': 0, 'acquiring': True,
                            'last_acquired_at': time.time() - 0.08})
        self.assertEqual(coord._shot_meta()['spec_frame_index'], 3)

    def test_stopped_after_frame_keeps_frame(self):
        coord = self._make({'frames_acquired': 2, 'averages_target': 10,
                            'averages_progress': 0, 'acquiring': False})
        self.assertEqual(coord._shot_meta()['spec_frame_index'], 2)

    def test_clamp_to_requested_frames(self):
        coord = self._make({'frames_acquired': 2, 'averages_target': 10,
                            'averages_progress': 0, 'acquiring': True,
                            'last_acquired_at': time.time() - 0.08},
                           requested_frames=2)
        self.assertEqual(coord._shot_meta()['spec_frame_index'], 2)

    def test_status_exception_falls_back_to_zero(self):
        class BoomSpec:
            def status(self):
                raise RuntimeError('boom')
        coord = ExperimentCoordinator(
            stage_manager=FakeStage(), spectrometer_manager=BoomSpec(),
            energymeter_manager=FakeEnergy(), watch_manager=FakeWatch())
        coord._use_spec = True
        coord._base_spec = 0
        self.assertEqual(coord._shot_meta()['spec_frame_index'], 0)

    def request(self, cmd, args=None, timeout=None):
        self.calls.append((cmd, args))
        return super().request(cmd, args, timeout)


class ShotMetaDisplacementTests(unittest.TestCase):
    """_shot_meta 记录位移传感器读数；传感器缺失/停止时不报错且不写入。"""

    def _make(self, displacement_manager=None):
        coord = ExperimentCoordinator(
            stage_manager=FakeStage(), spectrometer_manager=_DictSpec({}),
            energymeter_manager=FakeEnergy(), watch_manager=FakeWatch(),
            displacement_manager=displacement_manager)
        coord._use_spec = False
        coord._base_spec = 0
        return coord

    def test_single_mode_records_displacement(self):
        mgr = MagicMock()
        mgr.status.return_value = {
            'running': True, 'connected': True, 'mode': 'single_cont',
            'ch1': {'distance_mm': 12.345678},
            'ch2': {'distance_mm': 9.0},
        }
        coord = self._make(mgr)
        meta = coord._shot_meta()
        self.assertEqual(meta['displacement_mm'], 12.3457)
        self.assertIsNone(meta['displacement_ch2_mm'])

    def test_dual_mode_records_both_channels(self):
        mgr = MagicMock()
        mgr.status.return_value = {
            'running': True, 'connected': True, 'mode': 'dual_cont',
            'ch1': {'distance_mm': 1.2345678},
            'ch2': {'distance_mm': 0.45012},
        }
        coord = self._make(mgr)
        meta = coord._shot_meta()
        self.assertEqual(meta['displacement_mm'], 1.2346)
        self.assertEqual(meta['displacement_ch2_mm'], 0.4501)

    def test_stopped_or_absent_returns_none_without_error(self):
        stopped = MagicMock()
        stopped.status.return_value = {
            'running': False, 'connected': False, 'mode': 'single_cont',
            'ch1': {'distance_mm': None},
        }
        coord = self._make(stopped)
        self.assertIsNone(coord._shot_meta()['displacement_mm'])
        self.assertIsNone(coord._shot_meta()['displacement_ch2_mm'])
        coord_absent = self._make(None)
        self.assertIsNone(coord_absent._shot_meta()['displacement_mm'])


class GatedClient(RecordingClient):
    """Pulses are only delivered after release_pulses=True, so the first shot
    lands at the same moment as the first spectrum frame."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.release_pulses = False

    def request(self, cmd, args=None, timeout=None):
        if cmd == 'measure' and not self.release_pulses:
            return {'timeout': True}
        return super().request(cmd, args, timeout)


class GatedPulseClient(RecordingClient):
    """能量计脉冲按发释放：每调用一次 release(n) 释放 n 条真实脉冲，
    用于模拟 USB 读数晚于光谱帧到达。"""

    def __init__(self, pulses):
        super().__init__(pulses=pulses)
        self._lock = threading.Lock()
        self._released = 0

    def release(self, n=1):
        with self._lock:
            self._released += n

    def request(self, cmd, args=None, timeout=None):
        if cmd == 'measure':
            with self._lock:
                if self._idx < self._released:
                    return super().request(cmd, args, timeout)
            return {'value': None, 'unit': 'J', 'timeout': True}
        return super().request(cmd, args, timeout)



class OneClickLiveMonitoringTests(unittest.TestCase):
    # 一键采集非静默实时监控：等待首帧期间 no_pulse 点与真实脉冲均实时显示并保留。

    def _run(self, spec, energy, spec_params=None):
        stage = FakeStage()
        watch = FakeWatch()
        coord = ExperimentCoordinator(
            stage_manager=stage, spectrometer_manager=spec,
            energymeter_manager=energy, watch_manager=watch)
        t = threading.Thread(
            target=lambda: coord.start('G,1,0,1', spec_params=spec_params), daemon=True)
        t.start()
        _wait_for(lambda: energy.status()['connected'])
        _wait_for(lambda: spec.measuring)
        return coord, stage, t

    def test_waiting_for_first_frame_records_no_pulse_points(self):
        client = GatedClient(pulses=[1.0])
        energy = em.EnergyMeterManager(client_factory=lambda dll, arch: client, interval=0.02)
        spec = FakeSpec(defer_armed=True)
        coord, stage, t = self._run(spec, energy)
        deadline = time.time() + 2
        while time.time() < deadline and not any(
                p.get('no_pulse') for p in energy.get_export_history()):
            time.sleep(0.02)
        export_history = energy.get_export_history()
        self.assertTrue(any(p.get('no_pulse') for p in export_history))
        self.assertTrue(any(p.get('no_pulse') for p in energy.status()['trend_history']))
        self.assertEqual(energy.status()['shot_count'], 0)
        spec.release_armed()
        spec.emit_frame()
        client.release_pulses = True
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        self.assertTrue(_wait_for(lambda: energy.status()['shot_count'] >= 1))
        coord.stop()
        t.join(timeout=3)

    def test_pulse_during_waiting_is_kept_and_sequenced_after_first_frame(self):
        client = GatedClient(pulses=[1.0, 2.0])
        energy = em.EnergyMeterManager(client_factory=lambda dll, arch: client, interval=0.02)
        spec = FakeSpec(defer_armed=True)
        coord, stage, t = self._run(spec, energy, spec_params={'frame_count': 5})
        client.release_pulses = True
        deadline = time.time() + 2
        while time.time() < deadline and energy.status()['shot_count'] < 2:
            time.sleep(0.02)
        self.assertGreaterEqual(energy.status()['shot_count'], 2)
        pre_roll_shots = [p for p in energy.status()['history'] if p.get('phase') == 'pre_roll']
        self.assertGreaterEqual(len(pre_roll_shots), 2)
        spec.release_armed()
        spec.emit_frame()
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        time.sleep(0.2)  # 等首帧 release/backfill 完成后再追加下一发，避免竞态
        history = energy.status()['history']
        self.assertGreaterEqual(len(history), 2)
        sequenced = [p for p in history if p.get('match_basis') == 'sequence']
        # release 只给最近 1 条 pre_roll 脉冲打 Frame 1，更早的 pre_roll 保留未打标
        self.assertGreaterEqual(len(sequenced), 1)
        self.assertEqual(sequenced[0]['value'], 2.0)
        untagged = [p for p in history if p.get('value') == 1.0]
        self.assertEqual(len(untagged), 1)
        self.assertIsNone(untagged[0].get('match_basis'))
        client.pulses.append(3.0)
        self.assertTrue(_wait_for(lambda: energy.status()['shot_count'] >= 3, timeout=3))
        history = energy.status()['history']
        sequenced = [p for p in history if p.get('match_basis') == 'sequence']
        self.assertEqual(len(sequenced), 2)
        self.assertEqual(sequenced[1]['value'], 3.0)
        self.assertEqual(sequenced[1]['spec_frame_index'], 2)
        export_history = energy.get_export_history()
        real = [p for p in export_history if not p.get('no_pulse')]
        self.assertEqual([p['value'] for p in real], [1.0, 2.0, 3.0])
        coord.stop()
        t.join(timeout=3)


class DeferredGateRaceTests(unittest.TestCase):
    """Deferred gate race: energy before/after first frame, shot 1 aligned with frame 1."""
    def test_base_energy_reset_when_energy_has_history(self):
        class HistoryEnergy(FakeEnergy):
            def __init__(self):
                super().__init__()
                self.real_shots = 5
            def status(self):
                st = super().status()
                st['shot_count'] = self.real_shots
                return st
            def start_deferred(self, **kwargs):
                self.real_shots = 0  # clear_history 后清零
                return super().start_deferred(**kwargs)
            def start(self, **kwargs):
                self.real_shots = 0  # clear_history=True 后清零
                return super().start(**kwargs)
            def emit_shot(self):
                self.real_shots += 1
        energy = HistoryEnergy()
        coord, stage, spec, _e, watch = make_coord(energy=energy)
        coord.start('G,1,0,1')
        spec.emit_frame()
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        self.assertEqual(coord.status()['energy_shots_delta'], 0)
        energy.emit_shot()
        time.sleep(0.3)
        self.assertEqual(coord.status()['energy_shots_delta'], 1)
        coord.stop()

    def test_coordinator_queue_timeout_returns_none(self):
        q = _CoordinatorQueue()
        self.assertIsNone(q.get(timeout=0.01))
        q.put({'phase': 'running'})
        self.assertEqual(q.get(timeout=1)['phase'], 'running')

    def _run_with_deferred_energy(self, spec, energy, spec_params=None):
        stage = FakeStage()
        watch = FakeWatch()
        coord = ExperimentCoordinator(
            stage_manager=stage, spectrometer_manager=spec,
            energymeter_manager=energy, watch_manager=watch)
        t = threading.Thread(
            target=lambda: coord.start('G,1,0,1', spec_params=spec_params), daemon=True)
        t.start()
        _wait_for(lambda: energy.status()['connected'])
        _wait_for(lambda: spec.measuring)
        return coord, stage, t

    def test_energy_read_after_frame_matches_with_motion_coords(self):
        # Per-shot matching: a read landing after a frame matches that frame;
        # stage coords are sampled at read time (stage already moving).
        client = GatedClient(pulses=[1.0])
        energy = em.EnergyMeterManager(client_factory=lambda dll, arch: client, interval=0.02)
        spec = FakeSpec(defer_armed=True)
        coord, stage, t = self._run_with_deferred_energy(spec, energy)
        time.sleep(0.2)  # silent monitoring with no pulses yet
        self.assertEqual(energy.status()['shot_count'], 0)
        spec.release_armed()
        spec.emit_frame()  # frame 1
        client.release_pulses = True
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        self.assertTrue(_wait_for(lambda: energy.status()['shot_count'] >= 1))
        history = energy.status()['history']
        self.assertEqual(history[0]['value'], 1.0)
        self.assertTrue(history[0]['one_click'])
        self.assertEqual(history[0]['spec_frame_index'], 1)
        # 非静默实时：能量读值落在 running 阶段，位移坐标已采样（数值取决于实时时序）
        self.assertIsNotNone(history[0]['stage_x'])
        coord.stop()
        t.join(timeout=3)

    def test_first_frame_before_energy_shot(self):
        client = GatedClient(pulses=[3.0])
        energy = em.EnergyMeterManager(client_factory=lambda dll, arch: client, interval=0.02)
        spec = FakeSpec(defer_armed=True)
        coord, stage, t = self._run_with_deferred_energy(spec, energy)
        spec.release_armed()
        spec.emit_frame()
        client.release_pulses = True  # release right after the frame so the read lands within tolerance
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        self.assertTrue(_wait_for(lambda: energy.status()['shot_count'] >= 1))
        history = energy.status()['history']
        real = [p for p in history if p.get('one_click')]
        self.assertTrue(real)
        self.assertEqual(real[0]['value'], 3.0)
        self.assertEqual(real[0]['spec_frame_index'], 1)
        coord.stop()
        t.join(timeout=3)

    def test_waiting_stop_preserves_realtime_shots(self):
        client = GatedClient(pulses=[1.0, 2.0])
        energy = em.EnergyMeterManager(client_factory=lambda dll, arch: client)
        spec = FakeSpec(defer_armed=True)
        coord, stage, t = self._run_with_deferred_energy(spec, energy)
        client.release_pulses = True
        time.sleep(0.3)
        coord.stop()
        t.join(timeout=3)
        status = energy.status()
        # 非静默启动：等待首帧期间的真实脉冲已实时记录并保留
        self.assertGreaterEqual(status['shot_count'], 1)
        self.assertGreaterEqual(len(status['history']), 1)
        export_history = energy.get_export_history()
        self.assertGreaterEqual(len(export_history), status['shot_count'])

    def test_final_pulse_after_last_frame_captured_during_drain(self):
        # 最后一帧后 50–150 ms 才到达的真实脉冲，必须在能量计暂停前被排空捕获
        client = GatedPulseClient(pulses=[1.0, 2.0])
        energy = em.EnergyMeterManager(client_factory=lambda dll, arch: client, interval=0.02)
        spec = FakeSpec(defer_armed=True)
        spec.frame_limit = 2  # 目标 2 帧：第二帧到达即自然结束
        coord, stage, t = self._run_with_deferred_energy(spec, energy)
        spec.release_armed()
        spec.emit_frame()  # frame 1
        client.release(1)
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        self.assertTrue(_wait_for(lambda: energy.status()['shot_count'] >= 1))
        # 最后一帧：帧到达后才释放第二发，模拟能量计读数略晚于最后一帧
        spec.emit_frame()  # frame 2 -> 达到目标 2 帧
        time.sleep(0.02)
        client.release(1)
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'waiting_home'))
        # 排空应捕获到第二发
        self.assertEqual(energy.status()['shot_count'], 2)
        history = energy.status()['history']
        self.assertEqual(history[1]['spec_frame_index'], 2)
        self.assertEqual(history[1]['match_basis'], 'sequence')
        coord.stop()
        t.join(timeout=3)

    def test_manual_stop_stops_immediately_without_drain(self):
        client = GatedPulseClient(pulses=[1.0, 2.0])
        energy = em.EnergyMeterManager(client_factory=lambda dll, arch: client, interval=0.02)
        spec = FakeSpec(defer_armed=True)
        coord, stage, t = self._run_with_deferred_energy(spec, energy)
        spec.release_armed()
        spec.emit_frame()
        client.release(1)
        self.assertTrue(_wait_for(lambda: coord.status()['phase'] == 'running'))
        self.assertTrue(_wait_for(lambda: energy.status()['shot_count'] >= 1))
        # 手动停止：不得等待排空，立即停止
        t0 = time.time()
        coord.stop()
        elapsed = time.time() - t0
        self.assertLess(elapsed, 0.2)
        self.assertEqual(coord.status()['phase'], 'stopped')
        self.assertTrue(energy.paused)
        t.join(timeout=3)




if __name__ == '__main__':
    unittest.main()
