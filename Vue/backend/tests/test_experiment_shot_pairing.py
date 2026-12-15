"""一键联合采集逐发匹配回归：真实 ExperimentCoordinator + EnergyMeterManager 联合路径。

无硬件：模拟光谱仪提供连续 20 个子发（接收单调时间, 原始标签，间隔 100ms），
帧号由协调器按 averages_target=10 分组；模拟能量计按受控事件返回读数。
时钟为可设置的假时钟：能量返回时锁定到该发目标时间并保持到生产路径已消费，
光谱模拟记同一模拟时钟时间；用 Event 同步，不依赖真实时间等待 2ms。
验证：首组 9 发、次组第 11 发归属 9+1，第 10 发仅能量缺失，静默期不泄漏数据，
无关早到脉冲不占位。配对关系不写死在 mock，子发全部由生产分组逻辑编号。
"""
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from simlibs_ui import experiment_energymeter as em
from simlibs_ui import experiment_coordinator as coord_mod
from simlibs_ui.experiment_coordinator import ExperimentCoordinator


class SimClock:
    """可设置的假时钟：set(t) 直接设定当前模拟时间，now() 读取，不依赖真实时间。"""

    def __init__(self):
        self._t = 0.0
        self._lock = threading.Lock()

    def set(self, t):
        with self._lock:
            self._t = float(t)

    def now(self):
        with self._lock:
            return self._t


def _wait_for(predicate, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class FakeTimeModule:
    """把被测模块里的 time.monotonic() 换成假时钟，其余时间函数保持真实。"""

    def __init__(self, clock):
        object.__setattr__(self, '_clock', clock)
        object.__setattr__(self, '_real', time)

    def monotonic(self):
        return self._clock.now()

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, '_real'), name)


class SimStage:
    def __init__(self):
        self.running = False
        self.lines = []
        self.home_calls = []
        self.operation_lock = threading.Lock()

    def _validate_script_within_limits(self, lines):
        return None

    def exec(self, lines):
        self.lines = list(lines)
        self.running = True

    def stop(self):
        self.running = False

    def home(self, axis):
        self.home_calls.append(axis)

    def read_status(self):
        return {'script_running': self.running, 'script_paused': False, 'homing': False,
                'x_pos': 0.0, 'y_pos': 0.0}


class SimWatch:
    def status(self):
        return {'imported_count': 0}


class SimSpec:
    """模拟光谱仪：记录连续子发，按 averages_target 累计完成帧数，run_id 匹配。"""

    def __init__(self, run_id='run-pair-1', averages_target=10, frame_count=2):
        self.run_id = run_id
        self.averages_target = averages_target
        self.frame_count = frame_count
        self.received_averages = None
        self.received_trigger_mode = None
        self.measuring = False
        self.stopped = False
        self.frames_acquired = 0
        self.last_error = None
        self._stop_event = threading.Event()
        self._armed_event = threading.Event()
        self._armed_ok = False
        self._sub_shots = []
        self._lock = threading.Lock()

    def start_measure(self, **kwargs):
        self.measuring = True
        self.run_id = 'run-pair-1'
        self.frames_acquired = 0
        self.received_averages = kwargs.get('averages')
        self.received_trigger_mode = kwargs.get('trigger_mode')
        self._armed_event.set()
        self._armed_ok = True
        return {'run_id': self.run_id, 'frame_count': self.frame_count}

    def stop(self, run_id=None):
        self.stopped = True
        self.measuring = False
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
        return {'frames_acquired': self.frames_acquired, 'run_id': self.run_id,
                'averages_target': self.averages_target, 'averages': self.averages_target,
                'averages_progress': 0, 'measuring': self.measuring,
                'frame_count': self.frame_count, 'last_error': self.last_error}

    def record_sub_shot(self, mono_ts, label):
        with self._lock:
            self._sub_shots.append((mono_ts, label))
            n = len(self._sub_shots)
            if self.averages_target > 0 and n % self.averages_target == 0:
                self.frames_acquired = n // self.averages_target

    def get_sub_shots(self, run_id=None):
        with self._lock:
            if run_id is not None and run_id != self.run_id:
                return []
            return list(self._sub_shots)


