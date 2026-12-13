"""一键联合采集协调器：能量计逐脉冲 + 光谱仪等待首帧触发位移平台。

状态机：idle -> waiting_spectrum -> running -> completed/stopped/error。
任意时刻 stop() 原子同时停止三台设备。
"""
from __future__ import annotations

from contextlib import nullcontext

import threading
import time

COORDINATOR_CLOSE_SENTINEL = object()


class CoordinatorError(RuntimeError):
    """一键联合采集业务错误。"""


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
        with self._lock:
            self._cancel_auto_home()
        if not self._start_lock.acquire(blocking=False):
            raise CoordinatorError('上一次启动仍在收尾，请稍后再试')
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
            self._phase = 'pre_roll'
            self._active = True
            self._message = '仪器已启动，1 秒预采集中（能量计 pre_roll，黄色）…'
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
            self._epoch += 1
            my_epoch = self._epoch
            self._base_spec = base_spec
            self._base_watch = base_watch
            self._base_energy = base_energy

        # 先给能量计设 pre_roll（黄色），再启动
        if use_energymeter and self._energy is not None:
            try:
                self._energy.set_collection_phase('pre_roll')
            except Exception:
                pass
        # 启动能量计
        if use_energymeter:
            try:
                self._energy.start(**(energy_params or {}))
            except Exception as exc:
                self._fail(exc, '能量计启动失败')
                raise CoordinatorError('能量计启动失败：%s' % exc) from exc

        # 能量计启动后检查是否已被停止
        if self._stop_event.is_set():
            if self._use_energy and self._energy is not None:
                try:
                    self._energy.pause()
                except Exception:
                    pass
            self._release_energy_phase()
            self._broadcast()
            return self.status()
        # 启动光谱仪（直连时强制 LIBS 模式，保留原触发参数）
        started = None
        if use_spectrometer:
            try:
                spec_kwargs = dict(spec_params or {})
                spec_kwargs['mode'] = 'libs'
                started = self._spec.start_measure(**spec_kwargs)
            except Exception as exc:
                try:
                    if self._use_energy and self._energy is not None:
                        self._energy.pause()
                except Exception:
                    pass
                self._fail(exc, '光谱仪启动失败')
                raise CoordinatorError('光谱仪启动失败：%s' % exc) from exc

        # 登记本 run 所有权：优先采用 start_measure 返回的 run_id（accepted 响应自带），
        # 避免先读 status 与 run 结束+新直连启动之间的竞态采纳外来 run。
        if use_spectrometer and self._spec is not None:
            self._owned_spec_run_id = None
            self._spec_stop_unsafe = False
            token = started.get('run_id') if isinstance(started, dict) else None
            if token:
                self._owned_spec_run_id = token
            elif self._spec_advertises_run_id():
                # 现代管理器声明 run_id 却未返回 token：无法确认所有权，拒绝不安全清理
                self._spec_stop_unsafe = True
            try:
                src = started if isinstance(started, dict) else self._spec.status()
                self._requested_spec_frames = int(src.get('frame_count', 0) or 0)
            except Exception:
                self._requested_spec_frames = 0

        # 光谱仪启动后检查是否已被停止
        if self._stop_event.is_set():
            if self._spec is not None:
                try:
                    self._stop_spec_if_owned()
                except Exception:
                    pass
            if self._use_energy and self._energy is not None:
                try:
                    self._energy.pause()
                except Exception:
                    pass
            self._release_energy_phase()
            self._broadcast()
            return self.status()

        # 等待光谱仪实际武装完成（start_scan 在后台线程返回）
        if use_spectrometer and self._spec is not None:
            waiter = getattr(self._spec, 'wait_armed', None)
            if waiter is not None:
                try:
                    armed = waiter(timeout=5.0)
                except Exception:
                    armed = False
                if self._stop_event.is_set():
                    if self._spec is not None:
                        try:
                            self._stop_spec_if_owned()
                        except Exception:
                            pass
                    if self._use_energy and self._energy is not None:
                        try:
                            self._energy.pause()
                        except Exception:
                            pass
                    self._release_energy_phase()
                    self._broadcast()
                    return self.status()
                if not armed:
                    if self._spec is not None:
                        try:
                            self._stop_spec_if_owned()
                        except Exception:
                            pass
                    if self._use_energy and self._energy is not None:
                        try:
                            self._energy.pause()
                        except Exception:
                            pass
                    self._release_energy_phase()
                    with self._lock:
                        self._phase = 'error'
                        self._active = False
                        self._ended_at = time.time()
                        self._last_error = '光谱仪武装超时（start_scan 未在 5 秒内返回）'
                        self._message = self._last_error
                    self._broadcast()
                    return self.status()

        # 锁定代次后登记单调起点与回放线程
        with self._lock:
            if my_epoch != self._epoch or self._stop_event.is_set():
                if self._spec is not None:
                    try:
                        self._stop_spec_if_owned()
                    except Exception:
                        pass
                if self._use_energy and self._energy is not None:
                    try:
                        self._energy.pause()
                    except Exception:
                        pass
                self._release_energy_phase()
                self._broadcast()
                return self.status()
            self._mono_start = time.monotonic()
            self._broadcast()
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    # ---- 停止 ----

    def _cancel_auto_home(self):
        if self._auto_home_cancel is not None:
            self._auto_home_cancel.set()
            self._auto_home_cancel = None
            self._message = '已取消自动双轴归零'

    def stop(self, auto_home=True):
        with self._lock:
            if not auto_home:
                self._cancel_auto_home()
            if not self._active and self._phase in ('idle', 'completed', 'stopped', 'error'):
                self._broadcast()
                return self.status()
            self._stop_event.set()
            seq = None
            if self._stage is not None:
                try:
                    with getattr(self._stage, 'operation_lock', nullcontext()):
                        self._stage.stop()
                        seq = self._stage.op_seq
                except Exception:
                    pass
            if self._energy is not None:
                try:
                    self._energy.pause()
                except Exception:
                    pass
            self._stop_spec_if_owned()
            self._release_energy_phase()
            self._phase = 'stopped'
            self._active = False
            self._ended_at = time.time()
            self._message = '已停止一键联合采集'
            if auto_home and seq is not None:
                status = self._stage_read_status_safe() or {}
                if status.get('initialized') and not status.get('status_error'):
                    cancel = threading.Event()
                    self._auto_home_cancel = cancel
                    self._message += f'，{self.AUTO_HOME_DELAY_S:g} 秒后位移平台自动双轴归零'
                    threading.Thread(target=self._auto_home, args=(cancel, self._epoch, seq),
                                     daemon=True).start()
            self._broadcast()
            return self.status()

    def _auto_home(self, cancel, epoch, seq):
        if cancel.wait(self.AUTO_HOME_DELAY_S):
            return
        # 状态查询可能阻塞。查询期间仍可立即取消，最后在锁内核对代次和操作序号。
        status = self._stage_read_status_safe() or {}
        with self._lock:
            if cancel.is_set() or self._epoch != epoch or self._auto_home_cancel is not cancel:
                return
            self._auto_home_cancel = None
            try:
                with getattr(self._stage, 'operation_lock', nullcontext()):
                    if self._stage.op_seq != seq:
                        self._message = '检测到新操作，已取消自动双轴归零'
                    elif (not status.get('initialized') or status.get('status_error')
                          or status.get('script_running') or status.get('homing')
                          or status.get('calibrating') or status.get('x_state') == 1
                          or status.get('y_state') == 1):
                        self._message = '平台未就绪，已取消自动双轴归零'
                    else:
                        self._stage.home('both')
                        self._message = '已自动触发位移平台双轴归零'
            except Exception as exc:
                self._last_error = self._message = f'自动双轴归零失败：{exc}'
            self._broadcast()

    def shutdown(self):
        self.stop(auto_home=False)
        with self._lock:
            for q in list(self._subscribers):
                try:
                    q.put(COORDINATOR_CLOSE_SENTINEL)
                except Exception:
                    pass
            self._subscribers.clear()

    # ---- 内部 ----

    def _release_energy_phase(self):
        """释放能量计阶段标记（保留已采集历史）。"""
        if self._use_energy and self._energy is not None:
            try:
                self._energy.set_collection_phase(None)
            except Exception:
                pass

    def _fail(self, exc, prefix):
        self._release_energy_phase()
        with self._lock:
            if self._active:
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

    def _spec_advertises_run_id(self):
        """现代管理器按 run 计量并复位帧计数（可标识 run_id）；旧 fake/client 累计计数。"""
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
        """仅返回本协调器所拥有 run 的 last_error；无关 run 的错误忽略。"""
        if self._spec is None or not self._use_spec:
            return None
        if self._spec_stop_unsafe or self._owned_spec_run_id is None:
            return None  # 无法归属到本 run：忽略
        current = self._spec_run_id()
        if current != self._owned_spec_run_id:
            return None
        try:
            return self._spec.status().get('last_error')
        except Exception:
            return None

    def _stop_spec_if_owned(self):
        """仅当光谱仪仍在本协调器拥有的 run 上时才停止，避免误停无关/后续 run。"""
        if self._spec is None:
            return
        if self._spec_stop_unsafe:
            return  # 现代管理器未返回 run_id：拒绝不安全清理
        if self._owned_spec_run_id is None:
            if self._spec_advertises_run_id():
                return  # 现代管理器无 token：无法确认所有权，拒绝
            try:
                self._spec.stop()  # 旧 fake/client：累计计数语义，无条件停止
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
                if phase == 'pre_roll':
                    if self._use_energy:
                        with self._lock:
                            self._energy_shots_delta = self._energy_shots() - self._base_energy
                            cur_deltas = (self._spec_frames_delta, self._energy_shots_delta)
                        now = time.time()
                        if cur_deltas != last_sent_deltas and now - last_delta_broadcast >= 0.2:
                            last_sent_deltas = cur_deltas
                            last_delta_broadcast = now
                            self._broadcast()
                    # 光谱仪直连异常停止（保留兼容语义）
                    if self._use_spec:
                        last_err = self._owned_spec_error()
                        if last_err:
                            self._stop_spec_if_owned()
                            if self._use_energy and self._energy is not None:
                                try:
                                    self._energy.pause()
                                except Exception:
                                    pass
                            self._release_energy_phase()
                            with self._lock:
                                if my_epoch == self._epoch and self._active:
                                    self._phase = 'error'
                                    self._active = False
                                    self._ended_at = time.time()
                                    self._last_error = '光谱仪采集异常停止：%s' % last_err
                                    self._message = self._last_error
                            self._broadcast()
                            return
                    # 1.0s 预采集后启动位移平台（不依赖首帧）
                    mono_elapsed = time.monotonic() - getattr(self, '_mono_start', time.monotonic())
                    if mono_elapsed >= 1.0:
                        # 锁外读起点坐标（安全，只读）
                        try:
                            st0 = self._stage.read_status()
                            self._stage_start_x = st0.get('x_pos', 0.0)
                            self._stage_start_y = st0.get('y_pos', 0.0)
                        except Exception:
                            self._stage_start_x = None
                            self._stage_start_y = None
                        # 锁内原子检查 + exec：stop 无法在检查与 exec 之间完成
                        # 不重新绑定 my_epoch（使用 _loop 开头的捕获值）
                        with self._lock:
                            # 旧代次线程直接退出，不接管新一轮
                            if my_epoch != self._epoch:
                                return
                            if not self._active or self._stop_event.is_set():
                                return  # stop 已完成，不再 exec
                            try:
                                self._stage.exec(list(self._stage_lines))
                            except Exception as exc:
                                if self._spec is not None:
                                    try:
                                        self._stop_spec_if_owned()
                                    except Exception:
                                        pass
                                if self._use_energy and self._energy is not None:
                                    try:
                                        self._energy.pause()
                                    except Exception:
                                        pass
                                self._release_energy_phase()
                                if my_epoch == self._epoch and self._active:
                                    self._phase = 'error'
                                    self._active = False
                                    self._ended_at = time.time()
                                    self._last_error = '位移平台启动失败：%s' % exc
                                    self._message = self._last_error
                                self._broadcast()
                                return
                            # exec 返回，仍持锁；stop 无法在 exec 期间完成
                            if self._stop_event.is_set():
                                if self._spec is not None:
                                    try:
                                        self._stop_spec_if_owned()
                                    except Exception:
                                        pass
                                if self._use_energy and self._energy is not None:
                                    try:
                                        self._energy.pause()
                                    except Exception:
                                        pass
                                self._release_energy_phase()
                                if my_epoch == self._epoch and self._active:
                                    self._phase = 'stopped'
                                    self._active = False
                                    self._ended_at = time.time()
                                    self._message = '已停止一键联合采集'
                                self._broadcast()
                                return
                            # exec 成功，进入 running
                            self._phase = 'running'
                            self._stage_started_at = time.time()
                            self._message = '位移平台脚本运行中（等待实际运动后变蓝）'
                        self._broadcast()
                        continue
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
                    # 运行阶段：本 run 超时/返回错误 → 准确失败并清理本 run 设备
                    if self._use_spec:
                        err = self._owned_spec_error()
                        if err:
                            self._stop_spec_if_owned()
                            if self._use_energy and self._energy is not None:
                                try:
                                    self._energy.pause()
                                except Exception:
                                    pass
                            self._release_energy_phase()
                            with self._lock:
                                if my_epoch == self._epoch and self._active:
                                    self._phase = 'error'
                                    self._active = False
                                    self._ended_at = time.time()
                                    self._last_error = '光谱仪采集异常停止：%s' % err
                                    self._message = self._last_error
                            self._broadcast()
                            return
                    # 达到请求光谱帧数：仅停光谱仪，位移平台继续
                    if (self._use_spec and self._requested_spec_frames
                            and not self._spec_stopped_for_frames
                            and self._spec_frame_count() >= self._requested_spec_frames):
                        self._stop_spec_if_owned()
                        self._spec_stopped_for_frames = True
                    if not stage_started:
                        if self._stage_running() or (grace_deadline is not None and time.monotonic() >= grace_deadline):
                            stage_started = True
                        else:
                            time.sleep(0.02)
                            continue
                    # 检测实际运动：x_state==1 或 y_state==1，或坐标确实改变
                    st = self._stage_read_status_safe()
                    if st is not None:
                        x_state = st.get('x_state', 0)
                        y_state = st.get('y_state', 0)
                        x_pos = st.get('x_pos', 0.0)
                        y_pos = st.get('y_pos', 0.0)
                        moved = (x_state == 1 or y_state == 1)
                        if not moved and self._stage_start_x is not None:
                            moved = (abs(x_pos - self._stage_start_x) > 1e-6 or abs(y_pos - self._stage_start_y) > 1e-6)
                        if moved and not getattr(self, '_blue_switched', False):
                            self._blue_switched = True
                            if self._use_energy and self._energy is not None:
                                try:
                                    self._energy.set_collection_phase('stage_moving')
                                except Exception:
                                    pass
                            with self._lock:
                                if my_epoch == self._epoch and self._active:
                                    self._message = '位移平台运动中（能量计 stage_moving，蓝色）'
                            self._broadcast()
                        if not st.get('script_running'):
                            if st.get('script_paused'):
                                if self._spec is not None:
                                    try:
                                        self._stop_spec_if_owned()
                                    except Exception:
                                        pass
                                if self._use_energy and self._energy is not None:
                                    try:
                                        self._energy.pause()
                                    except Exception:
                                        pass
                                self._release_energy_phase()
                                with self._lock:
                                    if my_epoch == self._epoch and self._active:
                                        self._phase = 'stopped'
                                        self._active = False
                                        self._ended_at = time.time()
                                        self._message = '位移平台被软限位/急停打断，已停止联合采集'
                                self._broadcast()
                                return
                            # 脚本自然跑完
                            if self._spec is not None:
                                try:
                                    self._stop_spec_if_owned()
                                except Exception:
                                    pass
                            if self._use_energy and self._energy is not None:
                                try:
                                    self._energy.pause()
                                except Exception:
                                    pass
                            self._release_energy_phase()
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
