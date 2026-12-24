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

import math
import threading
import time

COORDINATOR_CLOSE_SENTINEL = object()


class CoordinatorError(RuntimeError):
    """One-click collection business error."""


class ExperimentCoordinator:
    AUTO_HOME_DELAY_S = 5.0

    def __init__(self, stage_manager=None, spectrometer_manager=None,
                 energymeter_manager=None, watch_manager=None,
                 displacement_manager=None):
        self._stage = stage_manager
        self._spec = spectrometer_manager
        self._energy = energymeter_manager
        self._watch = watch_manager
        self._displacement = displacement_manager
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
        self._auto_home_delay_s = self.AUTO_HOME_DELAY_S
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
        self._sub_shot_offset = 0
        self._last_stage_x = None
        self._last_stage_y = None
        # 一键采集位移传感器标准差：运动时间线 + 轮询回退样本 + 最终统计。
        self._displacement_motion_timeline = []
        self._displacement_polled_samples = []
        self._last_displacement_stats = None
        self._owned_displacement_run_id = None
        self._motion_prev_x = None
        self._motion_prev_y = None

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
                'displacement_stats': self._last_displacement_stats,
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
            if self._active and self._phase != 'waiting_home':
                raise CoordinatorError('一键联合采集正在运行，请先停止')
            if self._active and self._phase == 'waiting_home':
                # new round start: cancel pending home, begin a fresh round (no stop)
                cancel = self._auto_home_cancel
                if cancel is not None:
                    try:
                        cancel.set()
                    except Exception:
                        pass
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
            self._sub_shot_offset = 0
            self._last_stage_x = None
            self._last_stage_y = None
            self._displacement_motion_timeline = []
            self._displacement_polled_samples = []
            self._last_displacement_stats = None
            self._owned_displacement_run_id = None
            self._motion_prev_x = None
            self._motion_prev_y = None

        if (use_energymeter and self._energy is not None
                and hasattr(self._energy, 'set_sub_shot_provider')):
            try:
                n_avg = int((spec_params or {}).get('averages')
                            or (spec_params or {}).get('averages_target') or 1)
                self._energy.set_sub_shot_provider(None, averages_target=max(1, n_avg))
            except Exception:
                pass

        if use_energymeter and self._energy is not None:
            try:
                try:
                    n_avg = int((spec_params or {}).get('averages')
                                or (spec_params or {}).get('averages_target') or 1)
                except Exception:
                    n_avg = 1
                if hasattr(self._energy, 'set_collection_phase'):
                    try:
                        self._energy.set_collection_phase('pre_roll')
                    except Exception:
                        pass
                if hasattr(self._energy, 'set_shot_meta_provider'):
                    try:
                        self._energy.set_shot_meta_provider(self._shot_meta)
                    except Exception:
                        pass
                live_params = dict(self._energy_params)
                live_params.pop('duration_s', None)
                if n_avg > 1 and hasattr(self._energy, 'start_deferred'):
                    # 多次平均模式：光谱帧结构（每帧 N 个子发）尚未建立前继续静默门控，
                    # 保证 9+1 逐发配对语义（该模式下 pre_roll 脉冲无法按帧归属）。
                    self._energy.start_deferred(**live_params, clear_history=True)
                else:
                    started_live = False
                    try:
                        self._energy.start(**live_params, defer_display=False, clear_history=True)
                        started_live = True
                    except TypeError:
                        # 测试桩等旧签名不接受 defer_display/clear_history：回退到 pause+clear+start
                        started_live = False
                    if not started_live:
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
                        self._energy.start(**live_params)
                self._energy_prepared = True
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
                self._message = '光谱仪已就绪，能量计实时监控中，等待激光触发首帧光谱…'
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
            if self._phase == 'waiting_home':
                # 直接取消等待并退出，不再调用任何设备
                # （避免二次暂停用户独立监控）
                self._phase = 'stopped'
                self._active = False
                self._ended_at = time.time()
                self._auto_home_cancel = None
                self._message = '已取消自动双轴回零'
                self._broadcast()
                return self.status()
            if self._stage is not None:
                try:
                    with getattr(self._stage, 'operation_lock', nullcontext()):
                        self._stage.stop()
                except Exception:
                    pass
            self._safe_stop_energy(drain=False)
            self._stop_spec_if_owned()
            self._release_energy_phase()
            self._finalize_displacement_stats()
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

    def _safe_stop_energy(self, drain=True):
        if self._use_energy and self._energy is not None:
            if drain:
                # 停能量计前短暂排空：等待最后一条真实脉冲被顺序记录（可取消，最多约 0.3s）
                expected = self._energy_expected_shots()
                if expected > 0:
                    self._drain_energy_before_stop(expected)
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

    def _energy_expected_shots(self):
        """本轮期望能量脉冲数：光谱帧增量 × 每帧平均子发数（仅光谱参与时）。"""
        if not (self._use_spec and self._spec is not None):
            return 0
        try:
            n_avg = int(self._spec.status().get('averages_target')
                        or self._spec.status().get('averages') or 1)
        except Exception:
            n_avg = 1
        n_avg = max(1, n_avg)
        try:
            frames = max(0, self._spec_frame_count() - self._base_spec)
        except Exception:
            frames = 0
        return max(1, frames * n_avg)

    def _drain_energy_before_stop(self, expected_shots, my_epoch=None):
        """停能量计前短暂排空：等待最后一条真实脉冲被顺序记录。
        仅在能量计仍需补发、且本轮 epoch 未变、未手动停止时等待，最多约 0.3s；
        能量计已停或非本轮时立即返回（快速/mock 运行额外开销约 0ms）。"""
        if not (self._use_energy and self._energy is not None):
            return
        if my_epoch is None:
            my_epoch = self._epoch
        deadline = time.monotonic() + 0.3
        while True:
            try:
                shots_delta = int((self._energy.status().get('shot_count', 0) or 0)
                                  - self._base_energy)
            except Exception:
                shots_delta = 0
            if shots_delta >= expected_shots:
                return
            if (self._stop_event.is_set() or my_epoch != self._epoch
                    or time.monotonic() >= deadline):
                return
            try:
                monitoring = bool(self._energy.status().get('monitoring'))
            except Exception:
                monitoring = True
            if not monitoring:
                return
            time.sleep(0.01)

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

        displacement_mm = None
        displacement_ch2_mm = None
        if self._displacement is not None:
            try:
                dst = self._displacement.status()
                running_or_connected = bool(dst.get('running')) or bool(dst.get('connected'))
                ch1 = dst.get('ch1') or {}
                d1 = ch1.get('distance_mm')
                if (running_or_connected and isinstance(d1, (int, float))
                        and not isinstance(d1, bool) and math.isfinite(d1)):
                    displacement_mm = round(float(d1), 4)
                    if dst.get('mode') == 'dual_cont':
                        ch2 = dst.get('ch2') or {}
                        d2 = ch2.get('distance_mm')
                        if (isinstance(d2, (int, float))
                                and not isinstance(d2, bool) and math.isfinite(d2)):
                            displacement_ch2_mm = round(float(d2), 4)
            except Exception:
                pass
        return {'one_click': True, 'spec_run_id': spec_run_id,
                'spec_frame_index': spec_frame_index,
                'stage_x': self._last_stage_x, 'stage_y': self._last_stage_y,
                'displacement_mm': displacement_mm,
                'displacement_ch2_mm': displacement_ch2_mm}

    def _stage_op_seq(self):
        if self._stage is None:
            return None
        try:
            return self._stage.op_seq
        except Exception:
            return None

    def _make_sub_shot_provider(self, my_epoch, owned_run_id):
        """构造绑定本轮 epoch 与 run_id 的子发提供者。

        只返回本轮新完成的整帧已接受的有效子发，每项
        (mono_ts, label, frame_idx, sub_idx)；帧号/子发号按总偏移从 1 起，
        未满一帧的子发不外发，也不读取下轮数据。
        """
        state = {'offset': 0, 'averages_target': 1, 'lock': threading.Lock()}

        def provider():
            if my_epoch != self._epoch:
                return []
            if self._spec is None:
                return []
            try:
                shots = self._spec.get_sub_shots(run_id=owned_run_id)
            except Exception:
                return []
            if not isinstance(shots, list):
                return []
            n = state['averages_target']
            frames_acquired = None
            try:
                st = self._spec.status()
                if (owned_run_id is not None
                        and st.get('run_id') is not None
                        and st.get('run_id') != owned_run_id):
                    return []
                n = int(st.get('averages_target') or st.get('averages') or 1)
                frames_acquired = int(st.get('frames_acquired') or 0)
            except Exception:
                # status 查询失败：不得用默认 N=1 误发，返回空
                return []
            n = max(1, n)
            state['averages_target'] = n
            with state['lock']:
                all_count = len(shots)
                if frames_acquired is not None:
                    committed = min(all_count, max(0, frames_acquired * n))
                else:
                    committed = all_count
                completed_count = (committed // n) * n
                new_shots = shots[state['offset']:completed_count]
                state['offset'] = completed_count
                base = state['offset'] - len(new_shots)
                result = []
                for j, (ts, label) in enumerate(new_shots):
                    g = base + j
                    result.append((float(ts), label, g // n + 1, g % n + 1))
                return result
        return provider

    def _update_stage_cache(self, st):
        if not isinstance(st, dict):
            return
        x = st.get('x_pos')
        y = st.get('y_pos')
        if isinstance(x, (int, float)) and not isinstance(x, bool):
            self._last_stage_x = float(x)
        if isinstance(y, (int, float)) and not isinstance(y, bool):
            self._last_stage_y = float(y)

    # -- 一键采集位移传感器标准差 -------------------------------------------------

    def _stage_axis_moving(self, st):
        """返回 (x_moving, y_moving) 布尔：有 x_state/y_state 用状态位，
        缺失时用相邻两次位置差 abs(dx)/abs(dy) > 1e-4 判定。"""
        x_state = st.get('x_state')
        y_state = st.get('y_state')
        x_pos = st.get('x_pos')
        y_pos = st.get('y_pos')
        x_moving = None
        y_moving = None
        if isinstance(x_state, (int, float)) and not isinstance(x_state, bool):
            x_moving = bool(int(x_state) == 1)
        else:
            prev = self._motion_prev_x
            if (isinstance(x_pos, (int, float)) and not isinstance(x_pos, bool)
                    and isinstance(prev, (int, float)) and not isinstance(prev, bool)):
                x_moving = abs(float(x_pos) - float(prev)) > 1e-4
            else:
                x_moving = False
        if isinstance(y_state, (int, float)) and not isinstance(y_state, bool):
            y_moving = bool(int(y_state) == 1)
        else:
            prev = self._motion_prev_y
            if (isinstance(y_pos, (int, float)) and not isinstance(y_pos, bool)
                    and isinstance(prev, (int, float)) and not isinstance(prev, bool)):
                y_moving = abs(float(y_pos) - float(prev)) > 1e-4
            else:
                y_moving = False
        return x_moving, y_moving

    def _record_displacement_motion(self, now, st=None):
        """running 阶段每次轮询记录一次运动时间线 (t_abs, x_moving, y_moving)，
        并记录位移传感器当前读数作为回退样本（供无 get_history_range 的桩/测试使用）。"""
        if self._stage is None:
            return
        if st is None:
            st = self._stage_read_status_safe()
        if not isinstance(st, dict):
            return
        x_moving, y_moving = self._stage_axis_moving(st)
        x_pos = st.get('x_pos')
        y_pos = st.get('y_pos')
        if isinstance(x_pos, (int, float)) and not isinstance(x_pos, bool):
            self._motion_prev_x = float(x_pos)
        if isinstance(y_pos, (int, float)) and not isinstance(y_pos, bool):
            self._motion_prev_y = float(y_pos)
        x_pos_val = float(x_pos) if isinstance(x_pos, (int, float)) and not isinstance(x_pos, bool) else None
        y_pos_val = float(y_pos) if isinstance(y_pos, (int, float)) and not isinstance(y_pos, bool) else None
        with self._lock:
            self._displacement_motion_timeline.append(
                (float(now), x_pos_val, y_pos_val, bool(x_moving), bool(y_moving)))
        if self._displacement is not None:
            try:
                dst = self._displacement.status()
                ch1 = dst.get('ch1') or {}
                d1 = ch1.get('distance_mm')
                if (isinstance(d1, (int, float)) and not isinstance(d1, bool)
                        and math.isfinite(d1)):
                    with self._lock:
                        self._displacement_polled_samples.append(
                            (float(now), round(float(d1), 6)))
            except Exception:
                pass

    @staticmethod
    def _axis_state_at(t, timeline):
        """timeline 已按 t 升序；用 bisect_right 取该时刻之前最近一次运动状态。
        时间线条目为 (t_abs, x_pos, y_pos, x_moving, y_moving)；兼容旧的 3 元组。"""
        import bisect
        if not timeline:
            return False, False
        idx = bisect.bisect_right([item[0] for item in timeline], t)
        if idx == 0:
            return False, False
        item = timeline[idx - 1]
        if len(item) >= 5:
            return bool(item[3]), bool(item[4])
        return bool(item[1]), bool(item[2])

    @staticmethod
    def _stats_from_values(vals):
        vals = [float(v) for v in vals
                if isinstance(v, (int, float)) and not isinstance(v, bool)
                and math.isfinite(v)]
        n = len(vals)
        if n == 0:
            return {'count': 0, 'std_mm': None, 'mean_mm': None,
                    'min_mm': None, 'max_mm': None}
        mean = sum(vals) / n
        if n >= 2:
            var = sum((v - mean) ** 2 for v in vals) / (n - 1)
            std = math.sqrt(var)
        else:
            std = None
        return {'count': n, 'std_mm': std, 'mean_mm': mean,
                'min_mm': min(vals), 'max_mm': max(vals)}

    def _compute_displacement_stats(self, samples, timeline):
        """samples: [(t_abs, distance_mm), ...]; timeline: [(t_abs, x_moving, y_moving), ...]。
        总体=全部样本；X 轴=x_moving 且非 y_moving；Y 轴=y_moving 且非 x_moving。"""
        tl = sorted(timeline, key=lambda item: item[0])
        overall_vals = [d for (_t, d) in samples]
        x_vals = []
        y_vals = []
        for (t, d) in samples:
            x_moving, y_moving = self._axis_state_at(t, tl)
            if x_moving and not y_moving:
                x_vals.append(d)
            if y_moving and not x_moving:
                y_vals.append(d)
        return {
            'overall': self._stats_from_values(overall_vals),
            'x': self._stats_from_values(x_vals),
            'y': self._stats_from_values(y_vals),
        }

    def _finalize_displacement_stats(self, end_ts=None):
        """running 阶段结束时调用一次：拉取整段位移历史并计算总体/X/Y 标准差。"""
        if self._displacement is None:
            return
        with self._lock:
            if self._last_displacement_stats is not None:
                return
            start_ts = self._stage_started_at
            if start_ts is None:
                return
            if end_ts is None:
                end_ts = time.time()
            try:
                samples = []
                getter = getattr(self._displacement, 'get_history_range', None)
                if callable(getter):
                    samples = list(getter(start_ts, end_ts))
                if not samples:
                    samples = list(self._displacement_polled_samples)
            except Exception:
                samples = list(self._displacement_polled_samples)
            samples = [(float(t), float(d)) for (t, d) in samples
                       if isinstance(t, (int, float)) and not isinstance(t, bool)
                       and isinstance(d, (int, float)) and not isinstance(d, bool)
                       and math.isfinite(t) and math.isfinite(d)
                       and start_ts - 1e-6 <= float(t) <= float(end_ts) + 1e-6]
            timeline = list(self._displacement_motion_timeline)
            stats = self._compute_displacement_stats(samples, timeline)
            stats['spec_run_id'] = self._owned_spec_run_id
            self._last_displacement_stats = stats
            self._owned_displacement_run_id = self._owned_spec_run_id

    def get_displacement_stats(self, spec_run_id=None):
        with self._lock:
            stats = self._last_displacement_stats
            if stats is None:
                return None
            if spec_run_id is None:
                return stats
            return stats if stats.get('spec_run_id') == spec_run_id else None

    def get_motion_timeline(self):
        """返回一键采集 running 阶段记录的运动时间线副本。

        条目为 (t_abs, x_pos, y_pos, x_moving, y_moving)，供导出时把位移采样
        与位移台位置/运动轴对齐。"""
        with self._lock:
            return list(self._displacement_motion_timeline)

    def _loop(self):
        my_epoch = self._epoch
        stage_started = False
        grace_deadline = None
        last_delta_broadcast = 0.0
        last_sent_deltas = (0, 0)
        last_synced_spec_frames = 0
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
                                try:
                                    n_avg = 1
                                    try:
                                        st = self._spec.status()
                                        n_avg = int(st.get('averages_target')
                                                    or st.get('averages') or 1)
                                    except Exception:
                                        n_avg = 1
                                    provider = self._make_sub_shot_provider(
                                        my_epoch, self._owned_spec_run_id)
                                    self._energy.set_sub_shot_provider(
                                        provider, averages_target=max(1, n_avg))
                                except Exception as exc:
                                    # provider 注册失败：不得静默降级为猜帧，直接报错退出
                                    self._last_error = '子发匹配注册失败：%s' % exc
                                    self._phase = 'error'
                                    self._active = False
                                    self._ended_at = time.time()
                                    self._message = self._last_error
                                    self._broadcast()
                                    return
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
                            self._finalize_displacement_stats()
                            self._broadcast()
                            return
                    spec_delta = self._spec_frame_count() - self._base_spec
                    if (self._use_energy and self._energy is not None
                            and spec_delta > last_synced_spec_frames):
                        last_synced_spec_frames = spec_delta
                        try:
                            self._energy.sync_sub_shots(self._shot_meta())
                        except Exception:
                            pass
                    if (self._use_spec and self._requested_spec_frames
                            and not self._spec_stopped_for_frames
                            and spec_delta >= self._requested_spec_frames
                            and not (self._owned_spec_run_id is not None
                                     and self._spec_run_id() != self._owned_spec_run_id)):
                        # frames target reached: stop this round immediately,
                        # keep results; delay dual-axis home until stage stops.
                        self._stop_spec_if_owned()
                        self._spec_stopped_for_frames = True
                        # final sync before stopping (matches even if no new energy)
                        if self._use_energy and self._energy is not None:
                            try:
                                self._energy.sync_sub_shots(self._shot_meta())
                            except Exception:
                                pass
                        # re-check ownership before device cleanup
                        with self._lock:
                            if (my_epoch != self._epoch or not self._active
                                    or self._stop_event.is_set()
                                    or self._phase != 'running'):
                                return
                        self._safe_stop_energy()
                        stop_seq = None
                        home_err = None
                        # stop + read seq in one critical section
                        # (self._lock -> stage.operation_lock), re-checking ownership
                        with self._lock:
                            if (my_epoch != self._epoch or not self._active
                                    or self._stop_event.is_set()
                                    or self._phase != 'running'):
                                return
                            try:
                                with getattr(self._stage, 'operation_lock', nullcontext()):
                                    self._stage.stop()
                                    stop_seq = self._stage_op_seq()
                            except Exception as exc:
                                home_err = exc
                            if home_err is None:
                                # write back latest stats atomically; old round
                                # must not touch a new round's stats
                                if self._use_spec:
                                    self._spec_frames_delta = max(
                                        self._spec_frames_delta, spec_delta)
                                if self._use_energy:
                                    self._energy_shots_delta = (
                                        self._energy_shots() - self._base_energy)
                        n_avg = 1
                        try:
                            st_avg = self._spec.status()
                            n_avg = int(st_avg.get('averages_target')
                                       or st_avg.get('averages') or 1)
                        except Exception:
                            n_avg = 1
                        n_avg = max(1, n_avg)
                        expected = (self._spec_frames_delta * n_avg
                                 if self._use_spec else 0)
                        match_text = ('；按顺序关联 %d/%d 发'
                               % (self._energy_shots_delta, expected)
                               if (self._use_energy and self._use_spec and expected > 0)
                               else '')
                        if home_err is not None:
                            # stage.stop failed: report error, no countdown/home
                            with self._lock:
                                if my_epoch == self._epoch and self._active:
                                    self._phase = 'error'
                                    self._active = False
                                    self._ended_at = time.time()
                                    self._last_error = ('位移平台停止失败，已取消自动回零：%s' % home_err)
                                    self._message = self._last_error
                                self._auto_home_cancel = None
                                self._broadcast()
                            return
                        # 5s countdown: no lock held, API not blocked, cancellable
                        cancel_event = threading.Event()
                        deadline = time.monotonic() + self._auto_home_delay_s
                        with self._lock:
                            if my_epoch == self._epoch and self._active:
                                self._phase = 'waiting_home'
                                self._active = True
                                # bind cancel_event only for this epoch/round
                                self._auto_home_cancel = cancel_event
                                self._message = ('采集完成，%d 秒后自动双轴回零%s' %
                                                 (int(round(self._auto_home_delay_s)), match_text))
                            self._broadcast()
                        cancelled = False
                        while True:
                            now = time.monotonic()
                            if now >= deadline:
                                break
                            if (self._stop_event.is_set() or my_epoch != self._epoch
                                    or cancel_event.is_set()):
                                cancelled = True
                                break
                            cur_seq = self._stage_op_seq()
                            if (stop_seq is not None and cur_seq is not None
                                    and cur_seq != stop_seq):
                                cancelled = True
                                break
                            sec_left = max(1, int(math.ceil(deadline - now)))
                            with self._lock:
                                if (my_epoch == self._epoch and self._active
                                        and self._phase == 'waiting_home'):
                                    self._message = ('采集完成，%d 秒后自动双轴回零%s' %
                                                     (sec_left, match_text))
                            self._broadcast()
                            time.sleep(min(0.2, max(0.0, deadline - now)))
                        home_started = False
                        home_err = None
                        if (not cancelled and not self._stop_event.is_set()
                                and my_epoch == self._epoch
                                and self._auto_home_cancel is cancel_event
                                and stop_seq is not None
                                and self._stage_op_seq() == stop_seq):
                            try:
                                with self._lock:
                                    with getattr(self._stage, 'operation_lock', nullcontext()):
                                        if (not self._stop_event.is_set()
                                                and my_epoch == self._epoch
                                                and self._active
                                                and self._phase == 'waiting_home'
                                                and self._auto_home_cancel is cancel_event
                                                and not cancel_event.is_set()
                                                and self._stage_op_seq() == stop_seq):
                                            self._stage.home('both')
                                            home_started = True
                            except Exception as exc:
                                home_err = exc
                        with self._lock:
                            if my_epoch != self._epoch:
                                if self._auto_home_cancel is cancel_event:
                                    self._auto_home_cancel = None
                                return
                            if self._stop_event.is_set() and self._phase == 'stopped':
                                if self._auto_home_cancel is cancel_event:
                                    self._auto_home_cancel = None
                                return
                            if self._active:
                                self._phase = 'completed'
                                self._active = False
                                self._ended_at = time.time()
                                if home_err is not None:
                                    self._message = ('已采满目标光谱帧数（光谱 +%d 帧 · 能量计 +%d 发）%s'
                                                     '已停止能量计与位移程序，但双轴归零失败：%s' %
                                                     (self._spec_frames_delta, self._energy_shots_delta,
                                                      match_text, home_err))
                                elif home_started:
                                    self._message = ('已采满目标光谱帧数（光谱 +%d 帧 · 能量计 +%d 发）%s'
                                                     '已停止能量计与位移程序，已启动双轴回零' %
                                                     (self._spec_frames_delta, self._energy_shots_delta, match_text))
                                else:
                                    self._message = ('已采满目标光谱帧数（光谱 +%d 帧 · 能量计 +%d 发）%s'
                                                     '已停止能量计与位移程序，已取消自动双轴回零' %
                                                     (self._spec_frames_delta, self._energy_shots_delta, match_text))
                            if self._auto_home_cancel is cancel_event:
                                self._auto_home_cancel = None
                            self._finalize_displacement_stats()
                            self._broadcast()
                        return
                    if not stage_started:
                        st_pre = self._stage_read_status_safe()
                        self._record_displacement_motion(now, st_pre)
                        if st_pre is not None and (st_pre.get('script_running')
                                or (grace_deadline is not None
                                    and time.monotonic() >= grace_deadline)):
                            stage_started = True
                        else:
                            time.sleep(0.02)
                            continue
                    st = self._stage_read_status_safe()
                    if st is not None:
                        self._update_stage_cache(st)
                        self._record_displacement_motion(now, st)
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
                                self._finalize_displacement_stats()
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
                                self._finalize_displacement_stats()
                                self._broadcast()
                                return
                            self._stop_spec_if_owned()
                            if self._use_energy and self._energy is not None:
                                try:
                                    self._energy.sync_sub_shots(self._shot_meta())
                                except Exception:
                                    pass
                            self._safe_stop_energy()
                            with self._lock:
                                if my_epoch == self._epoch and self._active:
                                    if self._use_spec:
                                        self._spec_frames_delta = max(
                                            self._spec_frames_delta,
                                            self._spec_frame_count() - self._base_spec)
                                    if self._use_energy:
                                        self._energy_shots_delta = self._energy_shots() - self._base_energy
                                    self._phase = 'completed'
                                    self._active = False
                                    self._ended_at = time.time()
                                    self._message = '一键联合采集完成（光谱 +%d 帧 · 能量计 +%d 发）' % (
                                        self._spec_frames_delta, self._energy_shots_delta)
                            self._finalize_displacement_stats()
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
    from simlibs_ui import experiment_stage, experiment_spectrometer, experiment_energymeter, experiment_displacement
    return ExperimentCoordinator(
        stage_manager=experiment_stage.STAGE_MANAGER,
        spectrometer_manager=experiment_spectrometer.SPECTROMETER_MANAGER,
        energymeter_manager=experiment_energymeter.ENERGYMETER_MANAGER,
        watch_manager=None,
        displacement_manager=experiment_displacement.DISPLACEMENT_MANAGER,
    )


EXPERIMENT_COORDINATOR = _build_default()
