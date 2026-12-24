"""SimLIBS 位移平台（9030）实验集成模块。

架构：Python 后端按需拉起 x86 桥接进程 SimLIBS.StageBridge9030.exe（纯 .NET
Framework 4.x，JSON-Lines over stdin/stdout），桥接进程内通过 P/Invoke 直接调用
dfjzh9030dll.dll。本模块提供：
  - Bridge9030Client：桥接进程 JSON-Lines 客户端（真实硬件）
  - MockStageClient：完整模拟 9030 平台（自动化测试，mock=True）
  - StageManager：进程级单例，管理初始化/移动/回零/脚本/参数持久化/SSE 广播
  - CLOSE_SENTINEL：SSE 关闭哨兵，供 server.py 复用同一对象

线程模型：Bridge9030Client 读循环与轮询线程仅通过 self._write_lock 串行化对
stdin 的写入；StageManager._lock 保护状态与订阅者列表；MockStageClient 内部用
RLock + Condition，home()/脚本在后台线程执行，可被 stop() 中断。
"""

from __future__ import annotations

from functools import wraps

import json
import logging
import math
import os
import queue
import subprocess
import threading
import time
import uuid
from pathlib import Path

# 桥接 EXE 默认位置：backend/stage_bridge/SimLIBS.StageBridge9030.exe
_DEFAULT_EXE = Path(__file__).resolve().parents[1] / 'stage_bridge' / 'SimLIBS.StageBridge9030.exe'

DEFAULT_STAGE_PARAMS = {
    'x_speed': 2.0,      # X 轴速度 mm/s（与原上位机 p.xml 默认一致）
    'y_speed': 1.0,      # Y 轴速度 mm/s
    'x_acc': 10.0,       # X 轴加速度
    'y_acc': 10.0,       # Y 轴加速度
}

# 默认安全行程：实测导轨 45 mm，预置 40 × 40 mm 开箱即保护（留 5 mm 余量）。
# reset_travel_limits() 可显式清除为未标定态供放开调试；default=True 可一键恢复本默认值。
DEFAULT_TRAVEL_LIMITS = {
    'calibrated': True,
    'x_min': 0.0,
    'x_max': 40.0,
    'y_min': 0.0,
    'y_max': 40.0,
    'calibrated_at': None,
}

# 默认最大单侧探测距离（mm）：与实测 45 mm 导轨匹配，范围 5~200。
DEFAULT_MAX_SEEK_MM = 45.0


_BRIDGE_RESET = '位移平台桥接已重置，请重新连接初始化'


class StageError(RuntimeError):
    """位移平台操作失败（桥接进程返回 ok=false 或通信失败）。"""


def default_data_dir() -> Path:
    """参数持久化目录：优先环境变量 SIMLIBS_DATA_DIR，否则 backend/data。"""
    env = os.environ.get('SIMLIBS_DATA_DIR')
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1] / 'data'


def resolve_dll_dir(dll_path=None):
    """解析 dfjzh9030dll.dll 所在目录。

    顺序：显式 dll_path（文件或目录）-> 环境变量 SIMLIBS_STAGE_DLL_DIR ->
    D:\LIBS\位移平台 -> D:\LIBS。
    """
    candidates = []
    if dll_path:
        p = Path(dll_path)
        candidates.append(p if p.is_dir() else p.parent)
    env_dir = os.environ.get('SIMLIBS_STAGE_DLL_DIR')
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.append(Path('D:\LIBS\位移平台'))
    candidates.append(Path('D:\LIBS'))
    for cand in candidates:
        try:
            if cand.is_file() and cand.name.lower() == 'dfjzh9030dll.dll':
                return cand.parent
            if cand.is_dir():
                if (cand / 'dfjzh9030dll.dll').is_file():
                    return cand
        except OSError:
            continue
    raise StageError(
        '未找到 dfjzh9030dll.dll：请通过 dll_path 参数指定 DLL 目录，'
        '或设置环境变量 SIMLIBS_STAGE_DLL_DIR，'
        f'已搜索位置：{[str(c) for c in candidates]}'
    )


class Bridge9030Client:
    """SimLIBS.StageBridge9030.exe 的 JSON-Lines 客户端（真实硬件驱动）。

    进程按需拉起：首次请求时启动，exit 命令或 close() 时回收。
    stdout 由独立读取线程解析，按 id 匹配响应；写入失败/无响应时给出中文错误。
    所有对 stdin 的写入都经 self._write_lock 串行化，防止轮询线程与控制
    请求并发写管道交错。
    """

    def __init__(self, exe_path=None, request_timeout=30.0):
        self.exe_path = Path(exe_path) if exe_path else _DEFAULT_EXE
        self.generation = 0
        self.request_timeout = request_timeout
        self._proc = None
        self._start_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending = {}
        self._pending_lock = threading.Lock()
        self._reader = None
        self._homing = False

    # ---- 进程生命周期 ----

    def start(self, dll_dir=None):
        with self._start_lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            self._reap_locked()
            if not self.exe_path.is_file():
                raise StageError(f'桥接程序不存在：{self.exe_path}')
            argv = [str(self.exe_path)]
            if dll_dir:
                argv += ['--dll-dir', str(dll_dir)]
            try:
                self._proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                )
            except OSError as exc:
                raise StageError(f'拉起桥接进程失败：{exc}') from exc
            self._reader = threading.Thread(target=self._read_loop, args=(self._proc,), daemon=True)
            self._reader.start()

    def _reap_locked(self):
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        self.generation += 1
        try:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)
        except Exception:
            pass
        for stream in (getattr(proc, 'stdin', None), getattr(proc, 'stdout', None)):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass

    def _reap(self, expected=None):
        """线程安全的进程回收封装（持 _start_lock 调 _reap_locked）。"""
        with self._start_lock:
            if expected is None or self._proc is expected:
                self._reap_locked()

    def _read_loop(self, proc):
        for raw in iter(proc.stdout.readline, b''):
            line = raw.decode('utf-8', 'replace').strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            with self._pending_lock:
                holder = self._pending.pop(msg.get('id'), None)
            if holder is not None:
                holder['response'] = msg
                holder['event'].set()

    # ---- JSON-Lines 请求 ----

    def _request(self, cmd, args=None, timeout=None):
        if cmd in ('init', 'ping'):
            self.start()
        proc = self._proc
        if proc is None or proc.poll() is not None:
            if proc is not None:
                self._reap(proc)
            raise StageError(_BRIDGE_RESET)
        req_id = uuid.uuid4().hex[:12]
        holder = {'event': threading.Event(), 'response': None}
        with self._pending_lock:
            self._pending[req_id] = holder
        payload = {'id': req_id, 'cmd': cmd, 'args': args or {}}
        try:
            with self._write_lock:
                proc.stdin.write((json.dumps(payload, ensure_ascii=False) + chr(10)).encode('utf-8'))
                proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            self._reap(proc)
            raise StageError(f'桥接进程写入失败：{exc}') from exc
        if not holder['event'].wait(timeout if timeout is not None else self.request_timeout):
            with self._pending_lock:
                self._pending.pop(req_id, None)
            self._reap(proc)
            raise StageError(f'桥接进程无响应（{cmd}），请检查 9030 控制卡状态')
        resp = holder['response'] or {}
        if not resp.get('ok'):
            raise StageError(resp.get('error') or f'{cmd} 命令失败')
        return resp.get('data') or {}

    # ---- 高层接口（与 MockStageClient 保持一致） ----

    def ping(self):
        return self._request('ping')

    def init(self):
        return self._request('init')

    def move(self, axis, pos):
        return self._request('move', {'axis': axis, 'pos': float(pos)})

    def move_xy(self, x, y):
        """双轴同时定位：桥接依次下发 X、Y 的 MoveAxis（均为非阻塞硬件启动）。"""
        return self._request('move_xy', {'x': float(x), 'y': float(y)})

    def stop(self):
        return self._request('stop')

    def exit(self):
        return self._request('exit')

    def home(self, axis):
        self._homing = True
        try:
            return self._request('home', {'axis': axis})
        finally:
            self._homing = False

    def zero(self, axis):
        return self._request('zero', {'axis': axis})

    def set_params(self, x_speed, y_speed, x_acc, y_acc):
        return self._request('set_params', {
            'x_speed': float(x_speed), 'y_speed': float(y_speed),
            'x_acc': float(x_acc), 'y_acc': float(y_acc),
        })

    def set_limits(self, enabled):
        return self._request('set_limits', {'enabled': bool(enabled)})

    def exec(self, lines):
        return self._request('exec', {'lines': list(lines)})

    def resume_script(self):
        """继续执行上次被 stop() 中断的脚本剩余步骤。"""
        return self._request('resume')

    def calibrate_limits(self, axes='both', max_seek_mm=DEFAULT_MAX_SEEK_MM):
        """手动触发低速行程与限位标定（后台执行，可被 stop() 取消）。"""
        return self._request(
            'calibrate_limits', {'axes': axes, 'max_seek_mm': float(max_seek_mm)})

    def set_soft_limits(self, enabled, x_min=0.0, x_max=None, y_min=0.0, y_max=None):
        """下发软限位到桥接（到达 x_max/y_max 即停）。旧桥接不认识该命令时优雅忽略。"""
        try:
            return self._request('set_soft_limits', {
                'enabled': bool(enabled),
                'x_min': float(x_min), 'x_max': None if x_max is None else float(x_max),
                'y_min': float(y_min), 'y_max': None if y_max is None else float(y_max),
            })
        except StageError:
            return {'ok': False, 'ignored': True}

    def read_status(self):
        data = self._request('status') or {}
        data.setdefault('homing', self._homing)
        return data

    def close(self):
        """发送 exit 停机并回收进程；桥接进程 stdin EOF 时自身也会安全退出。"""
        try:
            if self._proc is not None and self._proc.poll() is None:
                try:
                    self._request('exit', timeout=5)
                except StageError:
                    pass
        finally:
            self._reap()