class EventEnergyClient(em.MockEnergyMeterClient):
    """按受控事件返回能量读数；返回时锁定假时钟到目标时间，用 Event 同步。"""

    def __init__(self, values, clock, **kw):
        super().__init__(pulses=[], **kw)
        self._values = list(values)
        self._clock = clock
        self._idx = 0
        self._allow = threading.Event()
        self._returned = threading.Event()
        self.reads = []  # [(value, sampled_fake)]

    def request(self, cmd, args=None, timeout=None):
        if cmd == 'measure':
            if self._allow.is_set() and self._idx < len(self._values):
                value = self._values[self._idx]
                self._idx += 1
                sampled = self._clock.now()  # 锁定到当前假时钟目标时间
                self.reads.append((value, sampled))
                self._allow.clear()
                self._returned.set()
                return {'value': value, 'unit': 'J', 'timeout': False}
            return {'value': None, 'unit': 'J', 'timeout': True}
        return super().request(cmd, args, timeout)

    def release(self):
        self._returned.clear()
        self._allow.set()

    def wait_returned(self, timeout=2.0):
        self._returned.wait(timeout=timeout)


class ShotPairingTests(unittest.TestCase):
    """真实协调器 + 能量计联合路径：首组缺一发、次帧紧接一发，绝不报 10/10。"""

    def _build_events(self, n_shots=20, averages_target=10, early_pulse=True,
                      missing_energy=True, shot11_early=False):
        """构造受控事件序列：('energy', value, fake_target) 与 ('shot', i, fake_target)。
        缺测场景能量值序列为 [999, 1..9, 11]；完整组为 [1..10]。
        第 11 发能量按 shot11_early 决定在其光谱前/后约 2ms 放行。"""
        events = []
        values = []
        if early_pulse:
            events.append(('energy', 999.0, 0.1))
            values.append(999.0)
        for i in range(n_shots):
            target = 2.6 + i * 0.1
            has_energy = (not missing_energy) or (i < averages_target - 1) or (i == averages_target)
            if i == averages_target and has_energy:
                if shot11_early:
                    events.append(('energy', float(i + 1), target - 0.002))
                    events.append(('shot', i, target))
                else:
                    events.append(('shot', i, target))
                    events.append(('energy', float(i + 1), target + 0.002))
                values.append(float(i + 1))
            elif has_energy:
                events.append(('energy', float(i + 1), target - 0.002))
                events.append(('shot', i, target))
                values.append(float(i + 1))
            else:
                events.append(('shot', i, target))
        return events, values

    def _run_scenario(self, n_shots=20, averages_target=10, early_pulse=True,
                      missing_energy=True, shot11_early=False, lead_in_s=2.6):
        clock = SimClock()
        spec = SimSpec(averages_target=averages_target, frame_count=2)
        stage = SimStage()
        watch = SimWatch()

        events, values = self._build_events(n_shots=n_shots, averages_target=averages_target,
                                            early_pulse=early_pulse, missing_energy=missing_energy,
                                            shot11_early=shot11_early)
        t0 = 1000.0
        clock.set(t0)

        client = EventEnergyClient(values, clock)
        energy = em.EnergyMeterManager(client_factory=lambda dll, arch: client)
        coord = ExperimentCoordinator(stage_manager=stage, spectrometer_manager=spec,
                                      energymeter_manager=energy, watch_manager=watch)

        time_patches = [
            mock.patch.object(em, 'time', FakeTimeModule(clock)),
            mock.patch.object(coord_mod, 'time', FakeTimeModule(clock)),
        ]
        for p in time_patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in time_patches])

        def processed_count():
            return len(energy._matched_sub_shot_keys) + len(energy._deferred_buffer)

        def driver():
            for evt in events:
                clock.set(t0 + evt[2])  # 直接设定假时钟到该事件目标时间
                if evt[0] == 'energy':
                    before = processed_count()
                    client.release()
                    client.wait_returned()
                    # 保持假时钟到目标时间，直到生产路径已消费该发（匹配或缓冲）
                    _wait_for(lambda: processed_count() > before, timeout=5.0)
                else:
                    spec.record_sub_shot(clock.now(), 'label-%d' % (evt[1] + 1))

        thread = threading.Thread(target=driver, daemon=True)

        def cleanup():
            try:
                coord.stop()
            except Exception:
                pass
            try:
                energy.stop()
            except Exception:
                pass

        self.addCleanup(cleanup)
        return clock, spec, stage, energy, client, coord, t0, thread, events, values, lead_in_s

    def _start(self, rig, spec_params=None, energy_params=None):
        clock, spec, stage, energy, client, coord, t0, thread, events, values, lead_in_s = rig
        thread.start()
        params = dict(spec_params or {})
        params.setdefault('averages', 10)
        params.setdefault('trigger_mode', 'hardware')
        params.setdefault('trigger_edge', 'rising')
        params.setdefault('integration_time_ms', 1.05)
        coord.start('G,1,0,1', spec_params=params, energy_params=energy_params or {},
                    use_energymeter=True, use_spectrometer=True)
        return coord, energy, spec, client, t0, lead_in_s, events, values

    def test_schedule_is_exact(self):
        """独立核验调度数据本身：缺测 [999,1..9,11]，完整组 [1..10]。"""
        _, _, _, _, _, _, _, _, events, values, _ = self._run_scenario()
        self.assertEqual(values, [999.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 11.0])
        shots = [i for kind, i, _ in events if kind == 'shot']
        self.assertEqual(shots, list(range(20)))
        energies = [v for kind, v, _ in events if kind == 'energy']
        self.assertEqual(energies, [999.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 11.0])

        events_full, values_full = self._build_events(n_shots=10, averages_target=10,
                                                      early_pulse=False, missing_energy=False)
        self.assertEqual(values_full, [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0])

    def _assert_9_plus_1(self, history, spec, energy):
        """早到/晚到共用断言：修复后均应 9+1，第 11 发归第二帧第 1 发，diff<=45ms。"""
        self.assertEqual(len(history), 10, '最终可见应为 10 条（9+1），不得报 10/10')
        frame1 = [p for p in history if p.get('spec_frame_index') == 1]
        frame2 = [p for p in history if p.get('spec_frame_index') == 2]
        self.assertEqual(len(frame1), 9, '首组应为 9 发')
        self.assertEqual(len(frame2), 1, '次帧应为 1 发')
        self.assertEqual([p['value'] for p in frame1], [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0])
        self.assertEqual([p['spec_sub_shot_index'] for p in frame1], [1, 2, 3, 4, 5, 6, 7, 8, 9])
        self.assertEqual([p['value'] for p in frame2], [11.0])
        self.assertEqual(frame2[0]['spec_sub_shot_index'], 1)
        self.assertEqual(frame2[0]['spec_frame_index'], 2)
        # 第 11 发原始标签从历史 frame2[0] 断言
        self.assertEqual(frame2[0].get('spec_label'), 'label-11',
                         '第 11 发原始标签应记录在历史 frame2[0][spec_label]')
        self.assertFalse(any(p.get('spec_frame_index') == 1 and p.get('spec_sub_shot_index') == 10
                             for p in history))
        self.assertFalse(any(p.get('value') == 999.0 for p in history))
        self.assertEqual(frame1[0]['value'], 1.0)
        for p in history:
            self.assertEqual(p.get('spec_run_id'), 'run-pair-1')
            self.assertEqual(p.get('one_click'), True)
            self.assertEqual(p.get('match_basis'), 'time_estimate')
            self.assertLessEqual(p.get('match_diff_s', 99.0), 0.045,
                                 '匹配时差应约 2ms，不得放宽到 2s')
        stats = energy.status()
        self.assertEqual(stats['shot_count'], 10)
        self.assertEqual(stats['min_value'], 1.0)
        self.assertEqual(stats['max_value'], 11.0)
        self.assertAlmostEqual(stats['mean'], 5.6, places=6)

    def _run_9_plus_1(self, shot11_early):
        rig = self._run_scenario(shot11_early=shot11_early)
        coord, energy, spec, client, t0, lead_in_s, events, values = self._start(rig)
        self.assertTrue(_wait_for(lambda: energy.status()['shot_count'] >= 10, timeout=10.0))
        self.assertEqual(spec.received_averages, 10, '协调器须显式传入 averages=10')
        self.assertEqual(spec.received_trigger_mode, 'hardware', '协调器须显式传入外触发')
        self.assertEqual(len(spec.get_sub_shots()), 20)
        self.assertEqual(spec.status()['frames_acquired'], 2)
        self.assertEqual(spec.status()['run_id'], 'run-pair-1')
        self.assertEqual(spec.get_sub_shots(run_id='wrong-run'), [], '错误 run_id 不得返回子发')
        history = energy.status()['history']
        self._assert_9_plus_1(history, spec, energy)
        # 第 11 发是第 11 个子发（索引 10），其模拟时间为 spec.get_sub_shots()[10][0]
        read11 = [r for r in client.reads if r[0] == 11.0][0]
        shot11_fake = spec.get_sub_shots()[10][0]
        diff = abs(read11[1] - shot11_fake)
        self.assertLessEqual(diff, 0.045, '第 11 发能量与光谱模拟时差应约 2ms')
        if shot11_early:
            self.assertLess(read11[1], shot11_fake, '早到：第 11 发能量应早于其光谱')
        else:
            self.assertGreater(read11[1], shot11_fake, '晚到：第 11 发能量应晚于其光谱')

    def test_full_spectrum_missing_energy_reports_9_plus_1_late(self):
        """第 11 发能量晚 2ms：应归属 9+1。"""
        self._run_9_plus_1(shot11_early=False)

    def test_full_spectrum_missing_energy_reports_9_plus_1_early(self):
        """第 11 发能量早到约 2ms：修复后同样应 9+1，第 11 发归第二帧第 1 发。"""
        self._run_9_plus_1(shot11_early=True)

    def test_release_then_no_new_energy_shows_full_group(self):
        """完整组 10 发，能量先到；放行后不再来新能量，也应完整显示 10 条。"""
        rig = self._run_scenario(n_shots=10, averages_target=10, early_pulse=False,
                                 missing_energy=False, shot11_early=False)
        coord, energy, spec, client, t0, lead_in_s, events, values = self._start(rig)

        self.assertTrue(_wait_for(lambda: energy.status()['shot_count'] >= 10, timeout=8.0))
        self.assertEqual(len(client.reads), 10, '场景只安排 10 条能量读数')
        history = energy.status()['history']
        self.assertEqual(len(history), 10, '放行后无新能量也应完整显示 10 条')
        self.assertEqual([p['value'] for p in history], [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0])
        self.assertEqual([p['spec_sub_shot_index'] for p in history], [1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
        self.assertEqual([p['spec_frame_index'] for p in history], [1] * 10)
        self.assertEqual(spec.status()['frames_acquired'], 1)


    def test_silent_before_first_frame(self):
        """首帧完成前：无关早到脉冲已缓冲、历史与计数必须仍为零。"""
        clock = SimClock()
        spec = SimSpec(averages_target=10, frame_count=2)
        stage = SimStage()
        watch = SimWatch()
        t0 = 1000.0
        clock.set(t0)
        client = EventEnergyClient([999.0, 1.0], clock)
        energy = em.EnergyMeterManager(client_factory=lambda dll, arch: client)
        coord = ExperimentCoordinator(stage_manager=stage, spectrometer_manager=spec,
                                      energymeter_manager=energy, watch_manager=watch)
        time_patches = [
            mock.patch.object(em, 'time', FakeTimeModule(clock)),
            mock.patch.object(coord_mod, 'time', FakeTimeModule(clock)),
        ]
        for p in time_patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in time_patches])

        gate = threading.Event()

        def driver():
            clock.set(t0 + 0.1)
            client.release()
            client.wait_returned()
            _wait_for(lambda: len(energy._matched_sub_shot_keys) + len(energy._deferred_buffer) > 0,
                     timeout=5.0)
            clock.set(t0 + 2.6)
            spec.record_sub_shot(clock.now(), 'label-1')
            gate.wait(timeout=5.0)  # 停在首帧完成前

        thread = threading.Thread(target=driver, daemon=True)

        def cleanup():
            gate.set()
            try:
                coord.stop()
            except Exception:
                pass
            try:
                energy.stop()
            except Exception:
                pass

        self.addCleanup(cleanup)
        thread.start()
        coord.start('G,1,0,1', spec_params={'averages': 10, 'trigger_mode': 'hardware',
                                           'trigger_edge': 'rising', 'integration_time_ms': 1.05},
                    energy_params={}, use_energymeter=True, use_spectrometer=True)
        self.assertTrue(_wait_for(lambda: spec.frames_acquired == 0 or len(spec.get_sub_shots()) >= 1,
                                 timeout=5.0))
        silent = energy.status()
        self.assertEqual(silent['history'], [], '首帧前不得泄漏任何数据')
        self.assertEqual(silent['shot_count'], 0)
        self.assertIsNone(silent['last_value'])
        self.assertTrue(silent['monitoring'])


if __name__ == '__main__':
    unittest.main()
