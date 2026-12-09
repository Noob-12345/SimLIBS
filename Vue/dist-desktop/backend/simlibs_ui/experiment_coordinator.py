"""一键联合采集协调器：能量计逐脉冲 + 光谱仪等待首帧触发位移平台。

状态机：idle -> waiting_spectrum -> running -> completed/stopped/error。
任意时刻 stop() 原子同时停止三台设备。
"""
from __future__ import annotations

import threading
import time

COORDINATOR_CLOSE_SENTINEL = object()


class CoordinatorError(RuntimeError):
    """一键联合采集业务错误。"""


class ExperimentCoordinator:
    def __init__(self, stage_manager=None, spectrometer_manager=None,
                 energymeter_manager=None, watch_manager=None):
        self._stage = stage_manager
        self._spec = spectrometer_manager
        self._energy = energymeter_manager
        self._watch = watch_manager
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread = None
        self._subscribers = set()
        self._phase = 'idle'
        self._active = False
        self._message = '未启动'
        self._started_at = None
        self._stage_started_at = None
        self._ended_at = None
        self._spec_frames_delta = 0
        self._energy_shots_delta = 0
        self._use_energy = True
        self._use_spec = True
        self._trigger_source = None
        self._last_error = None
        self._stage_lines = []

    # ---- 订阅 / 广播 ----

    def subscribe(self):
        q = _CoordinatorQueue()
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subscribers.discard(q)

    def _broadcast(self):
        with self._lock:
            snapshot = self.status()
        for q in list(self._subscribers):
            try:
                q.put(snapshot)
            except Exception:
                with self._lock:
                    self._subscribers.discard(q)

    # ---- 状态 ----

    def status(self):
        with self._lock:
            return {
                'phase': self._phase,
                'active': self._active,
                'message': self._message,
                'started_at': self._started_at,
                'stage_started_at': self._stage_started_at,
                'ended_at': self._ended_at,
                'spec_frames_delta': self._spec_frames_delta,
                'energy_shots_delta': self._energy_shots_delta,
                'use_energymeter': self._use_energy,
                'use_spectrometer': self._use_spec,
                'trigger_source': self._trigger_source,
                'last_error': self._last_error,
            }

    # ---- 启动 ----

    def start(self, stage_script, spec_params=None, energy_params=None,
              use_energymeter=True, use_spectrometer=True):
        if isinstance(stage_script, str):
            raw_lines = [ln for ln in stage_script.split(chr(10)) if ln.strip()]
        elif isinstance(stage_script, (list, tuple)):
            raw_lines = [str(ln).strip() for ln in stage_script if str(ln).strip()]
        else:
            raise CoordinatorError('位移脚本必须为字符串或行列表')
        if not raw_lines:
            raise CoordinatorError('位移脚本不能为空')
        stage_lines = [ln.strip() for ln in raw_lines]
        with self._lock:
            if self._active:
                raise CoordinatorError('一键采集正在进行中，请先停止后再启动')
            if self._stage is None:
                raise CoordinatorError('位移平台管理器未初始化')
            try:
                self._stage._validate_script_within_limits(stage_lines)
            except Exception as exc:
                raise CoordinatorError('位移脚本软限位预检未通过：%s' % exc) from exc
            base_spec = 0
            base_watch = 0
            base_energy = 0
            if self._spec is not None:
                try:
                    base_spec = (self._spec.status().get('frames_acquired', 0) or 0)
                except Exception:
                    base_spec = 0
            if self._watch is not None:
                try:
                    base_watch = (self._watch.status().get('imported_count', 0) or 0)
                except Exception:
                    base_watch = 0
            if self._energy is not None:
                try:
                    base_energy = (self._energy.status().get('shot_count', 0) or 0)
                except Exception:
                    base_energy = 0

            self._stop_event.clear()
            self._phase = 'waiting_spectrum'
            self._active = True
            self._message = '已启动能量计逐脉冲测量，正在等待光谱仪首帧触发位移平台…'
            self._started_at = time.time()
            self._stage_started_at = None
            self._ended_at = None
            self._spec_frames_delta = 0
            self._energy_shots_delta = 0
            self._use_energy = bool(use_energymeter)
            self._use_spec = bool(use_spectrometer)
            self._trigger_source = None
            self._last_error = None
            self._stage_lines = list(stage_lines)
            self._base_spec = base_spec
            self._base_watch = base_watch
            self._base_energy = base_energy

        # 立刻启动能量计
        if use_energymeter:
            try:
                self._energy.start(**(energy_params or {}))
            except Exception as exc:
                self._fail(exc, '能量计启动失败')
                raise CoordinatorError('能量计启动失败：%s' % exc) from exc

        # 启动光谱仪等待采集
        if use_spectrometer:
            try:
                self._spec.start_measure(**(spec_params or {}))
            except Exception as exc:
                try:
                    if self._use_energy and self._energy is not None:
                        self._energy.pause()
                except Exception:
                    pass
                self._fail(exc, '光谱仪启动失败')
                raise CoordinatorError('光谱仪启动失败：%s' % exc) from exc

        self._broadcast()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    # ---- 停止 ----

    def stop(self):
        with self._lock:
            if not self._active and self._phase in ('idle', 'completed', 'stopped', 'error'):
                self._broadcast()
                return self.status()
            self._stop_event.set()
        # 原子同时停止三台设备，单台异常不阻断其余
        for mgr, method in ((self._stage, 'stop'), (self._spec, 'stop'),
                            (self._energy, 'pause')):
            if mgr is None:
                continue
            try:
                getattr(mgr, method)()
            except Exception:
                pass
        with self._lock:
            self._phase = 'stopped'
            self._active = False
            self._ended_at = time.time()
            self._message = '已停止一键联合采集'
        self._broadcast()
        return self.status()

    def shutdown(self):
        self.stop()
        with self._lock:
            for q in list(self._subscribers):
                try:
                    q.put(COORDINATOR_CLOSE_SENTINEL)
                except Exception:
                    pass
            self._subscribers.clear()

    # ---- 内部 ----

    def _fail(self, exc, prefix):
        with self._lock:
            self._active = False
            self._phase = 'error'
            self._ended_at = time.time()
            self._last_error = '%s：%s' % (prefix, exc)
            self._message = self._last_error
        self._broadcast()

    def _spec_frame_count(self):
        if self._spec is None:
            return 0
        try:
            return (self._spec.status().get('frames_acquired', 0) or 0)
        except Exception:
            return 0

    def _watch_count(self):
        if self._watch is None:
            return 0
        try:
            return (self._watch.status().get('imported_count', 0) or 0)
        except Exception:
            return 0

    def _energy_shots(self):
        if self._energy is None:
            return 0
        try:
            return (self._energy.status().get('shot_count', 0) or 0)
        except Exception:
            return 0

    def _stage_running(self):
        if self._stage is None:
            return False
        try:
            st = self._stage.read_status()
            return bool(st.get('script_running'))
        except Exception:
            return False

    def _stage_paused(self):
        if self._stage is None:
            return False
        try:
            st = self._stage.read_status()
            return bool(st.get('script_paused'))
        except Exception:
            return False

    def _loop(self):
        stage_started = False
        grace_deadline = None
        last_delta_broadcast = 0.0
        last_sent_deltas = (0, 0)
        try:
            while not self._stop_event.is_set():
                with self._lock:
                    phase = self._phase
                if phase == 'waiting_spectrum':
                    if self._use_energy:
                        with self._lock:
                            self._energy_shots_delta = self._energy_shots() - self._base_energy
                            cur_deltas = (self._spec_frames_delta, self._energy_shots_delta)
                        now = time.time()
                        if cur_deltas != last_sent_deltas and now - last_delta_broadcast >= 0.2:
                            last_sent_deltas = cur_deltas
                            last_delta_broadcast = now
                            self._broadcast()
                    triggered = False
                    src = None
                    if self._use_spec:
                        cur = self._spec_frame_count()
                        if cur > self._base_spec:
                            triggered = True
                            src = 'direct'
                    if not triggered and self._watch is not None:
                        wc = self._watch_count()
                        if wc > self._base_watch:
                            triggered = True
                            src = 'watch'
                    if triggered:
                        with self._lock:
                            self._trigger_source = src
                            self._phase = 'running'
                            self._stage_started_at = time.time()
                            self._message = '光谱仪已触发，位移平台运行中（同步采集光谱与能量）'
                        try:
                            self._stage.exec(list(self._stage_lines))
                        except Exception as exc:
                            if self._spec is not None:
                                try:
                                    self._spec.stop()
                                except Exception:
                                    pass
                            if self._use_energy and self._energy is not None:
                                try:
                                    self._energy.pause()
                                except Exception:
                                    pass
                            self._fail(exc, '位移平台启动失败')
                            return
                        stage_started = False
                        grace_deadline = time.time() + 0.5
                        self._broadcast()
                        continue
                    # 光谱仪直连异常停止
                    if self._use_spec:
                        try:
                            last_err = self._spec.status().get('last_error')
                        except Exception:
                            last_err = None
                        if last_err:
                            if self._spec is not None:
                                try:
                                    self._spec.stop()
                                except Exception:
                                    pass
                            if self._use_energy and self._energy is not None:
                                try:
                                    self._energy.pause()
                                except Exception:
                                    pass
                            self._fail(Exception(last_err), '光谱仪采集异常停止')
                            return
                    time.sleep(0.02)
                elif phase == 'running':
                    with self._lock:
                        if self._use_spec:
                            self._spec_frames_delta = self._spec_frame_count() - self._base_spec
                        if self._use_energy:
                            self._energy_shots_delta = self._energy_shots() - self._base_energy
                        cur_deltas = (self._spec_frames_delta, self._energy_shots_delta)
                    now = time.time()
                    if cur_deltas != last_sent_deltas and now - last_delta_broadcast >= 0.2:
                        last_sent_deltas = cur_deltas
                        last_delta_broadcast = now
                        self._broadcast()
                    if not stage_started:
                        if self._stage_running() or (grace_deadline is not None and time.time() >= grace_deadline):
                            stage_started = True
                        else:
                            time.sleep(0.02)
                            continue
                    st = self._stage_read_status_safe()
                    if st is not None and not st.get('script_running'):
                        if st.get('script_paused'):
                            if self._spec is not None:
                                try:
                                    self._spec.stop()
                                except Exception:
                                    pass
                            if self._use_energy and self._energy is not None:
                                try:
                                    self._energy.pause()
                                except Exception:
                                    pass
                            with self._lock:
                                self._phase = 'stopped'
                                self._active = False
                                self._ended_at = time.time()
                                self._message = '位移平台被软限位/急停打断，已停止联合采集'
                            self._broadcast()
                            return
                        # 脚本自然跑完
                        if self._spec is not None:
                            try:
                                self._spec.stop()
                            except Exception:
                                pass
                        if self._use_energy and self._energy is not None:
                            try:
                                self._energy.pause()
                            except Exception:
                                pass
                        with self._lock:
                            self._phase = 'completed'
                            self._active = False
                            self._ended_at = time.time()
                            self._message = '一键联合采集完成（光谱 +%d 帧 · 能量计 +%d 发）' % (
                                self._spec_frames_delta, self._energy_shots_delta)
                        self._broadcast()
                        return
                    time.sleep(0.02)
                else:
                    return
        except Exception as exc:
            self._fail(exc, '协调线程异常')

    def _stage_read_status_safe(self):
        if self._stage is None:
            return None
        try:
            return self._stage.read_status()
        except Exception:
            return None


class _CoordinatorQueue:
    def __init__(self):
        import queue
        self._q = queue.Queue()

    def put(self, item):
        self._q.put(item)

    def get(self, timeout=None):
        import queue
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None


# server.py 传入实例；测试可注入
def _build_default():
    from simlibs_ui import experiment_stage, experiment_spectrometer, experiment_energymeter, experiment_watch
    return ExperimentCoordinator(
        stage_manager=experiment_stage.STAGE_MANAGER,
        spectrometer_manager=experiment_spectrometer.SPECTROMETER_MANAGER,
        energymeter_manager=experiment_energymeter.ENERGYMETER_MANAGER,
        watch_manager=None,
    )


EXPERIMENT_COORDINATOR = _build_default()