class MockStageClient:
    """MockStageClient：完整模拟 9030 平台，供自动化测试（mock=True）。

    模拟内容：初始化、X/Y 位置与状态、IO1~6、限位开关、GoHomeX/Y、
    脚本 G/X/XI/Y/YI/HomeX/HomeY 执行与停止；位置由后台动画线程逼近目标。
    home() 与真实 TurntableController.Home() 一致：后台线程执行，可被 stop() 中断。
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._cv = threading.Condition(self._lock)
        self._initialized = False
        self._x_pos = 0.0
        self._y_pos = 0.0
        self._x_target = 0.0
        self._y_target = 0.0
        self._x_state = 0    # 0 = 到位/空闲，1 = 运动中
        self._y_state = 0
        self._io_bits = [0] * 17   # 下标 1~16 对应 IO1~IO16
        # 软限位（set_soft_limits 下发；到达 x_max/y_max 且正向运动即停机）
        self._soft_limits = {'enabled': True, 'x_min': 0.0, 'x_max': 40.0, 'y_min': 0.0, 'y_max': 40.0}
        self._soft_tripped = False
        self._soft_msg = ''
        self._limits = True
        self._params = dict(DEFAULT_STAGE_PARAMS)
        self._script_running = False
        self._script_error = None
        self._script_thread = None
        self._script_stop = threading.Event()
        self._script_paused = False
        self._script_steps = []
        self._resume_index = 0
        self._animator = None
        self._animator_stop = threading.Event()
        self._home_thread = None
        self._homing = False
        self._home_completed = False
        self._home_done = {'x': False, 'y': False}
        # ---- 限位标定状态（与桥接 TurntableController 对齐） ----
        self._calibrating = False
        self._calibration_stage = ''
        self._calibration_error = None
        self._calibrated_limits = None
        self._cal_thread = None
        self._cal_stop = threading.Event()

    # ---- 内部动画（位置逼近目标，模拟真实运动） ----

    def _animate(self):
        while not self._animator_stop.is_set():
            with self._cv:
                for name in ('x', 'y'):
                    if name == 'x':
                        cur, tgt, state = self._x_pos, self._x_target, self._x_state
                        speed = self._params['x_speed']
                    else:
                        cur, tgt, state = self._y_pos, self._y_target, self._y_state
                        speed = self._params['y_speed']
                    if abs(tgt - cur) < 1e-6:
                        if state != 0:
                            if name == 'x':
                                self._x_state = 0
                            else:
                                self._y_state = 0
                    else:
                        step = max(speed * 0.05, 0.02)
                        moving_positive = tgt > cur
                        if moving_positive:
                            new = min(cur + step, tgt)
                        else:
                            new = max(cur - step, tgt)
                        # 软限位：回零期间跳过（与真实 C# 桥接一致）；
                        # 非回零正向越过 x_max/y_max 立即停机
                        if self._soft_limits['enabled'] and not self._homing:
                            limit = (self._soft_limits['x_max'] if name == 'x'
                                     else self._soft_limits['y_max'])
                            if moving_positive and limit is not None and (
                                    new > limit + 1e-6
                                    or (tgt > limit + 1e-6 and new >= limit - 1e-6)):
                                new = limit
                                if name == 'x':
                                    self._x_pos, self._x_target, self._x_state = new, new, 0
                                else:
                                    self._y_pos, self._y_target, self._y_state = new, new, 0
                                self._soft_tripped = True
                                self._soft_msg = '%s 轴到达软限位 %.1f mm，已自动停止' % (name.upper(), limit)
                                break
                        if name == 'x':
                            self._x_pos, self._x_state = new, 1
                        else:
                            self._y_pos, self._y_state = new, 1
                self._cv.notify_all()
            self._animator_stop.wait(0.02)

    def _ensure_animator(self):
        if self._animator is None or not self._animator.is_alive():
            self._animator_stop.clear()
            self._animator = threading.Thread(target=self._animate, daemon=True)
            self._animator.start()

    def _require_initialized(self):
        if not self._initialized:
            raise StageError('平台未初始化，请先初始化')

    def _halt_axes(self):
        self._x_target, self._y_target = self._x_pos, self._y_pos
        self._x_state = self._y_state = 0

    def _set_target(self, axis, pos):
        if axis == 'x':
            self._x_target = float(pos)
            self._x_state = 1
        else:
            self._y_target = float(pos)
            self._y_state = 1

    def _wait_settled(self, axis, timeout=10.0):
        """等待某轴到位（模拟桥接侧 axisMoveSyn 的轮询等待）。"""
        if self._script_stop.is_set():
            return True   # stop() 已请求中断：立即返回
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._cv:
                if self._script_stop.is_set():
                    return True
                state = self._x_state if axis == 'x' else self._y_state
                pos = self._x_pos if axis == 'x' else self._y_pos
                tgt = self._x_target if axis == 'x' else self._y_target
                if state == 0 or abs(pos - tgt) < 1e-6:
                    return True
            time.sleep(0.02)
        return False

    # ---- 高层接口（与 Bridge9030Client 保持一致） ----

    def ping(self):
        return {'pong': True}

    def init(self):
        with self._lock:
            self._initialized = True
            self._script_stop.clear()
            self._ensure_animator()

    def move(self, axis, pos):
        if axis not in ('x', 'y'):
            raise StageError('axis 必须为 x 或 y')
        with self._lock:
            self._require_initialized()
            self._set_target(axis, pos)

    def move_xy(self, x, y):
        """双轴同时定位：与桥接 MoveXY 一致，两个目标同时下发（非阻塞）。"""
        with self._lock:
            self._require_initialized()
            self._set_target('x', x)
            self._set_target('y', y)

    def stop(self):
        with self._lock:
            self._script_stop.set()
            self._cal_stop.set()
            self._halt_axes()
            workers = (self._script_thread, self._cal_thread, self._home_thread)
        deadline = time.monotonic() + 1.0
        for worker in workers:
            if worker and worker is not threading.current_thread():
                worker.join(max(0, deadline - time.monotonic()))

    def exit(self):
        self.stop()
        with self._lock:
            self._script_steps = []
            self._resume_index = 0
            self._script_paused = False
            self._initialized = False
            self._animator_stop.set()

    def home(self, axis):
        """回零：与真实 TurntableController.Home() 一致——后台线程执行，可被 stop() 中断。"""
        if axis not in ('x', 'y', 'both'):
            raise StageError('axis 必须为 x、y 或 both')
        names = ('x',) if axis == 'x' else (('y',) if axis == 'y' else ('x', 'y'))
        with self._lock:
            self._require_initialized()
            if self._homing:
                raise StageError('回零正在执行，请稍候再试')
        self.stop()
        with self._lock:
            if self._script_running or self._calibrating:
                raise StageError('旧任务尚未停止，请稍后重试')
            # 回零抢占脚本后清空旧脚本暂停态与旧软限位标志，避免 UI 残余「已暂停」
            self._script_steps = []
            self._resume_index = 0
            self._script_paused = False
            self._script_error = None
            self._soft_tripped = False
            self._soft_msg = ''
            self._script_stop.clear()
            self._home_done = {name: False for name in names}
            self._homing = True
            self._home_completed = False

        def _run_home():
            try:
                for name in names:
                    if self._script_stop.is_set():
                        return
                    self._go_home(name)
                    with self._lock:
                        self._home_done[name] = True
                with self._lock:
                    # 双轴均回零完成才标记 home_completed（单轴/被中断不标记）
                    if axis == 'both' and not self._script_stop.is_set():
                        self._homing = False
                        self._home_completed = True
            finally:
                with self._lock:
                    self._homing = False

        self._home_thread = threading.Thread(target=_run_home, daemon=True)
        self._home_thread.start()

    def _go_home(self, name):
        """模拟 GoHomeX/GoHomeY：回到负限位 -> 取消限位 -> 走 +1mm -> 恢复限位 -> 清零。"""
        if self._script_stop.is_set():
            return
        with self._lock:
            # 回零加速（仅测试模拟：真实硬件速度由用户参数决定）
            saved = dict(self._params)
            self._params['x_speed'] = 120.0
            self._params['y_speed'] = 120.0
            self._set_target(name, -60)
        if self._script_stop.is_set():
            with self._lock:
                self._params = saved
            return
        self._wait_settled(name)
        if self._script_stop.is_set():
            with self._lock:
                self._params = saved
            return
        with self._lock:
            if name == 'x':
                self._x_target = 1
                self._x_state = 1
            else:
                self._y_target = 1
                self._y_state = 1
        self._wait_settled(name)
        if self._script_stop.is_set():
            with self._lock:
                self._params = saved
            return
        with self._lock:
            if name == 'x':
                self._x_pos, self._x_target, self._x_state = 0.0, 0.0, 0
            else:
                self._y_pos, self._y_target, self._y_state = 0.0, 0.0, 0
            self._params = saved

    def zero(self, axis):
        if axis not in ('x', 'y'):
            raise StageError('axis 必须为 x 或 y')
        with self._lock:
            self._require_initialized()
            if axis == 'x':
                self._x_pos, self._x_target, self._x_state = 0.0, 0.0, 0
            else:
                self._y_pos, self._y_target, self._y_state = 0.0, 0.0, 0

    def set_params(self, x_speed, y_speed, x_acc, y_acc):
        with self._lock:
            self._params = {
                'x_speed': float(x_speed), 'y_speed': float(y_speed),
                'x_acc': float(x_acc), 'y_acc': float(y_acc),
            }

    def set_limits(self, enabled):
        with self._lock:
            self._limits = bool(enabled)

    def exec(self, lines):
        if not lines:
            raise StageError('脚本不能为空')
        with self._lock:
            self._require_initialized()
            if self._script_running:
                raise StageError('程序正在执行，请先终止程序后再执行')
            if self._homing or self._calibrating:
                raise StageError('平台正在回零或标定，请稍后执行')
            self._halt_axes()
            self._script_error = None
            steps = self._parse_steps(list(lines))
            if self._script_error:
                raise StageError(self._script_error)
            self._validate_steps(steps)
            self._script_running = True
            self._script_stop.clear()
            self._script_steps = steps
            self._resume_index = 0
            self._script_paused = False
            self._script_thread = threading.Thread(target=self._run_script, daemon=True)
            self._script_thread.start()

    def _parse_steps(self, lines):
        """把脚本展开为绝对坐标步骤；G 在启动时捕获起点并展开为 count*4 步。"""
        steps = []
        for raw in lines:
            parts = [p.strip() for p in str(raw).split(',')]
            cmd = parts[0].upper() if parts else ''
            try:
                if cmd == 'G':
                    x_target = float(parts[1])
                    y_step = float(parts[2])
                    count = int(parts[3])
                    xstart = self._x_pos
                    cur_y = self._y_pos
                    for _ in range(count):
                        steps.append({'axis': 'x', 'target': xstart + x_target})
                        cur_y += y_step
                        steps.append({'axis': 'y', 'target': cur_y})
                        steps.append({'axis': 'x', 'target': xstart})
                        cur_y += y_step
                        steps.append({'axis': 'y', 'target': cur_y})
                elif cmd == 'HOMEX':
                    steps.append({'home': 'x'})
                elif cmd == 'HOMEY':
                    steps.append({'home': 'y'})
                elif cmd == 'X':
                    steps.append({'axis': 'x', 'target': float(parts[1])})
                elif cmd == 'XI':
                    steps.append({'axis': 'x', 'delta': float(parts[1])})
                elif cmd == 'Y':
                    steps.append({'axis': 'y', 'target': float(parts[1])})
                elif cmd == 'YI':
                    # 修正原上位机笔误：按 Y 轴增量（读取 Y 当前位置）
                    steps.append({'axis': 'y', 'delta': float(parts[1])})
            except (ValueError, IndexError):
                self._script_error = '脚本指令格式错误'
                return []
        return steps

    def _validate_steps(self, steps):
        if not self._soft_limits['enabled']:
            return
        pos = {'x': self._x_pos, 'y': self._y_pos}
        for step in steps:
            if 'home' in step:
                pos[step['home']] = 0.0
                continue
            axis = step['axis']
            target = step.get('target', pos[axis] + step.get('delta', 0))
            lo, hi = self._soft_limits[axis + '_min'], self._soft_limits[axis + '_max']
            if hi is not None and not lo <= target <= hi:
                raise StageError(f'{axis.upper()} 轴目标 {target:.3f} mm 超出标定行程 [{lo}, {hi}] mm')
            pos[axis] = target

    def _run_script(self):
        interrupted = False
        try:
            while self._resume_index < len(self._script_steps):
                if self._script_stop.is_set():
                    interrupted = True
                    break
                step = self._script_steps[self._resume_index]
                if 'home' in step:
                    self._go_home(step['home'])
                    if self._script_stop.is_set():
                        interrupted = True
                        break
                else:
                    axis = step['axis']
                    if 'delta' in step and 'target' not in step:
                        # 相对指令：执行该步时计算并记录绝对目标，续跑沿同一目标走
                        with self._lock:
                            start = self._x_pos if axis == 'x' else self._y_pos
                        step['target'] = start + step['delta']
                    self.move(axis, step['target'])
                    self._wait_settled(axis)
                    if self._script_stop.is_set():
                        interrupted = True
                        break
                self._resume_index += 1
                time.sleep(0.02)
        except (StageError, ValueError, IndexError):
            with self._lock:
                self._script_error = '脚本指令格式错误'
            interrupted = True
        finally:
            with self._lock:
                self._script_running = False
                if interrupted and self._resume_index < len(self._script_steps):
                    self._script_paused = True
                else:
                    self._script_steps = []
                    self._resume_index = 0
                    self._script_paused = False

    def resume_script(self):
        """从断点继续执行被 stop() 中断的脚本剩余步骤。"""
        with self._lock:
            if self._script_running:
                raise StageError('程序正在执行，请勿重复启动')
            if (not self._script_paused or not self._script_steps
                    or self._resume_index >= len(self._script_steps)):
                raise StageError('当前没有可继续运行的已中断程序')
            self._validate_steps(self._script_steps[self._resume_index:])
            self._script_error = None
            self._script_paused = False
            self._script_running = True
            self._script_stop.clear()
            self._script_thread = threading.Thread(target=self._run_script, daemon=True)
            self._script_thread.start()

    def calibrate_limits(self, axes='both', max_seek_mm=DEFAULT_MAX_SEEK_MM):
        """模拟低速行程与限位标定：后台线程执行，可被 stop() 取消。"""
        if axes not in ('x', 'y', 'both'):
            raise StageError('axes 必须为 x、y 或 both')
        try:
            seek = float(max_seek_mm)
        except (TypeError, ValueError):
            raise StageError('max_seek_mm 必须为数字')
        if not math.isfinite(seek) or not (5.0 <= seek <= 200.0):
            raise StageError('max_seek_mm 必须为 5~200 mm 之间的数字')
        with self._lock:
            if self._calibrating or (self._cal_thread is not None and self._cal_thread.is_alive()):
                raise StageError('限位标定正在执行，请稍候再试')
            if self._script_running:
                raise StageError('任务脚本正在执行，请先终止程序再标定')
            self._calibrating = True
            self._calibration_error = None
            self._calibration_stage = '正在开启硬件限位并切换低速...'
            self._calibrated_limits = None
            self._cal_stop = threading.Event()
            self._cal_thread = threading.Thread(
                target=self._calibration_worker, args=(axes, seek), daemon=True)
            self._cal_thread.start()

    def _calibration_worker(self, axes='both', max_seek_mm=60.0):
        def stage(text):
            with self._lock:
                self._calibration_stage = text

        def wait(ms):
            # 以 Event 等待实现可中断的短睡眠，stop() 立即唤醒
            self._cal_stop.wait(ms / 1000.0)
            if self._cal_stop.is_set():
                raise StageError('标定已被停止')

        try:
            stage('正在开启硬件限位并切换低速...')
            wait(300)
            axis_names = ('x', 'y') if axes == 'both' else (axes,)
            for name in axis_names:
                stage('正在低速寻找 ' + name.upper() + ' 轴负限位 (0 mm)...')
                self._set_target(name, -max_seek_mm)
                self._cal_stop.wait(0.35)
                if self._cal_stop.is_set():
                    raise StageError('标定已被停止')
                self._set_target(name, 1)
                self._cal_stop.wait(0.35)
                if self._cal_stop.is_set():
                    raise StageError('标定已被停止')
                with self._lock:
                    if name == 'x':
                        self._x_pos, self._x_target, self._x_state = 0.0, 0.0, 0
                    else:
                        self._y_pos, self._y_target, self._y_state = 0.0, 0.0, 0
                stage('正在低速测量 ' + name.upper() + ' 轴正限位行程...')
                self._set_target(name, 55)
                self._cal_stop.wait(0.35)
                if self._cal_stop.is_set():
                    raise StageError('标定已被停止')
                self._set_target(name, 49)
                self._cal_stop.wait(0.35)
            with self._lock:
                result = {'calibrated': True}
                for name in axis_names:
                    result[name + '_min'] = 0.0
                    result[name + '_max'] = min(50.0, float(max_seek_mm))
                self._calibrated_limits = result
                self._calibration_stage = '标定完成'
        except StageError as exc:
            with self._lock:
                self._calibration_error = str(exc)
                self._calibration_stage = '标定已中止'
        except Exception as exc:  # pragma: no cover - 防御性兜底
            with self._lock:
                self._calibration_error = '标定失败：' + str(exc)
                self._calibration_stage = '标定已中止'
        finally:
            with self._lock:
                self._calibrating = False

    def set_soft_limits(self, enabled, x_min=0.0, x_max=None, y_min=0.0, y_max=None):
        """设置软限位：enabled=False 完全放开；x_max/y_max 为 None 表示该轴不限制。"""
        with self._lock:
            self._soft_limits = {
                'enabled': bool(enabled),
                'x_min': float(x_min),
                'x_max': None if x_max is None else float(x_max),
                'y_min': float(y_min),
                'y_max': None if y_max is None else float(y_max),
            }
            if enabled:
                self._soft_tripped = False
                self._soft_msg = ''
        return {'ok': True, 'ignored': False}

    def close(self):
        with self._lock:
            self._animator_stop.set()
            self._initialized = False

    def read_status(self):
        with self._lock:
            return {
                'initialized': self._initialized,
                'x_pos': self._x_pos,
                'y_pos': self._y_pos,
                'x_state': self._x_state,
                'y_state': self._y_state,
                'io_bits': list(self._io_bits[1:7]),
                'io_bits_16': list(self._io_bits[1:17]),
                'soft_limit_tripped': self._soft_tripped,
                'soft_limit_message': self._soft_msg,
                'script_running': self._script_running,
                'script_error': self._script_error,
                'script_paused': self._script_paused,
                'script_step': self._resume_index,
                'script_total': len(self._script_steps),
                'homing': self._homing,
                'home_completed': self._home_completed,
                'limits_enabled': self._limits,
                'calibrating': self._calibrating,
                'calibration_stage': self._calibration_stage,
                'calibration_error': self._calibration_error,
                'calibrated_limits': self._calibrated_limits,
            }
class _SnapshotQueue:
    """SSE 订阅队列：有界，满时丢弃最旧帧、保留最新（防止背压泄漏）。"""

    def __init__(self, maxsize=8):
        self._q = queue.Queue(maxsize=maxsize)

    def put(self, item):
        try:
            self._q.put_nowait(item)
        except queue.Full:
            try:
                self._q.get_nowait()   # 丢弃最旧的一帧
            except queue.Empty:
                pass
            try:
                self._q.put_nowait(item)
            except queue.Full:
                pass

    def get(self, timeout=None):
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None

    def wake(self):
        """投递关闭哨兵（绕过丢弃策略，确保 SSE 循环退出）。"""
        try:
            self._q.put_nowait(CLOSE_SENTINEL)
        except queue.Full:
            pass


CLOSE_SENTINEL = object()   # SSE 关闭哨兵（server.py 复用同一对象）


def _stage_operation(method):
    @wraps(method)
    def run(self, *args, **kwargs):
        with self._lock:
            self._op_seq += 1
            self._sync_bridge_state()
        try:
            return method(self, *args, **kwargs)
        finally:
            with self._lock:
                self._sync_bridge_state()
    return run


class StageManager:
    """位移平台管理器：server.py 实例化为进程级单例 STAGE_MANAGER。

    - 驱动后端：Bridge9030Client（真实）或 MockStageClient（mock=True）
    - 后台轮询线程：已初始化时以约 100ms 间隔读取状态并广播给所有 SSE 订阅者
    - 参数持久化：data_dir/stage_params.json（x_speed/y_speed/x_acc/y_acc/dll_path）
    """

    def __init__(self, mock=False, data_dir=None, exe_path=None, poll_interval=0.1):
        self._mock = bool(mock)
        self._exe_path = exe_path
        self._client = MockStageClient() if self._mock else Bridge9030Client(exe_path=exe_path)
        self._data_dir = Path(data_dir) if data_dir else default_data_dir()
        self._params_path = self._data_dir / 'stage_params.json'
        self._params = dict(DEFAULT_STAGE_PARAMS)
        self._lock = threading.RLock()
        self._subscribers = []
        # 最近一次已记录到日志的 home_error，避免每 100ms 重复打日志
        self._last_logged_home_error = ''
        self._poll_thread = None
        self._poll_stop = threading.Event()
        self._poll_interval = poll_interval
        self._initialized = False
        self._dll_path = None
        self._last_error = None
        self._travel_limits = dict(DEFAULT_TRAVEL_LIMITS)
        self._op_seq = 0
        # 软限位看门狗上次位置基线（用于漂移判定；回零/标定期间重置为 None）
        self._watchdog_prev_pos = {'x': None, 'y': None}
        self._client_generation = getattr(self._client, 'generation', 0)
        self._user_exited = False
        self._auto_init_attempted = False
        self._load_params()

    # ---- 参数持久化 ----

    def _load_params(self):
        try:
            if self._params_path.is_file():
                data = json.loads(self._params_path.read_text(encoding='utf-8'))
                for key in DEFAULT_STAGE_PARAMS:
                    if key in data:
                        self._params[key] = float(data[key])
                limits = data.get('travel_limits') or {}
                for key in DEFAULT_TRAVEL_LIMITS:
                    if key in limits:
                        value = limits[key]
                        if key in ('x_min', 'y_min'):
                            self._travel_limits[key] = float(value)
                        elif key in ('x_max', 'y_max'):
                            self._travel_limits[key] = float(value) if value is not None else None
                        else:
                            self._travel_limits[key] = value
                # 旧版本遗留未设限配置：calibrated=False 且两轴上限均为 None 且未显式清除，
                # 自动沿用安全的 40 × 40 mm 默认限位，防止实机老配置静默关闭软限位。
                if (not limits.get('calibrated') and limits.get('x_max') is None
                        and limits.get('y_max') is None and not limits.get('user_cleared')):
                    self._travel_limits = dict(DEFAULT_TRAVEL_LIMITS)
                if data.get('dll_path'):
                    self._dll_path = str(data['dll_path'])
        except (OSError, ValueError, TypeError):
            self._params = dict(DEFAULT_STAGE_PARAMS)

    def _save_params(self):
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            payload = dict(self._params)
            payload['travel_limits'] = dict(self._travel_limits)
            if self._dll_path:
                payload['dll_path'] = self._dll_path
            self._params_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError as exc:
            self._last_error = f'参数保存失败：{exc}'

    def _io_bits_16(self, data):
        """16 位 IO 透传：底层未返回 io_bits_16 时以 io_bits 补零至 16 位。"""
        raw = data.get('io_bits_16')
        if isinstance(raw, (list, tuple)) and len(raw) >= 16:
            return [int(bit) & 1 for bit in raw[:16]]
        base = data.get('io_bits') or [0, 0, 0, 0, 0, 0]
        out = [int(bit) & 1 for bit in base[:16]]
        while len(out) < 16:
            out.append(0)
        return out

    def _sync_soft_limits(self, enabled=None):
        """把当前 travel_limits 同步下发给客户端（软限位双保险之一）。"""
        if not self._initialized or self._client is None:
            return
        with self._lock:
            limits = dict(self._travel_limits)
        if enabled is None:
            enabled = bool(limits.get('calibrated'))
        try:
            self._client.set_soft_limits(
                enabled,
                x_min=float(limits.get('x_min') or 0.0),
                x_max=limits.get('x_max'),
                y_min=float(limits.get('y_min') or 0.0),
                y_max=limits.get('y_max'))
        except StageError:
            pass   # 客户端不支持时静默忽略

    def _check_soft_limit_watchdog(self, status):
        """Python 轮询层第二道看门狗：标定态下正向越过 x_max/y_max 立即急停。"""
        data = getattr(status, '_mock_status', status)
        if not isinstance(data, dict):
            return
        if data.get('calibrating') or data.get('homing'):
            with self._lock:
                self._watchdog_prev_pos = {'x': None, 'y': None}
            return
        limits = data.get('travel_limits') or {}
        if not limits.get('calibrated'):
            return
        with self._lock:
            if self._client is None:
                return
            client = self._client
        tripped = []
        x_max = limits.get('x_max')
        y_max = limits.get('y_max')
        x_pos = float(data.get('x_pos', 0.0))
        y_pos = float(data.get('y_pos', 0.0))
        with self._lock:
            prev_x = self._watchdog_prev_pos.get('x')
            prev_y = self._watchdog_prev_pos.get('y')
        if (data.get('x_state') == 1 and x_max is not None
                and x_pos > float(x_max) + 0.05
                and (prev_x is None or x_pos >= prev_x - 0.005)):
            tripped.append('X')
        if (data.get('y_state') == 1 and y_max is not None
                and y_pos > float(y_max) + 0.05
                and (prev_y is None or y_pos >= prev_y - 0.005)):
            tripped.append('Y')
        # 每拍更新基线，供下一拍漂移判定（静止越限读数也能建立基线）
        with self._lock:
            self._watchdog_prev_pos['x'] = x_pos
            self._watchdog_prev_pos['y'] = y_pos
        if not tripped:
            return
        try:
            self.stop()
        except StageError:
            pass
        with self._lock:
            self._watchdog_prev_pos = {'x': None, 'y': None}
        with self._lock:
            self._last_error = '触发安全软限位（%s 已到达 %.1f mm），已自动立即停止' % (
                '、'.join(tripped), float(x_max if 'X' in tripped else y_max))
    # ---- 生命周期 ----

    def init(self, dll_path=None, mock=None):
        """初始化平台。未初始化时允许切换 mock（重建客户端）；已初始化后禁止切换。

        真实驱动未显式传 dll_path 时，先尝试已持久化的 self._dll_path，
        再按默认顺序解析 resolve_dll_dir。
        """
        with self._lock:
            self._sync_bridge_state()
            if self._initialized:
                if mock is not None and bool(mock) != self._mock:
                    raise StageError('初始化后不能再切换驱动后端，请先退出')
                raise StageError('平台已初始化，请勿重复初始化')
            if mock is not None and bool(mock) != self._mock:
                self._mock = bool(mock)
                self._client.close()
                self._client = MockStageClient() if self._mock else Bridge9030Client(exe_path=self._exe_path)
            if not self._mock:
                resolved = resolve_dll_dir(dll_path or self._dll_path)
                self._dll_path = str(resolved)
                self._client.start(resolved)
            try:
                self._client.init()
            except StageError as exc:
                self._last_error = str(exc)
                self._client.close()
                raise
            self._last_error = None
            self._client_generation = getattr(self._client, 'generation', 0)
            self._initialized = True
            self._user_exited = False
            self._auto_init_attempted = False
            self._watchdog_prev_pos = {'x': None, 'y': None}
            self._save_params()
            self._sync_soft_limits()
            self._start_polling()
            return self.read_status()

    @_stage_operation
    def exit(self):
        """停机：停轮询 -> exit 停机释放控制卡 -> close() 回收桥接进程句柄。"""
        with self._lock:
            if not self._initialized:
                return self.read_status()
            self._stop_polling()
            self._watchdog_prev_pos = {'x': None, 'y': None}
            try:
                self._client.exit()
            except StageError as exc:
                self._last_error = str(exc)
            finally:
                self._client.close()
            self._initialized = False
            self._user_exited = True
            return self.read_status()

    def shutdown(self):
        """安全停机：停轮询 -> exit 停机释放卡 -> 回收桥接子进程 -> 清空订阅。"""
        self._stop_polling()
        try:
            if self._initialized:
                try:
                    self._client.exit()
                except StageError:
                    pass
                self._initialized = False
        finally:
            self._client.close()
            with self._lock:
                subscribers = list(self._subscribers)
                self._subscribers = []
            for q in subscribers:
                q.wake()

    # ---- 轮询与 SSE ----

    def _start_polling(self):
        if self._poll_thread is not None and self._poll_thread.is_alive():
            return
        self._poll_stop.clear()
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()

    def _stop_polling(self):
        self._poll_stop.set()
        thread = self._poll_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._poll_thread = None

    def _poll_loop(self):
        while not self._poll_stop.is_set():
            try:
                status = self.read_status()
            except Exception:
                status = None
            if status is not None:
                self._check_soft_limit_watchdog(status)
            if status is not None:
                with self._lock:
                    subscribers = list(self._subscribers)
                for q in subscribers:
                    q.put(status)
            self._poll_stop.wait(self._poll_interval)

    def subscribe(self):
        """注册 SSE 订阅队列（返回队列；调用方负责 get 循环）。"""
        q = _SnapshotQueue()
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            try:
                self._subscribers.remove(q)
            except ValueError:
                pass

    # ---- 操作接口 ----

    def ping(self):
        return self._client.ping()

    @_stage_operation
    def move(self, axis, pos):
        if axis not in ('x', 'y'):
            raise StageError('axis 必须为 x 或 y')
        self._require_initialized()
        cur = self._current_pos()
        self._assert_axis_within_limits(
            axis, float(pos),
            cur=(cur[0] if axis == 'x' else cur[1]) if cur else None)
        self._client.move(axis, float(pos))

    @_stage_operation
    def move_xy(self, x, y):
        """双轴同时定位：一次请求同时下发 X、Y 目标。"""
        self._require_initialized()
        cur = self._current_pos()
        self._assert_axis_within_limits('x', float(x), cur=(cur[0] if cur else None))
        self._assert_axis_within_limits('y', float(y), cur=(cur[1] if cur else None))
        self._client.move_xy(float(x), float(y))

    @_stage_operation
    def stop(self):
        # 未初始化时静默返回（no-op）；已初始化时立即下发，不被 home/脚本阻塞
        if not self._initialized:
            return
        self._client.stop()

    @_stage_operation
    def home(self, axis):
        self._require_initialized()
        result = self._client.home(axis)
        if isinstance(result, str) and result:
            raise StageError(result)

    @property
    def op_seq(self):
        with self._lock:
            return self._op_seq

    @property
    def operation_lock(self):
        """供协调器原子地采样停止序号、核对序号并下发归零。"""
        return self._lock

    @_stage_operation
    def zero(self, axis):
        if axis not in ('x', 'y'):
            raise StageError('axis 必须为 x 或 y')
        self._require_initialized()
        self._client.zero(axis)

    def set_params(self, x_speed=None, y_speed=None, x_acc=None, y_acc=None, dll_path=None):
        """更新并持久化参数；未初始化时仅写盘不下发硬件。

        dll_path 为 None 表示不修改；空字符串表示清空已持久化的 dll_path。
        """
        with self._lock:
            if x_speed is not None:
                self._params['x_speed'] = float(x_speed)
            if y_speed is not None:
                self._params['y_speed'] = float(y_speed)
            if x_acc is not None:
                self._params['x_acc'] = float(x_acc)
            if y_acc is not None:
                self._params['y_acc'] = float(y_acc)
            if dll_path is not None:
                self._dll_path = str(dll_path) if dll_path != '' else None
                self._user_exited = False
                self._auto_init_attempted = False
            params = dict(self._params)
        if self._initialized:
            self._client.set_params(
                params['x_speed'], params['y_speed'], params['x_acc'], params['y_acc'])
        self._save_params()

    def set_limits(self, enabled):
        self._require_initialized()
        self._client.set_limits(enabled)

    @_stage_operation
    def exec(self, lines):
        if isinstance(lines, str):
            raw = lines.split(chr(10))
            if not any(l.strip() for l in raw):
                raise StageError('脚本不能为空')
            lines = [l.strip() for l in raw if l.strip()]
        elif isinstance(lines, (list, tuple)):
            stripped = [str(l).strip() for l in lines if str(l).strip()]
            if not stripped:
                raise StageError('脚本不能为空')
            lines = stripped
        else:
            raise StageError('脚本必须为字符串或行列表')
        if not lines:
            raise StageError('脚本不能为空')
        self._require_initialized()
        self._validate_script_within_limits(lines)
        self._client.exec(list(lines))

    # exec_script 别名（server.py 与测试可用任一名字）
    exec_script = exec

    @_stage_operation
    def resume_script(self):
        """继续执行上次 stop() 中断的脚本剩余步骤（先做累计越界校验）。"""
        self._require_initialized()
        steps = getattr(self._client, '_script_steps', None)
        index = getattr(self._client, '_resume_index', 0)
        if steps is not None:
            self._validate_script_within_limits(list(steps[index:]))
        return self._client.resume_script()

    # ---- 行程限位（标定 / 手动设定 / 清除）与软限位硬拦截 ----

    def _current_pos(self):
        """读取当前实时位置（读失败返回 None，仅影响报错文案，不影响拦截本身）。"""
        try:
            data = self._read_client_status()
        except StageError:
            self._require_initialized()
            return None
        return (float(data.get('x_pos', 0.0) or 0.0), float(data.get('y_pos', 0.0) or 0.0))

    def _assert_axis_within_limits(self, axis, pos, cur=None):
        """已标定时软限位硬拦截：超界直接抛 StageError，不下发硬件。"""
        with self._lock:
            limits = dict(self._travel_limits)
        if not limits.get('calibrated'):
            return
        name = 'X' if axis == 'x' else 'Y'
        lo_key, hi_key = ('x_min', 'x_max') if axis == 'x' else ('y_min', 'y_max')
        lo = float(limits.get(lo_key) or 0.0)
        hi = limits.get(hi_key)
        if hi is None:
            return
        if not lo <= pos <= float(hi):
            raise StageError(
                '%s 轴目标 %.3f mm（当前 %.3f mm）超出标定行程 [%.3f, %.3f] mm，已拦截'
                % (name, pos, cur if cur is not None else float('nan'), lo, float(hi)))

    def _validate_script_within_limits(self, lines):
        """已标定时对脚本做累计坐标静态越界校验：以硬件实时位置为起点，
        逐条累计虚拟当前位置 (cur_x, cur_y)，任一步超出行程即拦截
        （防“当前 10 mm + 跑 40 mm”漏检）。"""
        with self._lock:
            limits = dict(self._travel_limits)
        if not limits.get('calibrated'):
            return
        try:
            data = self._read_client_status()
        except StageError as exc:
            self._require_initialized()
            raise StageError('无法读取当前实时位置，已拦截程序执行以防超限') from exc
        cur_x = float(data.get('x_pos', 0.0) or 0.0)
        cur_y = float(data.get('y_pos', 0.0) or 0.0)

        def check(axis, pos, cur):
            self._assert_axis_within_limits(axis, pos, cur=cur)

        for raw in lines:
            parts = [p.strip() for p in str(raw).split(',')]
            if not parts:
                continue
            cmd = parts[0].upper()
            try:
                if cmd == 'G':
                    x_target = float(parts[1])
                    y_step = float(parts[2])
                    count = int(parts[3])
                    xstart = cur_x
                    for _ in range(count):
                        check('x', cur_x + x_target, cur_x)
                        check('y', cur_y + y_step, cur_y)
                        check('x', cur_x, cur_x)
                        check('y', cur_y + 2 * y_step, cur_y)
                        cur_y += 2 * y_step
                elif cmd in ('X', 'Y'):
                    val = float(parts[1])
                    if cmd == 'X':
                        check('x', val, cur_x)
                        cur_x = val
                    else:
                        check('y', val, cur_y)
                        cur_y = val
                elif cmd in ('XI', 'YI'):
                    delta = float(parts[1])
                    if cmd == 'XI':
                        nxt = cur_x + delta
                        check('x', nxt, cur_x)
                        cur_x = nxt
                    else:
                        nxt = cur_y + delta
                        check('y', nxt, cur_y)
                        cur_y = nxt
                elif cmd == 'HOMEX':
                    cur_x = 0.0
                elif cmd == 'HOMEY':
                    cur_y = 0.0
                # 其他格式错误交由 exec 自身的解析校验报错
            except (ValueError, IndexError):
                continue   # 格式错误交由 exec 自身的解析校验报错

    @_stage_operation
    def calibrate_limits(self, axes='both', max_seek_mm=DEFAULT_MAX_SEEK_MM):
        """低速行程与限位标定；完成后按轴合并写入并持久化 travel_limits。"""
        if axes not in ('x', 'y', 'both'):
            raise StageError('axes 必须为 x、y 或 both')
        try:
            seek = float(max_seek_mm)
        except (TypeError, ValueError):
            raise StageError('max_seek_mm 必须为数字')
        if not math.isfinite(seek) or not (5.0 <= seek <= 200.0):
            raise StageError('max_seek_mm 必须为 5~200 mm 之间的数字')
        self._require_initialized()
        # 标定期间放开软限位，避免寻零/测程动作被看门狗误拦
        self._sync_soft_limits(False)
        try:
            self._client.calibrate_limits(axes=axes, max_seek_mm=seek)
            # 轮询等待标定结束（桥接后台线程 / Mock 后台线程均在此期间可被 stop() 取消）
            deadline = time.monotonic() + 300.0
            while time.monotonic() < deadline:
                data = self._read_client_status()
                if not data.get('calibrating'):
                    break
                time.sleep(0.1)
            data = self._read_client_status()
            error = data.get('calibration_error')
            if error:
                raise StageError(str(error))
            result = data.get('calibrated_limits')
            if not isinstance(result, dict) or not result.get('calibrated'):
                raise StageError('限位标定未返回有效结果')
            with self._lock:
                limits = dict(self._travel_limits)
                if axes in ('x', 'both'):
                    if result.get('x_max') is None:
                        raise StageError('限位标定结果缺少 x_max')
                    limits['x_min'] = float(result.get('x_min') or 0.0)
                    limits['x_max'] = float(result['x_max'])
                if axes in ('y', 'both'):
                    if result.get('y_max') is None:
                        raise StageError('限位标定结果缺少 y_max')
                    limits['y_min'] = float(result.get('y_min') or 0.0)
                    limits['y_max'] = float(result['y_max'])
                limits['calibrated'] = True
                limits['calibrated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
                self._travel_limits = limits
                limits.pop('user_cleared', None)
            self._save_params()
        finally:
            self._sync_soft_limits()
        return self.read_status()

    def set_travel_limits(self, x_max=None, y_max=None):
        """手动设定行程并持久化（标定开关打开，x_max/y_max 必须为正数）。"""
        if x_max is None and y_max is None:
            raise StageError('请至少设置 X 或 Y 轴最大行程（mm）')
        for name, value in (('x_max', x_max), ('y_max', y_max)):
            if value is None:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise StageError('%s 必须为数字' % name)
            if not math.isfinite(number) or number <= 0:
                raise StageError('%s 必须为正数（mm）' % name)
        with self._lock:
            limits = dict(self._travel_limits)
            if x_max is not None:
                limits['x_max'] = float(x_max)
            if y_max is not None:
                limits['y_max'] = float(y_max)
            limits['calibrated'] = True
            limits['calibrated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
            limits.pop('user_cleared', None)
            self._travel_limits = limits
        self._save_params()
        self._sync_soft_limits()
        return self.read_status()

    def reset_travel_limits(self, default=False):
        """清除标定（恢复未标定态供放开调试）；default=True 一键恢复 40×40 默认安全限位。"""
        with self._lock:
            if default:
                self._travel_limits = dict(DEFAULT_TRAVEL_LIMITS)
            else:
                self._travel_limits = {
                    'calibrated': False,
                    'x_min': 0.0, 'x_max': None,
                    'y_min': 0.0, 'y_max': None,
                    'calibrated_at': None,
                    'user_cleared': True,
                }
        self._save_params()
        self._sync_soft_limits()
        return self.read_status()

    def _sync_bridge_state(self, data=None):
        if self._initialized and (
                getattr(self._client, 'generation', 0) != self._client_generation
                or (data is not None and data.get('initialized') is False)):
            self._initialized = False
            self._auto_init_attempted = True
            self._last_error = _BRIDGE_RESET

    def _require_initialized(self):
        with self._lock:
            self._sync_bridge_state()
            if not self._initialized:
                if self._last_error == _BRIDGE_RESET:
                    raise StageError(_BRIDGE_RESET)
                raise StageError('平台未初始化，请先初始化')

    def _read_client_status(self):
        self._require_initialized()
        try:
            data = self._client.read_status() or {}
        except StageError:
            self._require_initialized()
            raise
        with self._lock:
            self._sync_bridge_state(data)
            self._require_initialized()
        return data

    def read_status(self):
        """返回完整状态快照。未初始化时绝不调用 client.read_status()
        （避免拉起桥接进程），始终返回含 driver/params/dll_path/last_error/
        travel_limits/calibrating/calibration_stage/calibration_error 的结构。"""
        if not self._initialized:
            return self._empty_status()
        with self._lock:
            driver = 'mock' if self._mock else 'bridge'
            initialized = self._initialized
            params = dict(self._params)
            dll_path = self._dll_path
            last_error = self._last_error
        data = {}
        if initialized:
            try:
                data = self._read_client_status()
            except StageError as exc:
                with self._lock:
                    if not self._initialized:
                        return self._empty_status()
                    self._last_error = str(exc)
                data = {}
                last_error = str(exc)
        home_error = data.get('home_error') or ''
        home_diag = data.get('home_diag') or ''
        if home_error and home_error != self._last_logged_home_error:
            logging.getLogger(__name__).warning('home_error=%s home_diag=%s', home_error, home_diag)
            self._last_logged_home_error = home_error
        elif not home_error:
            self._last_logged_home_error = ''
        return {
            'initialized': initialized,
            'driver': driver,
            'x_pos': data.get('x_pos', 0.0),
            'y_pos': data.get('y_pos', 0.0),
            'status_error': not bool(data),
            'x_state': data.get('x_state', 0),
            'y_state': data.get('y_state', 0),
            'io_bits': data.get('io_bits', [0, 0, 0, 0, 0, 0]),
            'io_bits_16': self._io_bits_16(data),
            'soft_limit_tripped': bool(data.get('soft_limit_tripped', False)),
            'soft_limit_message': data.get('soft_limit_message') or '',
            'script_running': data.get('script_running', False),
            'script_error': data.get('script_error'),
            'script_paused': data.get('script_paused', False),
            'script_step': data.get('script_step', 0),
            'script_total': data.get('script_total', 0),
            'homing': bool(data.get('homing', False)),
            'home_completed': bool(data.get('home_completed', False)),
            'home_error': home_error,
            'home_diag': home_diag,
            'require_home': False,
            'limits_enabled': data.get('limits_enabled', True),
            'params': params,
            'dll_path': dll_path,
            'last_error': last_error,
            'travel_limits': dict(self._travel_limits),
            'calibrating': bool(data.get('calibrating', False)),
            'calibration_stage': data.get('calibration_stage') or '',
            'calibration_error': data.get('calibration_error'),
        }

    def _empty_status(self):
        """未初始化时的完整空快照：绝不拉起桥接进程，只回本地已知字段。"""
        with self._lock:
            driver = 'mock' if self._mock else 'bridge'
            params = dict(self._params)
            dll_path = self._dll_path
            last_error = self._last_error
            travel_limits = dict(self._travel_limits)
        return {
            'initialized': False,
            'driver': driver,
            'x_pos': 0.0,
            'y_pos': 0.0,
            'x_state': 0,
            'y_state': 0,
            'io_bits': [0, 0, 0, 0, 0, 0],
            'io_bits_16': [0] * 16,
            'soft_limit_tripped': False,
            'soft_limit_message': '',
            'script_running': False,
            'script_error': None,
            'script_paused': False,
            'script_step': 0,
            'script_total': 0,
            'homing': False,
            'home_completed': False,
            'home_error': '',
            'home_diag': '',
            'require_home': False,
            'limits_enabled': True,
            'params': params,
            'dll_path': dll_path,
            'last_error': last_error,
            'travel_limits': travel_limits,
            'calibrating': False,
            'calibration_stage': '',
            'calibration_error': None,
        }

    @property
    def params(self):
        with self._lock:
            return dict(self._params)

    @property
    def last_error(self):
        with self._lock:
            return self._last_error

    @property
    def is_mock(self):
        return self._mock

    @property
    def dll_path(self):
        return self._dll_path

    @property
    def user_exited(self):
        with self._lock:
            return bool(self._user_exited)

    def auto_init_if_ready(self, force_retry=False):
        """检测到桥接 EXE 与 DLL 均存在时自动初始化平台（免手动点击「初始化」）。

        保护：已初始化绝不重复 InitCard；mock 模式不自动初始化；
        用户手动退出后不擅自重连（force_retry 也不重连，尊重手动退出）；
        一次失败后不再反复重试（force_retry=True 才重试）。
        """
        with self._lock:
            self._sync_bridge_state()
            if self._initialized:
                return True
            if self._mock:
                return False
            if self._user_exited:
                return False
            if self._auto_init_attempted and not force_retry:
                return False
            exe_path = Path(self._exe_path) if self._exe_path else _DEFAULT_EXE
            if not exe_path.is_file():
                return False
            try:
                resolve_dll_dir(self._dll_path)
            except StageError:
                return False
            self._auto_init_attempted = True
        try:
            self.init()
            return True
        except StageError:
            return False


# 进程级单例：server.py 与测试共用
STAGE_MANAGER = StageManager()
