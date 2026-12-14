"""One-click joint acquisition coordinator.

Energy meter defers display (silent monitoring) until the first spectrum frame
arrives; the frame then releases the gate and starts the stage script.
State machine: idle -> waiting_spectrum -> running -> completed/stopped/error.

Contract notes. Manual stop() atomically stops all three devices and never
auto-homes the stage. A soft-limit interrupt, a spectrometer error, or a manual
stop while waiting for the first frame never auto-homes the stage. When the
requested total spectrum frame count is reached the one-click collection ends
automatically. The spectrometer stops, the energy meter pauses while keeping
its pulse history and statistics, the stage program terminates, and dual-axis
homing runs.
"""
from __future__ import annotations

from contextlib import nullcontext

import threading
import time

COORDINATOR_CLOSE_SENTINEL = object()


class CoordinatorError(RuntimeError):
    """One-click collection business error."""


class ExperimentCoordinator:
    AUTO_HOME_DELAY_S = 3.0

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
        self._mono_start = None
        self._blue_switched = False
        self._stage_start_x = None
        self._stage_start_y = None
        self._auto_home_cancel = None
        self._epoch = 0
        self._start_lock = threading.Lock()
        self._owned_spec_run_id = None
        self._requested_spec_frames = 0
        self._spec_stopped_for_frames = False
        self._spec_stop_unsafe = False
        self._energy_prepared = False
        self._energy_params = {}
        self._base_spec = 0
        self._base_watch = 0
        self._base_energy = 0
        self._last_stage_x = None
        self._last_stage_y = None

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

    def start(self, stage_script, spec_params=None, energy_params=None,
              use_energymeter=True, use_spectrometer=True):
        with self._lock:
            self._cancel_auto_home()
        if not self._start_lock.acquire(blocking=False):
            raise CoordinatorError('上一次一键采集尚未结束，请稍后重试')
        try:
            return self._start_impl(stage_script, spec_params, energy_params,
                                     use_energymeter, use_spectrometer)
        finally:
            self._start_lock.release()

    def _start_impl(self, stage_script, spec_params=None, energy_params=None,
              use_energymeter=True, use_spectrometer=True):
        if isinstance(stage_script, str):
            raw_lines = [ln for ln in stage_script.split(chr(10)) if ln.strip()]
        elif isinstance(stage_script, (list, tuple)):
            raw_lines = [str(ln).strip() for ln in stage_script if str(ln).strip()]
        else:
            raise CoordinatorError('位移脚本必须是字符串或行列表')
        if not raw_lines:
            raise CoordinatorError('位移脚本不能为空')
        stage_lines = [ln.strip() for ln in raw_lines]
        with self._lock:
            if self._active:
                raise CoordinatorError('一键联合采集正在运行，请先停止')
            if self._stage is None:
                raise CoordinatorError('位移平台管理器未初始化')
            try:
                self._stage._validate_script_within_limits(stage_lines)
            except Exception as exc:
                raise CoordinatorError('位移脚本软限位预检未通过：%s' % exc) from exc
            if not use_spectrometer or self._spec is None:
                raise CoordinatorError('一键联合采集需要光谱仪等待首帧触发')
            base_spec = 0
            base_watch = 0
            base_energy = 0
            try:
                if self._spec_advertises_run_id():
                    base_spec = 0
                else:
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
            self._phase = 'idle'
            self._active = True
            self._message = '正在准备一键联合采集…'
            self._started_at = time.time()
            self._stage_started_at = None
            self._ended_at = None
            self._spec_frames_delta = 0
            self._energy_shots_delta = 0
            self._owned_spec_run_id = None
            self._requested_spec_frames = 0
            self._spec_stopped_for_frames = False
            self._spec_stop_unsafe = False
            self._use_energy = bool(use_energymeter)
            self._use_spec = bool(use_spectrometer)
            self._trigger_source = None
            self._last_error = None
            self._stage_lines = list(stage_lines)
            self._blue_switched = False
            self._stage_start_x = None
            self._stage_start_y = None
            self._energy_prepared = False
            self._energy_params = dict(energy_params or {})
            self._epoch += 1
            my_epoch = self._epoch
            self._base_spec = base_spec
            self._base_watch = base_watch
            self._base_energy = base_energy
            self._last_stage_x = None
            self._last_stage_y = None

        if use_energymeter and self._energy is not None:
            try:
                if hasattr(self._energy, 'start_deferred'):
                    self._energy.start_deferred(**self._energy_params, clear_history=True)
                    self._energy_prepared = True
                elif hasattr(self._energy, 'start'):
                    if hasattr(self._energy, 'pause'):
                        try:
                            self._energy.pause()
                        except Exception:
                            pass
                    if hasattr(self._energy, 'clear'):
                        try:
                            self._energy.clear()
                        except Exception:
                            pass
                    self._energy.start(**self._energy_params)
                    self._energy_prepared = False
            except Exception as exc:
                self._fail(exc, 'energy meter prep failed')
                raise CoordinatorError('能量计预备失败：%s' % exc) from exc
        self._base_energy = 0  # 能量计历史已清零，增量从 0 起算

        if self._stop_event.is_set():
            self._safe_stop_energy()
            self._broadcast()
            return self.status()

        started = None
        try:
            spec_kwargs = dict(spec_params or {})
            spec_kwargs['mode'] = 'libs'
            spec_kwargs['trigger_mode'] = 'hardware'
            started = self._spec.start_measure(**spec_kwargs)
        except Exception as exc:
            self._safe_stop_energy()
            self._fail(exc, 'spectrometer start failed')
            raise CoordinatorError('光谱仪启动失败：%s' % exc) from exc

        self._owned_spec_run_id = None
        self._spec_stop_unsafe = False
        token = started.get('run_id') if isinstance(started, dict) else None
        if token:
            self._owned_spec_run_id = token
        elif self._spec_advertises_run_id():
            self._spec_stop_unsafe = True
        try:
            src = started if isinstance(started, dict) else self._spec.status()
            self._requested_spec_frames = int(src.get('frame_count', 0) or 0)
        except Exception:
            self._requested_spec_frames = 0

        if self._stop_event.is_set():
            self._stop_spec_if_owned()
            self._safe_stop_energy()
            self._broadcast()
            return self.status()

        waiter = getattr(self._spec, 'wait_armed', None)
        if waiter is not None:
            try:
                armed = waiter(timeout=5.0)
            except Exception:
                armed = False
            if self._stop_event.is_set():
                self._stop_spec_if_owned()
                self._safe_stop_energy()
                self._broadcast()
                return self.status()
            if not armed:
                self._stop_spec_if_owned()
                self._safe_stop_energy()
                with self._lock:
                    self._phase = 'error'
                    self._active = False
                    self._ended_at = time.time()
                    self._last_error = '光谱仪武装超时（start_scan 5 秒内未返回）'
                    self._message = self._last_error
                self._broadcast()
                return self.status()

        with self._lock:
            if my_epoch != self._epoch or self._stop_event.is_set():
                self._stop_spec_if_owned()
                self._safe_stop_energy()
                self._broadcast()
                return self.status()
            self._phase = 'waiting_spectrum'
            self._active = True
            self._trigger_source = 'spectrometer'
            if self._use_energy:
                self._message = '光谱仪已切换为 LIBS 模式，能量计静默待命，等待首帧光谱触发同步显示与位移…'
            else:
                self._message = '光谱仪已切换为 LIBS 模式，等待首帧光谱触发位移平台…'
            self._mono_start = time.monotonic()
            self._broadcast()
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def _cancel_auto_home(self):
        if self._auto_home_cancel is not None:
            self._auto_home_cancel.set()
            self._auto_home_cancel = None

    def stop(self, auto_home=False):
        with self._lock:
            if not auto_home:
                self._cancel_auto_home()
            if not self._active and self._phase in ('idle', 'completed', 'stopped', 'error'):
                self._broadcast()
                return self.status()
            self._stop_event.set()
            if self._stage is not None:
                try:
                    with getattr(self._stage, 'operation_lock', nullcontext()):
                        self._stage.stop()
                except Exception:
                    pass
            self._safe_stop_energy()
            self._stop_spec_if_owned()
            self._release_energy_phase()
            self._phase = 'stopped'
            self._active = False
            self._ended_at = time.time()
            self._message = '已停止一键联合采集'
            self._broadcast()
            return self.status()

    def shutdown(self):
        self.stop(auto_home=False)
        with self._lock:
            self._cancel_auto_home()
            for q in list(self._subscribers):
                try:
                    q.put(COORDINATOR_CLOSE_SENTINEL)
                except Exception:
                    pass
            self._subscribers.clear()

    def _release_energy_phase(self):
        if self._use_energy and self._energy is not None:
            try:
                self._energy.set_collection_phase(None)
            except Exception:
                pass
            try:
                self._energy.set_shot_meta_provider(None)
            except Exception:
                pass

    def _safe_stop_energy(self):
        if self._use_energy and self._energy is not None:
            try:
                self._energy.pause()
            except Exception:
                pass
            if hasattr(self._energy, 'cancel_deferred_gate'):
                try:
                    self._energy.cancel_deferred_gate()
                except Exception:
                    pass
            self._release_energy_phase()

    def _fail(self, exc, prefix):
        self._release_energy_phase()
        with self._lock:
            if self._active:
                self._active = False
                self._phase = 'error'
                self._ended_at = time.time()
                self._last_error = '%s: %s' % (prefix, exc)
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

    def _spec_advertises_run_id(self):
        if self._spec is None:
            return False
        if hasattr(self._spec, 'run_id'):
            return True
        try:
            return 'run_id' in self._spec.status()
        except Exception:
            return False

    def _spec_run_id(self):
        if self._spec is None:
            return None
        try:
            return self._spec.status().get('run_id')
        except Exception:
            return None

    def _owned_spec_error(self):
        if self._spec is None or not self._use_spec:
            return None
        if self._spec_stop_unsafe:
            return None
        if self._owned_spec_run_id is None:
            if self._spec_advertises_run_id():
                return None
        current = self._spec_run_id()
        if self._owned_spec_run_id is not None and current != self._owned_spec_run_id:
            return None
        try:
            return self._spec.status().get('last_error')
        except Exception:
            return None

    def _stop_spec_if_owned(self):
        if self._spec is None:
            return
        if self._spec_stop_unsafe:
            return
        if self._owned_spec_run_id is None:
            if self._spec_advertises_run_id():
                return
            try:
                self._spec.stop()
            except Exception:
                pass
            return
        try:
            import inspect
            sig = inspect.signature(self._spec.stop)
            if 'run_id' in sig.parameters:
                self._spec.stop(run_id=self._owned_spec_run_id)
            else:
                self._spec.stop()
        except Exception:
            try:
                self._spec.stop()
            except Exception:
                pass

    def _shot_meta(self):
        spec_run_id = self._owned_spec_run_id
        spec_frame_index = 0
        if self._use_spec and self._spec is not None:
            spec_st = None
            try:
                spec_st = self._spec.status()
            except Exception:
                spec_st = None
            if spec_st is not None:
                try:
                    frames = max(0, int(spec_st.get('frames_acquired') or 0) - self._base_spec)
                except Exception:
                    frames = 0
                try:
                    avg_target = int(spec_st.get('averages_target')
                                     or spec_st.get('averages') or 1)
                except Exception:
                    avg_target = 1
                try:
                    avg_progress = int(spec_st.get('averages_progress') or 0)
                except Exception:
                    avg_progress = 0
                acquiring = bool(spec_st.get('acquiring')
                                 if 'acquiring' in spec_st else spec_st.get('measuring', False))
                last_at = spec_st.get('last_acquired_at')

                if avg_target <= 1:
                    spec_frame_index = max(1, frames)
                else:
                    if frames <= 0:
                        spec_frame_index = 1
                    elif avg_progress > 0:
                        spec_frame_index = frames + 1
                    else:
                        just_completed = False
                        if last_at is not None:
                            try:
                                just_completed = (time.time() - float(last_at)) <= 0.045
                            except Exception:
                                just_completed = False
                        if just_completed:
                            spec_frame_index = frames
                        elif acquiring:
                            spec_frame_index = frames + 1
                        else:
                            spec_frame_index = frames

                if self._requested_spec_frames > 0:
                    spec_frame_index = min(spec_frame_index, self._requested_spec_frames)
        return {'one_click': True, 'spec_run_id': spec_run_id,
                'spec_frame_index': spec_frame_index,
                'stage_x': self._last_stage_x, 'stage_y': self._last_stage_y}

    def _update_stage_cache(self, st):
        if not isinstance(st, dict):
            return
        x = st.get('x_pos')
        y = st.get('y_pos')
        if isinstance(x, (int, float)) and not isinstance(x, bool):
            self._last_stage_x = float(x)
        if isinstance(y, (int, float)) and not isinstance(y, bool):
            self._last_stage_y = float(y)

    def _loop(self):
        my_epoch = self._epoch
        stage_started = False
        grace_deadline = None
        last_delta_broadcast = 0.0
        last_sent_deltas = (0, 0)
        try:
            while not self._stop_event.is_set():
                with self._lock:
                    phase = self._phase
                if phase == 'waiting_spectrum':
                    if self._use_spec:
                        last_err = self._owned_spec_error()
                        if last_err:
                            self._stop_spec_if_owned()
                            self._safe_stop_energy()
                            with self._lock:
                                if my_epoch == self._epoch and self._active:
                                    self._phase = 'error'
                                    self._active = False
                                    self._ended_at = time.time()
                                    self._last_error = '光谱仪异常停止：%s' % last_err
                                    self._message = self._last_error
                            self._broadcast()
                            return
                    spec_delta = self._spec_frame_count() - self._base_spec
                    if self._owned_spec_run_id is not None:
                        if self._spec_run_id() != self._owned_spec_run_id:
                            spec_delta = 0
                    if spec_delta >= 1:
                        try:
                            st0 = self._stage.read_status()
                            self._stage_start_x = st0.get('x_pos', 0.0)
                            self._stage_start_y = st0.get('y_pos', 0.0)
                            self._update_stage_cache(st0)
                        except Exception:
                            self._stage_start_x = None
                            self._stage_start_y = None
                        trigger_mono = time.monotonic()
                        with self._lock:
                            if (my_epoch != self._epoch or not self._active
                                    or self._stop_event.is_set()):
                                return
                            if self._use_energy and self._energy is not None:
                                try:
                                    self._energy.set_collection_phase('stage_moving')
                                except Exception:
                                    pass
                                try:
                                    self._energy.set_shot_meta_provider(self._shot_meta)
                                except Exception:
                                    pass
                                connected = False
                                if hasattr(self._energy, 'is_connected'):
                                    try:
                                        value = self._energy.is_connected
                                        if callable(value):
                                            value = value()
                                        connected = bool(value)
                                    except Exception:
                                        connected = False
                                try:
                                    if (self._energy_prepared and connected
                                            and hasattr(self._energy, 'release_deferred_gate')):
                                        self._energy.release_deferred_gate(
                                            trigger_mono=trigger_mono,
                                            shot_meta=self._shot_meta(),
                                            sync_window_s=0.5,
                                            duration_s=self._energy_params.get('duration_s'),
                                            phase='stage_moving',
                                            shot_meta_provider=self._shot_meta)
                                    else:
                                        self._energy.start(**self._energy_params)
                                except Exception as energy_exc:
                                    self._safe_stop_energy()
                                    self._stop_spec_if_owned()
                                    with self._lock:
                                        if my_epoch == self._epoch and self._active:
                                            self._phase = 'error'
                                            self._active = False
                                            self._ended_at = time.time()
                                            self._last_error = '能量计启动失败：%s' % energy_exc
                                            self._message = self._last_error
                                    self._broadcast()
                                    return
                            try:
                                self._stage.exec(list(self._stage_lines))
                            except Exception as exc:
                                self._safe_stop_energy()
                                self._stop_spec_if_owned()
                                self._phase = 'error'
                                self._active = False
                                self._ended_at = time.time()
                                self._last_error = '位移平台启动失败：%s' % exc
                                self._message = self._last_error
                                self._broadcast()
                                return
                            if self._stop_event.is_set():
                                self._safe_stop_energy()
                                self._stop_spec_if_owned()
                                self._phase = 'stopped'
                                self._active = False
                                self._ended_at = time.time()
                                self._message = '已停止一键联合采集'
                                self._broadcast()
                                return
                            self._phase = 'running'
                            self._stage_started_at = time.time()
                            self._spec_frames_delta = spec_delta
                            self._blue_switched = True
                            if self._use_energy:
                                self._message = '已捕获首帧光谱，能量计与位移平台同步运行中'
                            else:
                                self._message = '已捕获首帧光谱，位移平台运行中'
                            grace_deadline = time.monotonic() + 1.0
                            stage_started = False
                        self._broadcast()
                        continue
                    try:
                        spec_st = self._spec.status()
                        acquiring = spec_st.get('acquiring') if 'acquiring' in spec_st else spec_st.get('measuring')
                    except Exception:
                        acquiring = None
                    if acquiring is False and (self._owned_spec_run_id is not None
                                             or self._spec_advertises_run_id()):
                        current = self._spec_run_id()
                        if ((self._owned_spec_run_id is not None and current == self._owned_spec_run_id)
                                or (self._owned_spec_run_id is None and current is not None)):
                            self._safe_stop_energy()
                            self._stop_spec_if_owned()
                            with self._lock:
                                self._phase = 'stopped'
                                self._active = False
                                self._ended_at = time.time()
                                self._message = '光谱仪已停止，未收到首帧光谱'
                            self._broadcast()
                            return
                    time.sleep(0.005)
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
                    if self._use_spec:
                        err = self._owned_spec_error()
                        if err:
                            self._stop_spec_if_owned()
                            self._safe_stop_energy()
                            try:
                                self._stage.stop()
                            except Exception:
                                pass
                            with self._lock:
                                if my_epoch == self._epoch and self._active:
                                    self._phase = 'error'
                                    self._active = False
                                    self._ended_at = time.time()
                                    self._last_error = '光谱仪异常停止：%s' % err
                                    self._message = self._last_error
                            self._broadcast()
                            return
                    spec_delta = self._spec_frame_count() - self._base_spec
                    if (self._use_spec and self._requested_spec_frames
                            and not self._spec_stopped_for_frames
                            and spec_delta >= self._requested_spec_frames
                            and not (self._owned_spec_run_id is not None
                                     and self._spec_run_id() != self._owned_spec_run_id)):
                        # 采满目标光谱总帧数：自动结束一键采集、停能量计、
                        # 终止位移程序并双轴归零
                        self._stop_spec_if_owned()
                        self._spec_stopped_for_frames = True
                        self._safe_stop_energy()
                        home_err = None
                        try:
                            with getattr(self._stage, 'operation_lock', nullcontext()):
                                self._stage.stop()
                                if (not self._stop_event.is_set()
                                        and my_epoch == self._epoch):
                                    self._stage.home('both')
                        except Exception as exc:
                            home_err = exc
                        with self._lock:
                            if my_epoch == self._epoch and self._active:
                                # 收尾前写回最新帧数/发数，避免 running 顶部快照与
                                # spec_delta 判断之间新进一帧导致提示文案差 1
                                if self._use_spec:
                                    self._spec_frames_delta = max(
                                        self._spec_frames_delta, spec_delta)
                                if self._use_energy:
                                    self._energy_shots_delta = (
                                        self._energy_shots() - self._base_energy)
                                self._phase = 'completed'
                                self._active = False
                                self._ended_at = time.time()
                                if home_err is None:
                                    self._message = '已采满目标光谱帧数（光谱 +%d 帧 · 能量计 +%d 发），已停止能量计并启动位移平台双轴归零' % (
                                        self._spec_frames_delta, self._energy_shots_delta)
                                else:
                                    self._message = '已采满目标光谱帧数（光谱 +%d 帧 · 能量计 +%d 发），已停止能量计与位移程序，但双轴归零失败：%s' % (
                                        self._spec_frames_delta, self._energy_shots_delta, home_err)
                        self._broadcast()
                        return
                    if not stage_started:
                        if self._stage_running() or (grace_deadline is not None
                                                     and time.monotonic() >= grace_deadline):
                            stage_started = True
                        else:
                            time.sleep(0.02)
                            continue
                    st = self._stage_read_status_safe()
                    if st is not None:
                        self._update_stage_cache(st)
                        if not st.get('script_running'):
                            if st.get('homing'):
                                # 平台进入回零：停止光谱仪与能量计并退出，绝不 stage.stop()
                                # （避免把刚触发的双轴回零直接急停）
                                self._stop_spec_if_owned()
                                self._safe_stop_energy()
                                with self._lock:
                                    if my_epoch == self._epoch and self._active:
                                        self._phase = 'stopped'
                                        self._active = False
                                        self._ended_at = time.time()
                                self._message = '位移平台正在回零，已停止联合采集'
                                self._broadcast()
                                return
                            if st.get('script_paused'):
                                self._stop_spec_if_owned()
                                self._safe_stop_energy()
                                try:
                                    self._stage.stop()
                                except Exception:
                                    pass
                                with self._lock:
                                    if my_epoch == self._epoch and self._active:
                                        self._phase = 'stopped'
                                        self._active = False
                                        self._ended_at = time.time()
                                self._message = '位移平台被软限位/急停打断，已停止联合采集'
                                self._broadcast()
                                return
                            self._stop_spec_if_owned()
                            self._safe_stop_energy()
                            with self._lock:
                                if my_epoch == self._epoch and self._active:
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
            self._fail(exc, 'coordinator thread error')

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
    from simlibs_ui import experiment_stage, experiment_spectrometer, experiment_energymeter
    return ExperimentCoordinator(
        stage_manager=experiment_stage.STAGE_MANAGER,
        spectrometer_manager=experiment_spectrometer.SPECTROMETER_MANAGER,
        energymeter_manager=experiment_energymeter.ENERGYMETER_MANAGER,
        watch_manager=None,
    )


EXPERIMENT_COORDINATOR = _build_default()
