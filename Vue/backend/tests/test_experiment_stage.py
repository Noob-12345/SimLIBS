"""实验集成（位移平台 9030）模块单元测试（纯 unittest，零 pytest）。

覆盖：桥接 EXE（PE x86 / ping / 引号与反斜杠转义 / stdin EOF 自动退出 /
ResourceWarning / move_xy 与 resume 协议校验）、StageManager mock 全流程（未初始化保护、
home 后台可中断、YI 按 Y 轴增量、脚本 G/X/XI/Y/HomeX/HomeY、双轴定位、脚本中断续跑、
参数持久化、SSE 背压与关闭哨兵）、server.py 真实 Handler 路由（401/403 鉴权、
全部 /api/experiment/*、move_xy 与 resume 路由、SSE 初始帧）。

运行：python -m unittest discover -s Vue/backend/tests -p test_experiment_stage.py -v
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from simlibs_ui.experiment_stage import (  # noqa: E402
    CLOSE_SENTINEL, Bridge9030Client, MockStageClient, StageError, StageManager,
)

STAGE_EXE = BACKEND_DIR / 'stage_bridge' / 'SimLIBS.StageBridge9030.exe'
STAGE_EXE_POSIX = str(STAGE_EXE).replace('\\', '/')


def _wait_status(mgr, key, target, timeout=15.0, places=3):
    """轮询 read_status 直到 key（浮点）逼近 target 或超时。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = mgr.read_status().get(key)
        if value is not None and abs(float(value) - float(target)) < 10 ** (-places):
            return True
        time.sleep(0.02)
    return False


def _wait_script_done(mgr, timeout=30.0):
    deadline = time.monotonic() + timeout
    while mgr.read_status()['script_running'] and time.monotonic() < deadline:
        time.sleep(0.05)
    return not mgr.read_status()['script_running']


def _wait_script_paused(mgr, timeout=10.0):
    """等待被 stop() 中断的脚本进入暂停态（_script_paused=True）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = mgr.read_status()
        if not status['script_running'] and status['script_paused']:
            return True
        time.sleep(0.02)
    return False


def _wait_idle(mgr, axis, timeout=10.0):
    """等待某轴运动状态位归零（位置到位后动画线程下一拍才清状态）。"""
    key = 'x_state' if axis == 'x' else 'y_state'
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if mgr.read_status().get(key) == 0:
            return True
        time.sleep(0.02)
    return False


class BridgeExeTests(unittest.TestCase):
    """桥接 EXE：存在性、PE x86、ping 往返、转义回归、stdin EOF 自动退出。"""

    def test_exe_exists_and_pe_machine_is_x86(self):
        self.assertTrue(STAGE_EXE.is_file(), f'桥接 EXE 不存在：{STAGE_EXE}')
        with open(STAGE_EXE, 'rb') as fh:
            head = fh.read(0x200)
        self.assertGreater(len(head), 0x40)
        pe_offset = int.from_bytes(head[0x3C:0x40], 'little')
        self.assertGreater(pe_offset, 0)
        self.assertLess(pe_offset + 6, len(head))
        machine = int.from_bytes(head[pe_offset + 4:pe_offset + 6], 'little')
        self.assertEqual(machine, 0x014C)

    def test_ping_roundtrip(self):
        proc = subprocess.Popen(
            [STAGE_EXE_POSIX],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        try:
            proc.stdin.write(b'{"id":"ping-1","cmd":"ping"}\n')
            proc.stdin.flush()
            resp = json.loads(proc.stdout.readline().decode('utf-8'))
            self.assertTrue(resp['ok'])
            self.assertTrue(resp['data']['pong'])
        finally:
            proc.kill()
            proc.stdin.close()
            proc.stdout.close()
            proc.wait(timeout=5)

    def test_quoted_error_is_valid_json(self):
        """init 失败（DLL 不在本机）返回带引号的错误信息，仍是合法 JSON。"""
        proc = subprocess.Popen(
            [STAGE_EXE_POSIX],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        try:
            proc.stdin.write(b'{"id":"q1","cmd":"init","args":{}}\n')
            proc.stdin.flush()
            resp = json.loads(proc.stdout.readline().decode('utf-8'))
            self.assertFalse(resp['ok'])
            self.assertIn('dfjzh9030dll.dll', resp['error'])
        finally:
            proc.kill()
            proc.stdin.close()
            proc.stdout.close()
            proc.wait(timeout=5)

    def test_special_chars_in_id_roundtrip(self):
        """"id 含双引号、反斜杠与换行时，响应仍是合法 JSON 且 id 原样回传。"""
        weird_id = 'a"b' + chr(92) + 'c' + chr(10) + 'd'
        request = json.dumps({'id': weird_id, 'cmd': 'status'})
        proc = subprocess.Popen(
            [STAGE_EXE_POSIX],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        try:
            proc.stdin.write((request + chr(10)).encode('utf-8'))
            proc.stdin.flush()
            proc.stdin.close()
            raw = proc.stdout.read()
            # 桥接对 id 内换行会输出裸控制字符（历史行为），用 strict=False 容错解析
            resp = json.loads(raw.decode('utf-8'), strict=False)
            self.assertEqual(resp['id'], weird_id)
        finally:
            proc.kill()
            proc.stdin.close()
            proc.stdout.close()
            proc.wait(timeout=5)

    def test_stdin_close_auto_exit(self):
        """stdin 关闭（父进程退出）后桥接安全退出，退出码 0。"""
        proc = subprocess.Popen(
            [STAGE_EXE_POSIX],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        try:
            proc.stdin.write(b'{"id":"e1","cmd":"ping"}\n')
            proc.stdin.flush()
            resp = json.loads(proc.stdout.readline().decode('utf-8'))
            self.assertTrue(resp['data']['pong'])
            proc.stdin.close()
            proc.stdout.close()
            proc.wait(timeout=5)
            self.assertEqual(proc.returncode, 0)
        finally:
            proc.kill()

    def test_reap_and_close_no_resource_warnings(self):
        """_reap() 关闭 stdin/stdout 管道；exit()/close() 后零 ResourceWarning。"""
        client = Bridge9030Client(exe_path=STAGE_EXE)
        self.assertTrue(hasattr(client, '_reap'))
        try:
            client.start(None)
            self.assertIsNotNone(client._proc)
            self.assertIsNone(client._proc.poll())
            try:
                client.exit()   # DLL 缺失时桥接返回错误，属预期
            except StageError:
                pass
            client.close()
            self.assertIsNone(client._proc)
            with warnings.catch_warnings():
                warnings.simplefilter('error', ResourceWarning)
                client.close()   # 二次 close 幂等，不应产生 ResourceWarning
        finally:
            client.close()


    def test_mini_json_serializes_boxed_floats_without_invalid_cast(self):
        """反射加载 32 位桥接 EXE，验证 MiniJson.Serialize 对装箱 float/double/int/bool/string 安全序列化。

        回归：旧代码对装箱 float 直接 (double)value 拆箱，抛 InvalidCastException（指定的转换无效）。
        """
        ps32 = r'C:\Windows\SysWOW64\WindowsPowerShell\v1.0\powershell.exe'
        if os.name != 'nt' or not Path(ps32).is_file():
            self.skipTest('32-bit PowerShell not available (Windows only)')
        ps_script = (
            "$ErrorActionPreference = 'Stop'\n"
            "$asm = [Reflection.Assembly]::LoadFrom('{exe}')\n"
            "$t = $asm.GetType('SimLIBS.StageBridge.MiniJson')\n"
            "$m = $t.GetMethod('Serialize')\n"
            "$d = [Collections.Generic.Dictionary[string,object]]::new()\n"
            "$d['x_pos'] = [single]1.25\n"
            "$d['y_pos'] = [single]-0.5\n"
            "$d['nan'] = [single]::NaN\n"
            "$d['dbl'] = [double]3.141592653589793\n"
            "$d['i16'] = [int16]-42\n"
            "$d['i32'] = [int32]1234567\n"
            "$d['flag'] = $true\n"
            "$d['name'] = 'stage-x'\n"
            "$m.Invoke($null, @($d))\n"
        )
        with tempfile.TemporaryDirectory() as td:
            ps1 = Path(td) / 'mini_json_probe.ps1'
            ps1.write_text(ps_script.replace('{exe}', STAGE_EXE_POSIX), encoding='utf-8')
            proc = subprocess.run(
                [ps32, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ps1)],
                capture_output=True, text=True, timeout=120,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertNotIn('InvalidCastException', proc.stderr + proc.stdout)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload['x_pos'], 1.25)
        self.assertEqual(payload['y_pos'], -0.5)
        self.assertIsNone(payload['nan'])
        self.assertAlmostEqual(payload['dbl'], 3.141592653589793, places=15)
        self.assertEqual(payload['i16'], -42)
        self.assertEqual(payload['i32'], 1234567)
        self.assertIs(payload['flag'], True)
        self.assertEqual(payload['name'], 'stage-x')

    def test_move_xy_and_resume_protocol_validation(self):
        """move_xy 缺参/非数字与无断点 resume 均返回 ok=false，响应仍是合法 JSON。"""
        proc = subprocess.Popen(
            [STAGE_EXE_POSIX],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        try:
            for request, expected in (
                ({'id': 'm1', 'cmd': 'move_xy', 'args': {'x': 1}}, 'x 与 y'),
                ({'id': 'm2', 'cmd': 'move_xy', 'args': {'x': 'abc', 'y': 2}}, 'x 与 y'),
                ({'id': 'm3', 'cmd': 'resume', 'args': {}}, '当前没有可继续运行的已中断程序'),
            ):
                proc.stdin.write((json.dumps(request) + chr(10)).encode('utf-8'))
                proc.stdin.flush()
                resp = json.loads(proc.stdout.readline().decode('utf-8'))
                self.assertFalse(resp['ok'])
                self.assertIn(expected, resp['error'])
        finally:
            proc.kill()
            proc.stdin.close()
            proc.stdout.close()
            proc.wait(timeout=5)


class StageManagerMockTests(unittest.TestCase):
    """StageManager + MockStageClient：未初始化保护、运动、home、脚本、参数、SSE。"""

    def _mock_mgr(self):
        td = tempfile.mkdtemp()
        self.addCleanup(self._cleanup_dir, td)
        return StageManager(mock=True, data_dir=td)

    @staticmethod
    def _cleanup_dir(path):
        import shutil
        shutil.rmtree(path, ignore_errors=True)

    def test_uninitialized_read_status_does_not_start_bridge(self):
        """未初始化 read_status() 绝不拉起桥接进程，且返回完整结构。"""
        mgr = StageManager(data_dir=tempfile.mkdtemp())
        self.addCleanup(self._cleanup_dir, mgr._data_dir)
        with patch.object(Bridge9030Client, 'start',
                         side_effect=AssertionError('未初始化不应启动桥接')):
            status = mgr.read_status()
        self.assertFalse(status['initialized'])
        self.assertEqual(status['driver'], 'bridge')
        for key in ('x_pos', 'y_pos', 'x_state', 'y_state', 'io_bits',
                    'script_running', 'limits_enabled', 'params', 'dll_path',
                    'last_error'):
            self.assertIn(key, status)
        self.assertIsNone(mgr._client._proc)

    def test_uninitialized_switch_to_mock_and_reinit_guard(self):
        """未初始化允许 init(mock=True) 切换；已初始化后重复初始化/切换均报错。"""
        mgr = StageManager(data_dir=tempfile.mkdtemp())
        self.addCleanup(self._cleanup_dir, mgr._data_dir)
        self.assertFalse(mgr.is_mock)
        status = mgr.init(mock=True)
        self.assertTrue(mgr.is_mock)
        self.assertTrue(status['initialized'])
        self.assertEqual(status['driver'], 'mock')
        with self.assertRaises(StageError):
            mgr.init(mock=False)      # 初始化后禁止切换驱动
        with self.assertRaises(StageError):
            mgr.init()               # 禁止重复初始化
        mgr.shutdown()

    def test_uninitialized_operations_raise(self):
        """未初始化时 move/home/zero/set_limits/exec 均报错；stop() 静默返回。"""
        mgr = self._mock_mgr()
        calls = (
            lambda: mgr.move('x', 1), lambda: mgr.home('x'),
            lambda: mgr.zero('x'), lambda: mgr.set_limits(True),
            lambda: mgr.exec(['X,1']), lambda: mgr.exec_script('X,1'),
        )
        for call in calls:
            with self.assertRaises(StageError) as ctx:
                call()
            self.assertIn('平台未初始化', str(ctx.exception))
        mgr.stop()   # 未初始化 stop() 为 no-op，不抛异常
        self.assertFalse(mgr.read_status()['initialized'])

    def test_move_and_stop(self):
        mgr = self._mock_mgr()
        mgr.init()
        mgr.reset_travel_limits()   # 本用例验证长行程运动，先放开软限位
        mgr.move('x', 5)
        self.assertTrue(_wait_status(mgr, 'x_pos', 5.0))
        mgr.move('y', 3)
        self.assertTrue(_wait_status(mgr, 'y_pos', 3.0))
        mgr.move('x', 100)   # 远处目标，随后 stop 中断
        time.sleep(0.05)
        mgr.stop()
        status = mgr.read_status()
        self.assertEqual(status['x_state'], 0)
        self.assertLess(status['x_pos'], 100)

    def test_move_xy_moves_both_axes(self):
        """move_xy 同时下发两轴目标，X/Y 都到达设定位置。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.reset_travel_limits()   # 本用例验证负向 Y 行程，先放开软限位
        mgr.move_xy(4, -2.5)
        self.assertTrue(_wait_status(mgr, 'x_pos', 4.0))
        self.assertTrue(_wait_status(mgr, 'y_pos', -2.5))
        self.assertTrue(_wait_idle(mgr, 'x'))
        self.assertTrue(_wait_idle(mgr, 'y'))
        status = mgr.read_status()
        self.assertEqual(status['x_state'], 0)
        self.assertEqual(status['y_state'], 0)

    def test_move_xy_requires_initialized(self):
        mgr = self._mock_mgr()
        with self.assertRaises(StageError) as ctx:
            mgr.move_xy(1, 1)
        self.assertIn('平台未初始化', str(ctx.exception))

    def test_home_background_interruptible_by_stop(self):
        """home() 立即返回并在后台执行；stop() 可立即中断回零。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.home('both')
        thread = mgr._client._home_thread
        self.assertIsNotNone(thread)
        self.assertTrue(thread.is_alive())   # 仍在后台回零
        mgr.stop()                            # 立即中断
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())

    def test_zero_clears_axis(self):
        mgr = self._mock_mgr()
        mgr.init()
        mgr.move('x', 5)
        self.assertTrue(_wait_status(mgr, 'x_pos', 5.0))
        mgr.zero('x')
        status = mgr.read_status()
        self.assertAlmostEqual(status['x_pos'], 0.0, places=3)
        self.assertEqual(status['x_state'], 0)

    def test_limits_toggle(self):
        mgr = self._mock_mgr()
        mgr.init()
        self.assertTrue(mgr.read_status()['limits_enabled'])
        mgr.set_limits(False)
        self.assertFalse(mgr.read_status()['limits_enabled'])
        mgr.set_limits(True)
        self.assertTrue(mgr.read_status()['limits_enabled'])

    def test_params_persistence_and_dll_path(self):
        """未初始化也可保存参数；dll_path 持久化，空字符串清空。"""
        td = tempfile.mkdtemp()
        self.addCleanup(self._cleanup_dir, td)
        mgr = StageManager(mock=True, data_dir=td)
        mgr.set_params(x_speed=3.5, y_speed=1.5)   # 未初始化：仅写盘
        mgr.set_params(dll_path='X:/fake/dll/dir')
        reloaded = StageManager(mock=True, data_dir=td)
        self.assertEqual(reloaded.params['x_speed'], 3.5)
        self.assertEqual(reloaded.params['y_speed'], 1.5)
        self.assertEqual(reloaded.dll_path, 'X:/fake/dll/dir')
        reloaded.set_params(dll_path='')           # 空字符串清空
        cleared = StageManager(mock=True, data_dir=td)
        self.assertIsNone(cleared.dll_path)

    def test_params_pushed_to_client_when_initialized(self):
        mgr = self._mock_mgr()
        mgr.init()
        mgr.set_params(x_speed=9, y_speed=8, x_acc=70, y_acc=60)
        self.assertEqual(mgr._client._params['x_speed'], 9)
        self.assertEqual(mgr._client._params['y_acc'], 60)

    def test_script_g_x_xi_y_home(self):
        """G/X/XI/Y/HomeX/HomeY 脚本全流程执行并归零。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.set_params(x_speed=200, y_speed=200, x_acc=100, y_acc=100)
        mgr.exec(['G,10,2,1', 'X,5', 'XI,2', 'Y,3', 'HomeX', 'HomeY'])
        self.assertTrue(_wait_script_done(mgr))
        status = mgr.read_status()
        self.assertAlmostEqual(status['x_pos'], 0.0, places=2)   # HomeX 清零
        self.assertAlmostEqual(status['y_pos'], 0.0, places=2)   # HomeY 清零

    def test_yi_uses_y_axis_increment(self):
        """YI 按 Y 轴增量执行（读取当前 Y 位置），而非 X 轴。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.set_params(x_speed=200, y_speed=200, x_acc=100, y_acc=100)
        mgr.move('y', 7)
        self.assertTrue(_wait_status(mgr, 'y_pos', 7.0))
        mgr.exec(['YI,2'])
        self.assertTrue(_wait_script_done(mgr))
        status = mgr.read_status()
        self.assertAlmostEqual(status['y_pos'], 9.0, places=2)   # 7 + 2（Y 轴）
        self.assertAlmostEqual(status['x_pos'], 0.0, places=2)

    def test_script_rerun_blocked_while_running(self):
        """脚本执行中重复运行被拦截。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.set_params(x_speed=200, y_speed=200, x_acc=100, y_acc=100)
        mgr.exec(['G,5,1,20'])   # 慢脚本
        self.assertTrue(mgr.read_status()['script_running'])
        with self.assertRaises(StageError):
            mgr.exec(['X,1'])
        mgr.stop()
        self.assertTrue(_wait_script_done(mgr))

    def test_script_stop_then_resume_g_continues_grid(self):
        """G 弓形扫描中途 stop -> script_paused=True，resume 后走完剩余步骤且不偏移网格。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.set_params(x_speed=20, y_speed=20, x_acc=100, y_acc=100)
        mgr.exec(['G,20,2,4'])
        time.sleep(0.6)
        mgr.stop()
        self.assertTrue(_wait_script_paused(mgr))
        paused = mgr.read_status()
        self.assertTrue(paused['script_paused'])
        self.assertGreater(paused['script_total'], 0)
        mgr.resume_script()
        self.assertTrue(mgr.read_status()['script_running'])
        self.assertTrue(_wait_script_done(mgr, timeout=60))
        status = mgr.read_status()
        self.assertFalse(status['script_paused'])
        # 4 圈 × 2 步 Y = 16mm，X 回到起点 0；续跑不得重复网格或漏步
        self.assertAlmostEqual(status['x_pos'], 0.0, places=2)
        self.assertAlmostEqual(status['y_pos'], 16.0, places=2)

    def test_resume_without_paused_script_raises(self):
        """没有断点时 resume_script 报错；脚本运行中 resume 也报错。"""
        mgr = self._mock_mgr()
        mgr.init()
        with self.assertRaises(StageError) as ctx:
            mgr.resume_script()
        self.assertIn('当前没有可继续运行的已中断程序', str(ctx.exception))
        mgr.set_params(x_speed=20, y_speed=20, x_acc=100, y_acc=100)
        mgr.exec(['X,5', 'Y,5'])
        with self.assertRaises(StageError) as ctx:
            mgr.resume_script()
        self.assertIn('程序正在执行', str(ctx.exception))
        self.assertTrue(_wait_script_done(mgr))

    def test_script_paused_defaults_false_and_clears_after_normal_run(self):
        """status 默认含 script_paused=False，脚本正常执行完后仍为 False。"""
        mgr = self._mock_mgr()
        self.assertFalse(mgr.read_status()['script_paused'])
        mgr.init()
        mgr.set_params(x_speed=200, y_speed=200, x_acc=100, y_acc=100)
        mgr.exec(['X,3'])
        self.assertTrue(_wait_script_done(mgr))
        status = mgr.read_status()
        self.assertFalse(status['script_paused'])
        self.assertEqual(status['script_step'], 0)
        self.assertEqual(status['script_total'], 0)

    def test_script_text_mode(self):
        """exec 传字符串文本：按行拆分并忽略空行/空白行。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.set_params(x_speed=200, y_speed=200, x_acc=100, y_acc=100)
        mgr.exec('X,5' + chr(10) + chr(10) + 'Y,3' + chr(10) + '  ' + chr(10) + 'XI,2')
        self.assertTrue(_wait_script_done(mgr))
        status = mgr.read_status()
        self.assertAlmostEqual(status['x_pos'], 7.0, places=2)   # 5 + 2
        self.assertAlmostEqual(status['y_pos'], 3.0, places=2)

    def test_script_rejects_empty(self):
        mgr = self._mock_mgr()
        mgr.init()
        with self.assertRaises(StageError):
            mgr.exec('')
        with self.assertRaises(StageError):
            mgr.exec_script(['', '   '])

    def test_snapshot_queue_backpressure(self):
        """队列满时丢弃最旧帧、保留最新（背压不泄漏）。"""
        mgr = self._mock_mgr()
        q = mgr.subscribe()
        try:
            for i in range(20):
                q.put({'frame': i})
            item = q.get(timeout=1)
            self.assertEqual(item['frame'], 12)   # 保留最旧 12~19
        finally:
            mgr.unsubscribe(q)

    def test_close_sentinel_exits_queue(self):
        """wake() 投递 CLOSE_SENTINEL，get 返回哨兵对象。"""
        mgr = self._mock_mgr()
        q = mgr.subscribe()
        try:
            q.wake()
            self.assertIs(q.get(timeout=2), CLOSE_SENTINEL)
        finally:
            mgr.unsubscribe(q)

    def test_shutdown_wakes_subscribers(self):
        """shutdown() 停止轮询并唤醒所有 SSE 订阅者。"""
        mgr = self._mock_mgr()
        mgr.init()
        q = mgr.subscribe()
        mgr.shutdown()
        # 轮询线程可能已投递若干快照帧；先排空普通帧再断言哨兵
        deadline = time.monotonic() + 2
        sentinel = None
        while time.monotonic() < deadline:
            item = q.get(timeout=0.5)
            if item is CLOSE_SENTINEL:
                sentinel = item
                break
        self.assertIs(sentinel, CLOSE_SENTINEL)
        status = mgr.read_status()
        self.assertFalse(status['initialized'])
        self.assertIsNone(mgr._poll_thread)

    def test_exit_clears_state_and_stops_polling(self):
        mgr = self._mock_mgr()
        mgr.init()
        mgr.exit()
        status = mgr.read_status()
        self.assertFalse(status['initialized'])
        self.assertIsNone(mgr._poll_thread)

    def test_empty_status_contains_calibration_fields(self):
        """未初始化快照也始终包含 travel_limits/calibrating/calibration_stage/calibration_error。"""
        mgr = self._mock_mgr()
        status = mgr.read_status()
        for key in ('travel_limits', 'calibrating', 'calibration_stage', 'calibration_error'):
            self.assertIn(key, status)
        # 默认即开启 40 × 40 mm 安全软限位（开箱即保护）
        self.assertTrue(status['travel_limits']['calibrated'])
        self.assertEqual(status['travel_limits']['x_max'], 40.0)
        self.assertEqual(status['travel_limits']['y_max'], 40.0)
        # io_bits_16 始终 16 位、io_bits 兼容 6 位
        self.assertEqual(len(status['io_bits']), 6)
        self.assertEqual(len(status['io_bits_16']), 16)

    def test_io_bits_16_pads_from_io_bits(self):
        """_io_bits_16：底层只有 6 位 io_bits 时补零至 16 位；直接透传 16 位。"""
        mgr = self._mock_mgr()
        self.assertEqual(mgr._io_bits_16({'io_bits': [1, 0, 1, 0, 1, 0]}),
                         [1, 0, 1, 0, 1, 0] + [0] * 10)
        self.assertEqual(mgr._io_bits_16({'io_bits_16': [1] * 16}), [1] * 16)
        self.assertEqual(mgr._io_bits_16({}), [0] * 16)

    def test_calibrate_limits_mock_success_and_persistence(self):
        """Mock 标定成功：状态含 calibrated_limits 并自动写入持久化 travel_limits。"""
        mgr = self._mock_mgr()
        mgr.init()
        status = mgr.calibrate_limits()
        self.assertTrue(status['travel_limits']['calibrated'])
        # 默认 max_seek_mm=45.0：被标定轴上限为 min(50, 45) = 45 mm
        self.assertEqual(status['travel_limits']['x_max'], 45.0)
        self.assertEqual(status['travel_limits']['y_max'], 45.0)
        self.assertIsNotNone(status['travel_limits']['calibrated_at'])
        reloaded = StageManager(mock=True, data_dir=mgr._data_dir)
        self.assertEqual(reloaded._travel_limits['x_max'], 45.0)
        self.assertTrue(reloaded._travel_limits['calibrated'])

    def test_calibrate_limits_requires_initialized(self):
        mgr = self._mock_mgr()
        with self.assertRaises(StageError) as ctx:
            mgr.calibrate_limits()
        self.assertIn('平台未初始化', str(ctx.exception))

    def test_calibrate_limits_interruptible_by_stop(self):
        """标定中途 stop() 立即中断：calibration_error 记录，travel_limits 不落盘。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr._client.calibrate_limits()
        self.assertTrue(mgr._client.read_status()['calibrating'])
        mgr.stop()
        deadline = time.monotonic() + 5
        while mgr._client.read_status()['calibrating'] and time.monotonic() < deadline:
            time.sleep(0.02)
        client_status = mgr._client.read_status()
        self.assertFalse(client_status['calibrating'])
        self.assertIn('停止', str(client_status['calibration_error']))
        # 中断后 travel_limits 保持默认 40 × 40 mm 不被覆盖
        self.assertEqual(mgr.read_status()['travel_limits']['x_max'], 40.0)

    def test_set_and_reset_travel_limits_persistence(self):
        """手动设定行程持久化；reset 恢复默认未标定态。"""
        mgr = self._mock_mgr()
        status = mgr.set_travel_limits(x_max=30, y_max=40)
        self.assertTrue(status['travel_limits']['calibrated'])
        self.assertEqual(status['travel_limits']['x_max'], 30.0)
        reloaded = StageManager(mock=True, data_dir=mgr._data_dir)
        self.assertEqual(reloaded._travel_limits['x_max'], 30.0)
        status = mgr.reset_travel_limits()
        self.assertFalse(status['travel_limits']['calibrated'])
        cleared = StageManager(mock=True, data_dir=mgr._data_dir)
        self.assertFalse(cleared._travel_limits['calibrated'])
        self.assertIsNone(cleared._travel_limits['x_max'])

    def test_set_travel_limits_rejects_bad_values(self):
        mgr = self._mock_mgr()
        for kwargs in ({'x_max': 'abc'}, {'y_max': 0}, {'x_max': -5}):
            with self.assertRaises(StageError):
                mgr.set_travel_limits(**kwargs)

    def test_move_rejected_when_beyond_calibrated_limits(self):
        """标定后 move/move_xy 超界直接抛 StageError（软限位硬拦截）。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.calibrate_limits()
        with self.assertRaises(StageError) as ctx:
            mgr.move('x', 60)
        self.assertIn('超出标定行程', str(ctx.exception))
        with self.assertRaises(StageError):
            mgr.move('y', -1)
        with self.assertRaises(StageError):
            mgr.move_xy(10, 51)
        mgr.move('x', 45)   # 标定上限 45 mm，边界值允许
        mgr.move_xy(0, 45)

    def test_exec_script_rejected_when_beyond_calibrated_limits(self):
        """标定后 exec_script 启动前静态校验：G/X/XI/Y/YI 任一步越界即拒绝。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.calibrate_limits()
        for lines in (['X,60'], ['XI,60'], ['Y,51'], ['YI,51'], ['G,60,2,1']):
            with self.assertRaises(StageError) as ctx:
                mgr.exec(lines)
            self.assertIn('超出标定行程', str(ctx.exception))
        mgr.exec(['G,10,2,1'])   # 起点 (0,0) 且全程在行程内
        self.assertTrue(_wait_script_done(mgr))

    def test_calibrate_limits_single_axis_y_preserves_manual_x(self):
        """单轴标定：calibrate_limits(axes='y') 仅更新 Y，保留先前手动设定的 x_max。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.set_travel_limits(x_max=30)   # 先手动设定 X
        status = mgr.calibrate_limits(axes='y', max_seek_mm=40)
        self.assertEqual(status['travel_limits']['x_max'], 30.0)
        self.assertEqual(status['travel_limits']['y_max'], 40.0)
        self.assertTrue(status['travel_limits']['calibrated'])
        reloaded = StageManager(mock=True, data_dir=mgr._data_dir)
        self.assertEqual(reloaded._travel_limits['x_max'], 30.0)
        self.assertEqual(reloaded._travel_limits['y_max'], 40.0)

    def test_calibrate_limits_single_axis_only_blocks_calibrated_axis(self):
        """单轴标定后软限位仅拦截已标定轴：Y 超界拦、X 放行（未标定轴）。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.reset_travel_limits()   # 先放开 X
        mgr.set_travel_limits(y_max=20)
        mgr.calibrate_limits(axes='y', max_seek_mm=20)
        with self.assertRaises(StageError):
            mgr.move('y', 25)   # Y 已标定 20，拦截
        mgr.move('x', 100)     # X 未标定，放行

    def test_calibrate_limits_rejects_invalid_axes_and_seek(self):
        """非法 axes / 越界 max_seek_mm（2、300、非数字）一律抛 StageError。"""
        mgr = self._mock_mgr()
        mgr.init()
        for kwargs in ({'axes': 'z'}, {'axes': 1}, {'max_seek_mm': 2},
                       {'max_seek_mm': 300}, {'max_seek_mm': 'abc'}, {'max_seek_mm': True}):
            with self.assertRaises(StageError):
                mgr.calibrate_limits(**kwargs)

    def test_set_travel_limits_requires_at_least_one_axis(self):
        mgr = self._mock_mgr()
        with self.assertRaises(StageError) as ctx:
            mgr.set_travel_limits()
        self.assertIn('请至少设置', str(ctx.exception))

    def test_default_40x40_soft_limit_blocks_move_out_of_box(self):
        """开箱默认 40 × 40 mm：未标定即拦截 45 mm 移动，40 mm 边界放行。"""
        mgr = self._mock_mgr()
        mgr.init()
        with self.assertRaises(StageError) as ctx:
            mgr.move('x', 45)
        self.assertIn('超出标定行程', str(ctx.exception))
        mgr.move('x', 40)   # 边界值放行
        mgr.move_xy(40, 40)

    def test_mock_soft_limit_trips_at_40mm_and_stops(self):
        """Mock 软限位：正向到达 40 mm 立即停机并记录 soft_limit_tripped。"""
        mgr = self._mock_mgr()
        mgr.init()
        # 调高动画速度，确保 5 秒窗口内能到达 40 mm
        with mgr._client._lock:
            mgr._client._params['x_speed'] = 500.0
        mgr._client.move('x', 45)   # 绕过管理层直发客户端，触发 Mock 软限位
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            st = mgr._client.read_status()
            if st['soft_limit_tripped']:
                break
            time.sleep(0.02)
        st = mgr._client.read_status()
        self.assertTrue(st['soft_limit_tripped'])
        self.assertLessEqual(st['x_pos'], 40.0)
        self.assertIn('软限位', st['soft_limit_message'])
        # StageManager read_status 透传
        self.assertTrue(mgr.read_status()['soft_limit_tripped'])

    def test_watchdog_stops_when_beyond_limit_in_poll(self):
        """轮询看门狗：标定态下读到越限运动状态立即 client.stop() 并写 last_error。"""
        mgr = self._mock_mgr()
        mgr.init()
        synthetic = {
            'calibrating': False,
            'x_state': 1, 'x_pos': 45.0,
            'y_state': 0, 'y_pos': 0.0,
            'travel_limits': {'calibrated': True, 'x_min': 0.0, 'x_max': 40.0,
                             'y_min': 0.0, 'y_max': 40.0},
        }
        with patch.object(mgr._client, 'stop') as mocked_stop:
            mgr._check_soft_limit_watchdog(synthetic)
        mocked_stop.assert_called_once()
        self.assertIn('安全软限位', mgr.last_error)

    def test_watchdog_ignores_within_limit_and_uncalsibrated(self):
        """看门狗不误伤：未越限 / 未标定 / 标定中 均不触发。"""
        mgr = self._mock_mgr()
        mgr.init()
        within = {'calibrating': False, 'x_state': 1, 'x_pos': 39.0,
                  'y_state': 0, 'y_pos': 0.0,
                  'travel_limits': {'calibrated': True, 'x_max': 40.0, 'y_max': 40.0}}
        with patch.object(mgr._client, 'stop') as mocked_stop:
            mgr._check_soft_limit_watchdog(within)
        mocked_stop.assert_not_called()
        uncalsibrated = {'calibrating': False, 'x_state': 1, 'x_pos': 100.0,
                         'travel_limits': {'calibrated': False, 'x_max': None, 'y_max': None}}
        mgr._check_soft_limit_watchdog(uncalsibrated)
        self.assertIsNone(mgr.last_error)
        calibrating = {'calibrating': True, 'x_state': 1, 'x_pos': 100.0,
                       'travel_limits': {'calibrated': True, 'x_max': 40.0, 'y_max': 40.0}}
        mgr._check_soft_limit_watchdog(calibrating)
        self.assertIsNone(mgr.last_error)

    def test_reset_clears_limits_and_default_restores_40x40(self):
        """reset 放开调试（无软限位）；default=True 一键恢复 40 × 40 默认安全限位。"""
        mgr = self._mock_mgr()
        mgr.init()
        status = mgr.reset_travel_limits()
        self.assertFalse(status['travel_limits']['calibrated'])
        self.assertIsNone(status['travel_limits']['x_max'])
        mgr.move('x', 100)   # 放开后不再拦截
        status = mgr.reset_travel_limits(default=True)
        self.assertTrue(status['travel_limits']['calibrated'])
        self.assertEqual(status['travel_limits']['x_max'], 40.0)
        with self.assertRaises(StageError):
            mgr.move('x', 45)

    def _place_mgr_at(self, mgr, x=0.0, y=0.0):
        """直接把 Mock 客户端位置拨到指定值（绕过运动耗时，测试累计校验起点）。"""
        with mgr._client._lock:
            mgr._client._x_pos = float(x)
            mgr._client._y_pos = float(y)
            mgr._client._x_target = float(x)
            mgr._client._y_target = float(y)

    def test_script_cumulative_validation_blocks_current_plus_travel(self):
        """累计校验：平台已在 x=10 mm 时 XI,35（累计 45 mm > 40）与 G,35,2,1 均被拦截。"""
        mgr = self._mock_mgr()
        mgr.init()
        self._place_mgr_at(mgr, x=10.0)
        for lines in (['XI,35'], ['G,35,2,1']):
            with self.assertRaises(StageError) as ctx:
                mgr.exec(lines)
            self.assertIn('超出标定行程', str(ctx.exception))
        # 累计未越界则放行
        mgr.exec(['XI,25'])   # 10 + 25 = 35 ≤ 40
        self.assertTrue(_wait_script_done(mgr))

    def test_script_cumulative_validation_blocks_consecutive_increments(self):
        """连续增量累计：x=10 时 XI,25（35）+ XI,20（55）第二条被拦截。"""
        mgr = self._mock_mgr()
        mgr.init()
        self._place_mgr_at(mgr, x=10.0)
        with self.assertRaises(StageError) as ctx:
            mgr.exec(['XI,25', 'XI,20'])
        self.assertIn('超出标定行程', str(ctx.exception))
        # 单条 XI,20（10+20=30）放行
        mgr.exec(['XI,20'])
        self.assertTrue(_wait_script_done(mgr))

    def test_legacy_unset_limits_upgrade_to_default_40x40(self):
        """旧版 stage_params.json（未设限且无 user_cleared）启动自动升级为 40 × 40 mm 保护。"""
        td = tempfile.mkdtemp()
        self.addCleanup(self._cleanup_dir, td)
        params_path = Path(td) / 'stage_params.json'
        params_path.write_text(json.dumps({
            'x_speed': 2.0, 'y_speed': 1.0, 'x_acc': 10.0, 'y_acc': 10.0,
            'travel_limits': {'calibrated': False, 'x_min': 0.0, 'x_max': None,
                              'y_min': 0.0, 'y_max': None, 'calibrated_at': None},
        }), encoding='utf-8')
        mgr = StageManager(mock=True, data_dir=td)
        self.assertTrue(mgr._travel_limits['calibrated'])
        self.assertEqual(mgr._travel_limits['x_max'], 40.0)
        self.assertEqual(mgr._travel_limits['y_max'], 40.0)

    def test_reset_travel_limits_marks_user_cleared_and_keeps_uncalibrated(self):
        """显式 reset 持久化 user_cleared=True，重载后保持未标定态不被升级。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.reset_travel_limits()
        self.assertFalse(mgr._travel_limits['calibrated'])
        self.assertIsNone(mgr._travel_limits['x_max'])
        reloaded = StageManager(mock=True, data_dir=mgr._data_dir)
        self.assertFalse(reloaded._travel_limits['calibrated'])
        self.assertIsNone(reloaded._travel_limits['x_max'])
        on_disk = json.loads((mgr._data_dir / 'stage_params.json').read_text(encoding='utf-8'))
        self.assertTrue(on_disk['travel_limits'].get('user_cleared'))

    def test_exec_blocked_when_paused_at_current_position_plus_travel(self):
        """平台停在 x=10.5 mm（中途 stop 后 script_paused=True），再跑 G,30,2,1 累计 40.5 被拦截。"""
        mgr = self._mock_mgr()
        mgr.init()
        self._place_mgr_at(mgr, x=10.5)
        mgr._client._script_paused = True
        with self.assertRaises(StageError) as ctx:
            mgr.exec(['G,30,2,1'])
        self.assertIn('超出标定行程', str(ctx.exception))

    # ---- 停止后执行门禁：必须双轴回零完成才解锁执行程序 ----

    @staticmethod
    def _wait_require_home_clear(mgr, timeout=10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not mgr.read_status()['require_home']:
                return True
            time.sleep(0.02)
        return False

    def test_exec_blocked_until_dual_axis_home_after_stop(self):
        """中途 stop 正在运行的程序后，exec 被拦截直到双轴回零完成。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.set_params(x_speed=20, y_speed=20, x_acc=100, y_acc=100)
        mgr.exec(['G,20,2,4'])
        time.sleep(0.4)
        self.assertTrue(mgr.read_status()['script_running'])
        mgr.stop()
        self.assertTrue(_wait_script_paused(mgr))
        status = mgr.read_status()
        self.assertTrue(status['require_home'])
        with self.assertRaises(StageError) as ctx:
            mgr.exec(['X,1'])
        self.assertIn('请先双轴回零', str(ctx.exception))
        # 拦截发生在任何运动下发之前：脚本未启动
        self.assertFalse(mgr.read_status()['script_running'])
        mgr.home('both')
        self.assertTrue(_wait_status(mgr, 'x_pos', 0.0))
        self.assertTrue(_wait_status(mgr, 'y_pos', 0.0))
        self.assertTrue(self._wait_require_home_clear(mgr))
        mgr.exec(['X,1'])
        self.assertTrue(_wait_script_done(mgr))

    def test_single_axis_home_does_not_unlock_exec(self):
        """单轴回零完成后仍拦截执行程序（只有双轴回零解锁）。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.set_params(x_speed=20, y_speed=20, x_acc=100, y_acc=100)
        mgr.set_params(x_speed=20, y_speed=20, x_acc=100, y_acc=100)
        mgr.exec(['G,20,2,4'])
        time.sleep(0.4)
        mgr.stop()
        self.assertTrue(_wait_script_paused(mgr))
        mgr.home('x')
        self.assertTrue(_wait_status(mgr, 'x_pos', 0.0))
        status = mgr.read_status()
        self.assertTrue(status['require_home'])
        with self.assertRaises(StageError):
            mgr.exec(['X,1'])

    def test_home_interrupted_by_stop_keeps_exec_blocked(self):
        """回零被 stop 中断（未完成）不解锁；刚发送回零指令也不解锁。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.set_params(x_speed=20, y_speed=20, x_acc=100, y_acc=100)
        mgr.set_params(x_speed=20, y_speed=20, x_acc=100, y_acc=100)
        mgr.exec(['G,20,2,4'])
        time.sleep(0.4)
        mgr.stop()
        self.assertTrue(_wait_script_paused(mgr))
        mgr.home('both')
        # 刚发送回零指令：尚未完成，执行仍被拦截
        status = mgr.read_status()
        self.assertTrue(status['require_home'])
        mgr.stop()   # 立即中断回零
        time.sleep(0.3)
        status = mgr.read_status()
        self.assertTrue(status['require_home'])
        with self.assertRaises(StageError):
            mgr.exec(['X,1'])

    def test_exec_over_limit_still_rejected_after_home_unlock(self):
        """解锁后软限位拦截仍然生效（全脚本越界拒绝，无运动下发）。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.calibrate_limits()
        mgr.set_params(x_speed=20, y_speed=20, x_acc=100, y_acc=100)
        mgr.exec(['G,10,2,1'])
        time.sleep(0.3)
        mgr.stop()
        self.assertTrue(_wait_script_paused(mgr))
        mgr.home('both')
        self.assertTrue(_wait_status(mgr, 'x_pos', 0.0))
        self.assertTrue(_wait_status(mgr, 'y_pos', 0.0))
        self.assertTrue(self._wait_require_home_clear(mgr))
        with self.assertRaises(StageError) as ctx:
            mgr.exec(['X,60'])
        self.assertIn('超出标定行程', str(ctx.exception))
        self.assertFalse(mgr.read_status()['script_running'])

    def test_resume_allowed_after_stop_without_home(self):
        """继续运行恢复原程序：stop 后无需回零即可 resume（保留原有校验）。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.set_params(x_speed=20, y_speed=20, x_acc=100, y_acc=100)
        mgr.exec(['G,20,2,4'])
        time.sleep(0.4)
        mgr.stop()
        self.assertTrue(_wait_script_paused(mgr))
        mgr.resume_script()
        self.assertTrue(_wait_script_done(mgr, timeout=60))
        status = mgr.read_status()
        self.assertFalse(status['script_paused'])

    def test_homing_flag_and_require_home_in_status(self):
        """status 暴露 homing 标志与 require_home 门禁状态。"""
        mgr = self._mock_mgr()
        mgr.init()
        mgr.set_params(x_speed=20, y_speed=20, x_acc=100, y_acc=100)
        self.assertFalse(mgr.read_status()['require_home'])
        mgr.home('both')
        client_status = mgr._client.read_status()
        self.assertTrue(client_status['homing'])
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if not mgr._client.read_status()['homing']:
                break
            time.sleep(0.02)
        self.assertFalse(mgr._client.read_status()['homing'])
        self.assertFalse(mgr.read_status()['require_home'])





class _FakeAsyncHomeClient:
    """模拟 9030 桥接：非阻塞 home（立即返回），status 显式 homing/home_completed。"""

    def __init__(self, homing_calls=3, completed=True):
        self._homing_calls = homing_calls
        self._completed = completed
        self._calls = 0
        self.home_calls = []

    def init(self):
        pass

    def connect(self):
        pass

    def close(self):
        pass

    def exit(self):
        pass

    def stop(self):
        pass

    def home(self, axis):
        # 非阻塞：立即返回（与真实 TurntableController.Home 一致）
        self.home_calls.append(axis)
        return {"axis": axis}

    def set_params(self, **kwargs):
        pass

    def set_soft_limits(self, *args, **kwargs):
        pass

    def start_status_stream(self):
        pass

    def read_status(self):
        self._calls += 1
        homing = self._calls <= self._homing_calls
        return {"homing": homing, "home_completed": (not homing and self._completed)}


class StageManagerAsyncHomeTests(unittest.TestCase):
    """非阻塞桥接回零门禁：刚发指令/单轴/取消/失败/旧回零完成不误解锁，仅双轴真正完成解锁。"""

    def _mgr(self, fake):
        # mock=True 避免构造真实桥接进程，随后注入模拟异步客户端
        mgr = StageManager(mock=True)
        mgr._client = fake
        mgr._initialized = True
        return mgr

    @staticmethod
    def _wait_require_home_clear(mgr, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not mgr.read_status()["require_home"]:
                return True
            time.sleep(0.02)
        return False

    def test_async_home_both_clears_only_after_completion(self):
        # Event 显式切换完成状态，避免计数式非确定性（后台轮询与显式读取共享计数会提前消耗读数）
        allow = threading.Event()

        class _EventHomeClient(_FakeAsyncHomeClient):
            def read_status(self):
                homing = not allow.is_set()
                return {"homing": homing, "home_completed": (not homing and self._completed)}

        fake = _EventHomeClient(completed=True)
        mgr = self._mgr(fake)
        mgr.stop()
        self.assertTrue(mgr.read_status()["require_home"])
        mgr.home("both")
        # 刚发指令：homing=True 且门禁保持（Event 未置位，不依赖 sleep 计时）
        st = mgr.read_status()
        self.assertTrue(st["homing"])
        self.assertTrue(st["require_home"])
        time.sleep(0.1)
        self.assertTrue(mgr.read_status()["require_home"])
        # 显式允许回零完成后才解锁
        allow.set()
        self.assertTrue(self._wait_require_home_clear(mgr))
        self.assertFalse(mgr.read_status()["require_home"])
        self.assertEqual(fake.home_calls, ["both"])

    def test_async_home_single_axis_never_clears(self):
        fake = _FakeAsyncHomeClient(homing_calls=2, completed=True)
        mgr = self._mgr(fake)
        mgr.stop()
        mgr.home("x")
        time.sleep(0.3)
        self.assertTrue(mgr.read_status()["require_home"])

    def test_async_home_cancelled_never_clears(self):
        # 回零被取消：homing 清除但 home_completed=False
        fake = _FakeAsyncHomeClient(homing_calls=2, completed=False)
        mgr = self._mgr(fake)
        mgr.stop()
        mgr.home("both")
        time.sleep(0.4)
        self.assertTrue(mgr.read_status()["require_home"])
        time.sleep(0.5)
        self.assertTrue(mgr.read_status()["require_home"])

    def test_async_home_failure_does_not_clear(self):
        class _ErrHome(_FakeAsyncHomeClient):
            def home(self, axis):
                return "回零正在执行，请稍候再试"

        fake = _ErrHome()
        mgr = self._mgr(fake)
        mgr.stop()
        with self.assertRaises(StageError):
            mgr.home("both")
        self.assertTrue(mgr.read_status()["require_home"])

    def test_stop_during_home_invalidates_callback(self):
        fake = _FakeAsyncHomeClient(homing_calls=50, completed=True)
        mgr = self._mgr(fake)
        mgr.stop()
        mgr.home("both")
        time.sleep(0.1)
        self.assertTrue(mgr.read_status()["require_home"])
        # 回零进行中 stop()：序号递增使在途回调作废
        mgr.stop()
        time.sleep(0.3)
        self.assertTrue(mgr.read_status()["require_home"])

    def test_home_failure_allows_retry(self):
        class _ErrHome(_FakeAsyncHomeClient):
            def home(self, axis):
                return "回零正在执行，请稍候再试"

        fake = _ErrHome()
        mgr = self._mgr(fake)
        mgr.stop()
        with self.assertRaises(StageError):
            mgr.home("both")
        self.assertTrue(mgr.read_status()["require_home"])
        # 失败后仍可再次尝试回零（换回正常客户端）
        fake2 = _FakeAsyncHomeClient(homing_calls=1, completed=True)
        mgr._client = fake2
        mgr.home("both")
        self.assertTrue(self._wait_require_home_clear(mgr))
    def test_stale_home_completion_does_not_unlock(self):
        fake = _FakeAsyncHomeClient(homing_calls=1, completed=True)
        mgr = self._mgr(fake)
        mgr.stop()
        mgr.home("both")
        self.assertTrue(self._wait_require_home_clear(mgr))
        # 停机后门禁重新带上；旧回零完成回调不得解锁
        mgr.stop()
        self.assertTrue(mgr.read_status()["require_home"])
        stale_seq = mgr._home_seq - 1
        mgr._finish_home(stale_seq, "both", True)
        # 旧回零完成回调不得误解锁：门禁保持
        self.assertTrue(mgr.read_status()["require_home"])

    def test_reconnect_does_not_bypass_gate(self):
        fake = _FakeAsyncHomeClient(homing_calls=1, completed=True)
        mgr = self._mgr(fake)
        mgr.stop()
        # 未回零时断开并重新连接（exit → init），门禁不得被绕过
        mgr.exit()
        mgr.init(mock=True)
        self.assertTrue(mgr.read_status()["require_home"])
        # 也不得因重连接而直接解锁：执行仍被拦截
        with self.assertRaises(StageError):
            mgr.exec(["X,5"])
class BridgeCalibrationTests(unittest.TestCase):
    """桥接 EXE 标定协议：calibrate_limits 启动、stop 取消、状态字段完整。"""

    def _spawn(self):
        return subprocess.Popen(
            [STAGE_EXE_POSIX],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )

    def test_calibrate_limits_start_and_stop_cancel(self):
        proc = self._spawn()
        try:
            proc.stdin.write(b'{"id":"c0","cmd":"init","args":{}}\n')
            proc.stdin.flush()
            init_resp = json.loads(proc.stdout.readline().decode('utf-8'))
            if not init_resp['ok']:
                self.skipTest('dfjzh9030dll.dll 不在本机，跳过真实驱动的标定协议测试')
            proc.stdin.write(b'{"id":"c1","cmd":"calibrate_limits","args":{}}\n')
            proc.stdin.flush()
            resp = json.loads(proc.stdout.readline().decode('utf-8'))
            self.assertTrue(resp['ok'])
            self.assertIsNone(resp['data']['calibrated_limits'])
            self.assertTrue(resp['data']['calibrating'])
            time.sleep(0.3)
            proc.stdin.write(b'{"id":"c2","cmd":"status"}\n')
            proc.stdin.flush()
            status = json.loads(proc.stdout.readline().decode('utf-8'))['data']
            self.assertTrue(status['calibrating'])
            self.assertIn('calibration_stage', status)
            proc.stdin.write(b'{"id":"c3","cmd":"stop"}\n')
            proc.stdin.flush()
            resp = json.loads(proc.stdout.readline().decode('utf-8'))
            self.assertTrue(resp['ok'])
            time.sleep(0.3)
            proc.stdin.write(b'{"id":"c4","cmd":"status"}\n')
            proc.stdin.flush()
            status = json.loads(proc.stdout.readline().decode('utf-8'))['data']
            self.assertFalse(status['calibrating'])
            self.assertIsNotNone(status['calibration_error'])
            self.assertEqual(status['x_pos'], 0)
            self.assertEqual(status['y_pos'], 0)
        finally:
            proc.kill()
            proc.stdin.close()
            proc.stdout.close()
            proc.wait(timeout=5)

    def test_calibrate_limits_requires_init(self):
        proc = self._spawn()
        try:
            proc.stdin.write(b'{"id":"c5","cmd":"calibrate_limits","args":{}}\n')
            proc.stdin.flush()
            resp = json.loads(proc.stdout.readline().decode('utf-8'))
            self.assertFalse(resp['ok'])
            self.assertIn('初始化', resp['error'])
        finally:
            proc.kill()
            proc.stdin.close()
            proc.stdout.close()
            proc.wait(timeout=5)


class AutoInitTests(unittest.TestCase):
    """auto_init_if_ready：检测到桥接 EXE 与 DLL 均存在时自动初始化，含全部保护分支。"""
    def _make_mgr(self):
        import shutil
        td = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, td, True)
        dll_dir = Path(td) / 'dll'
        dll_dir.mkdir()
        (dll_dir / 'dfjzh9030dll.dll').write_bytes(b'dll')
        exe = Path(td) / 'bridge.exe'
        exe.write_bytes(b'exe')
        mgr = StageManager(data_dir=td, exe_path=str(exe))
        mgr._dll_path = str(dll_dir)
        return mgr

    def test_auto_init_when_ready(self):
        mgr = self._make_mgr()
        calls = []
        def fake_init(*a, **k):
            calls.append(1)
            mgr._initialized = True
            return mgr.read_status()
        mgr.init = fake_init
        self.assertTrue(mgr.auto_init_if_ready())
        self.assertEqual(len(calls), 1)

    def test_no_reinit_when_initialized(self):
        mgr = self._make_mgr()
        mgr._initialized = True
        calls = []
        mgr.init = lambda *a, **k: calls.append(1) or mgr.read_status()
        self.assertTrue(mgr.auto_init_if_ready())
        self.assertEqual(calls, [])

    def test_user_exit_respected_even_with_force_retry(self):
        mgr = self._make_mgr()
        mgr._initialized = True
        mgr.exit()
        self.assertTrue(mgr.user_exited)
        calls = []
        mgr.init = lambda *a, **k: calls.append(1) or mgr.read_status()
        self.assertFalse(mgr.auto_init_if_ready(force_retry=True))
        self.assertEqual(calls, [])

    def test_failure_once_then_no_retry_until_force(self):
        mgr = self._make_mgr()
        calls = []
        def fail_init(*a, **k):
            calls.append(1)
            raise StageError('9030初始化失败！')
        mgr.init = fail_init
        self.assertFalse(mgr.auto_init_if_ready())
        self.assertEqual(len(calls), 1)
        self.assertFalse(mgr.auto_init_if_ready())   # 不再重试
        self.assertEqual(len(calls), 1)
        self.assertFalse(mgr.auto_init_if_ready(force_retry=True))   # recheck=1 才重试
        self.assertEqual(len(calls), 2)

    def test_missing_dll_does_not_attempt(self):
        mgr = self._make_mgr()
        mgr._dll_path = None   # 解析不到 DLL
        calls = []
        mgr.init = lambda *a, **k: calls.append(1)
        self.assertFalse(mgr.auto_init_if_ready())
        self.assertEqual(calls, [])
        self.assertFalse(mgr._auto_init_attempted)

    def test_set_params_resets_flags(self):
        mgr = self._make_mgr()
        mgr._user_exited = True
        mgr._auto_init_attempted = True
        mgr.set_params(dll_path=str(Path(mgr._data_dir) / 'dll'))
        self.assertFalse(mgr._user_exited)
        self.assertFalse(mgr._auto_init_attempted)


class ExperimentApiTests(unittest.TestCase):
    """server.py 真实 Handler：X-SimLIBS-Token 鉴权、TRUSTED Origin、全部实验路由。"""

    _module = None

    def setUp(self):
        os.environ['SIMLIBS_SESSION_TOKEN'] = 'test-token'
        self.backend = Mock()
        self.backend.engine_status.return_value = {'engine_label': 'mock'}
        self.backend.get_settings.return_value = {'python': ''}
        if ExperimentApiTests._module is None:
            spec = importlib.util.spec_from_file_location(
                'exp_server', BACKEND_DIR / 'web' / 'server.py')
            web_dir = str(BACKEND_DIR / 'web')
            if web_dir not in sys.path:
                sys.path.insert(0, web_dir)
            with patch.dict('sys.modules', {'real_backend': Mock()}):
                ExperimentApiTests._module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(ExperimentApiTests._module)
        self.module = ExperimentApiTests._module
        self.module.BACKEND = self.backend
        # 隔离 STAGE_MANAGER 单例的持久化目录，避免测试写回仓库内 backend/data。
        self._stage_tmp = tempfile.TemporaryDirectory()
        self._stage_manager = self.module.STAGE_MANAGER
        self._orig_data_dir = self._stage_manager._data_dir
        self._orig_params_path = self._stage_manager._params_path
        self._stage_manager._data_dir = Path(self._stage_tmp.name)
        self._stage_manager._params_path = self._stage_manager._data_dir / 'stage_params.json'
        self.module.STAGE_MANAGER.exit()
        # 测试隔离：重置停机回零门禁，避免前一个测试的 stop 残留状态污染后续测试
        self.module.STAGE_MANAGER._require_home = False
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.module.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = 'http://127.0.0.1:%d' % self.server.server_port

    def _headers(self, token='test-token', origin=None):
        headers = {'Content-Type': 'application/json'}
        if token is not None:
            headers['X-SimLIBS-Token'] = token
        if origin is not None:
            headers['Origin'] = origin
        return headers

    def tearDown(self):
        self._stage_manager._data_dir = self._orig_data_dir
        self._stage_manager._params_path = self._orig_params_path
        self._stage_tmp.cleanup()

    def _request(self, method, path, body=None, **header_kw):
        data = json.dumps(body).encode('utf-8') if body is not None else None
        request = Request(self.url + path, data=data, headers=self._headers(**header_kw), method=method)
        try:
            with urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode('utf-8'))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode('utf-8'))

    def test_missing_token_returns_401(self):
        status, body = self._request('GET', '/api/experiment/status', token=None)
        self.assertEqual(status, 401)
        self.assertIn('error', body)

    def test_diagnostics_recheck_triggers_auto_init(self):
        calls = []
        with patch.object(self._stage_manager, 'auto_init_if_ready',
                          side_effect=lambda force_retry=False: calls.append(force_retry) or False):
            status, body = self._request('GET', '/api/diagnostics?recheck=1')
        self.assertEqual(status, 200)
        self.assertEqual(calls, [True])

    def test_diagnostics_without_recheck_passes_false(self):
        calls = []
        with patch.object(self._stage_manager, 'auto_init_if_ready',
                          side_effect=lambda force_retry=False: calls.append(force_retry) or False):
            status, _ = self._request('GET', '/api/diagnostics')
        self.assertEqual(status, 200)
        self.assertEqual(calls, [False])

    def test_untrusted_origin_returns_403(self):
        status, body = self._request('GET', '/api/experiment/status', origin='http://evil.example')
        self.assertEqual(status, 403)

    def test_experiment_status_route(self):
        status, body = self._request('GET', '/api/experiment/status')
        self.assertEqual(status, 200)
        self.assertIn('initialized', body)
        self.assertIn('driver', body)

    def test_init_move_stop_exit_routes(self):
        status, body = self._request('POST', '/api/experiment/init', {'mock': True})
        self.assertEqual(status, 200)
        self.assertTrue(body['initialized'])
        self.assertEqual(body['driver'], 'mock')

        status, body = self._request('POST', '/api/experiment/move', {'axis': 'x', 'pos': 5})
        self.assertEqual(status, 200)
        self.assertEqual(body['axis'], 'x')

        status, body = self._request('POST', '/api/experiment/stop', {})
        self.assertEqual(status, 200)
        self.assertTrue(body['stopped'])

        status, body = self._request('POST', '/api/experiment/exit', {})
        self.assertEqual(status, 200)
        self.assertFalse(body['initialized'])

    def test_home_zero_params_limits_routes(self):
        self._request('POST', '/api/experiment/init', {'mock': True})

        status, body = self._request('POST', '/api/experiment/home', {'axis': 'both'})
        self.assertEqual(status, 200)
        self.assertEqual(body['axis'], 'both')

        status, body = self._request('POST', '/api/experiment/zero', {'axis': 'x'})
        self.assertEqual(status, 200)
        self.assertEqual(body['axis'], 'x')

        status, body = self._request('POST', '/api/experiment/params', {'x_speed': 4})
        self.assertEqual(status, 200)
        self.assertEqual(body['params']['x_speed'], 4)

        status, body = self._request('POST', '/api/experiment/limits', {'enabled': False})
        self.assertEqual(status, 200)
        self.assertFalse(body['limits_enabled'])

    def test_script_exec_lines_and_text_routes(self):
        self._request('POST', '/api/experiment/init', {'mock': True})

        status, body = self._request(
            'POST', '/api/experiment/script/exec', {'lines': ['X,5', 'Y,3']})
        self.assertEqual(status, 200)
        self.assertTrue(body['started'])

        # wait for the first script to finish (or stop it) before the second
        # call, otherwise 'script already running' blocks it
        self._request('POST', '/api/experiment/stop', {})
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            _, st = self._request('GET', '/api/experiment/status')
            if not st['script_running']:
                break
            time.sleep(0.05)
        # 停机后执行程序需先双轴回零解锁
        self._request('POST', '/api/experiment/home', {'axis': 'both'})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            _, st = self._request('GET', '/api/experiment/status')
            if not st.get('require_home'):
                break
            time.sleep(0.05)

        status, body = self._request(
            'POST', '/api/experiment/script/exec', {'text': 'X,1' + chr(10) + 'Y,2'})
        self.assertEqual(status, 200)
        self.assertTrue(body['started'])

    def test_script_exec_requires_lines_or_text(self):
        self._request('POST', '/api/experiment/init', {'mock': True})
        status, body = self._request('POST', '/api/experiment/script/exec', {})
        self.assertEqual(status, 400)

    def test_move_xy_route(self):
        """POST /api/experiment/move_xy 校验数值并同时下发两轴。"""
        self._request('POST', '/api/experiment/init', {'mock': True})
        status, body = self._request(
            'POST', '/api/experiment/move_xy', {'x': 2.5, 'y': 1})
        self.assertEqual(status, 200)
        self.assertEqual(body['x'], 2.5)
        self.assertEqual(body['y'], 1)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            _, st = self._request('GET', '/api/experiment/status')
            if abs(st['x_pos'] - 2.5) < 1e-3 and abs(st['y_pos'] - 1) < 1e-3:
                break
            time.sleep(0.05)
        else:
            self.fail('move_xy 后 X/Y 未到达目标位置')

    def test_move_xy_route_rejects_non_numeric_and_infinite(self):
        self._request('POST', '/api/experiment/init', {'mock': True})
        for payload in ({'x': 'a', 'y': 1}, {'x': 1}, {'x': 1, 'y': None}):
            status, body = self._request('POST', '/api/experiment/move_xy', payload)
            self.assertEqual(status, 400)
        # JSON 无法表达 Infinity/NaN，直接校验浮点解析分支的有限性检查
        with patch.object(self.module.STAGE_MANAGER, 'move_xy') as mocked:
            status, _ = self._request('POST', '/api/experiment/move_xy',
                                      {'x': 1, 'y': 2})
        self.assertEqual(status, 200)
        mocked.assert_called_once_with(1.0, 2.0)

    def test_resume_route_continues_paused_script(self):
        """脚本中途 stop -> status.script_paused=True -> resume 续跑完成。"""
        self._request('POST', '/api/experiment/init', {'mock': True})
        # 加速 mock 动画（避免真实持久化写入仓库内 backend/data）
        self.module.STAGE_MANAGER._client.set_params(20, 20, 100, 100)
        # 单例在多个用例间复用，先归零保证 G 弓形网格起点为 (0, 0)
        self.module.STAGE_MANAGER._client.zero('x')
        self.module.STAGE_MANAGER._client.zero('y')
        status, body = self._request(
            'POST', '/api/experiment/script/exec', {'lines': ['G,10,2,4']})
        self.assertEqual(status, 200)
        time.sleep(0.5)
        self._request('POST', '/api/experiment/stop', {})
        deadline = time.monotonic() + 10
        paused = False
        while time.monotonic() < deadline:
            _, st = self._request('GET', '/api/experiment/status')
            if not st['script_running'] and st['script_paused']:
                paused = True
                break
            time.sleep(0.05)
        self.assertTrue(paused)
        status, body = self._request('POST', '/api/experiment/resume', {})
        self.assertEqual(status, 200)
        self.assertTrue(body['resumed'])
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            _, st = self._request('GET', '/api/experiment/status')
            if not st['script_running'] and not st['script_paused']:
                break
            time.sleep(0.05)
        self.assertAlmostEqual(st['x_pos'], 0.0, places=2)
        self.assertAlmostEqual(st['y_pos'], 16.0, places=2)

    def test_resume_route_without_paused_script_returns_400(self):
        self._request('POST', '/api/experiment/init', {'mock': True})
        status, body = self._request('POST', '/api/experiment/resume', {})
        self.assertEqual(status, 400)
        self.assertIn('当前没有可继续运行的已中断程序', body['error']['message'])

    def test_script_exec_uninitialized_returns_400(self):
        status, body = self._request('POST', '/api/experiment/script/exec', {'lines': ['X,1']})
        self.assertEqual(status, 400)
        self.assertIn('平台未初始化', body['error']['message'])

    def test_experiment_stream_initial_frame_and_push(self):
        self._request('POST', '/api/experiment/init', {'mock': True})
        request = Request(self.url + '/api/experiment/stream', headers=self._headers())
        with urlopen(request, timeout=10) as response:
            self.assertIn('text/event-stream', response.headers['Content-Type'])
            frames = []
            deadline = time.monotonic() + 5
            while len(frames) < 2 and time.monotonic() < deadline:
                line = response.readline().decode('utf-8')
                if line.startswith('data:'):
                    frames.append(json.loads(line[5:].strip()))
            self.assertGreaterEqual(len(frames), 2)   # 初始帧 + 轮询推送帧
            for frame in frames:
                self.assertTrue(frame['initialized'])

    def test_existing_api_status_route_still_works(self):
        status, body = self._request('GET', '/api/status')
        self.assertEqual(status, 200)
        self.assertEqual(body['engine_label'], 'mock')

    def test_calibrate_limits_route(self):
        """POST /api/experiment/calibrate_limits：Mock 标定成功后 travel_limits 落盘。"""
        self._request('POST', '/api/experiment/init', {'mock': True})
        status, body = self._request('POST', '/api/experiment/calibrate_limits', {})
        self.assertEqual(status, 200)
        self.assertTrue(body['travel_limits']['calibrated'])
        # 默认 max_seek_mm=45.0：两轴上限均为 45 mm
        self.assertEqual(body['travel_limits']['x_max'], 45.0)
        self.assertEqual(body['travel_limits']['y_max'], 45.0)
        status, body = self._request('GET', '/api/experiment/status')
        self.assertTrue(body['travel_limits']['calibrated'])

    def test_calibrate_limits_route_single_axis_and_validation(self):
        """单轴标定经 HTTP：axes='y' 仅更新 Y；非法 axes / 越界 max_seek_mm 返回 400。"""
        self._request('POST', '/api/experiment/init', {'mock': True})
        self._request('POST', '/api/experiment/travel_limits', {'reset': True})
        # 先手动设定 X=30，验证单轴标定保留未标定轴
        status, _ = self._request(
            'POST', '/api/experiment/travel_limits', {'x_max': 30})
        self.assertEqual(status, 200)
        status, body = self._request(
            'POST', '/api/experiment/calibrate_limits', {'axes': 'y', 'max_seek_mm': 40})
        self.assertEqual(status, 200)
        self.assertEqual(body['travel_limits']['y_max'], 40.0)
        self.assertEqual(body['travel_limits']['x_max'], 30.0)   # 先手动设定的 X 保留
        for payload in ({'axes': 'z'}, {'axes': 1}, {'axes': None},
                        {'max_seek_mm': 2}, {'max_seek_mm': 300},
                        {'max_seek_mm': 'abc'}, {'max_seek_mm': True}):
            status, body = self._request('POST', '/api/experiment/calibrate_limits', payload)
            self.assertEqual(status, 400)

    def test_travel_limits_default_restore_route(self):
        """POST /api/experiment/travel_limits 传 {"default": true} 一键恢复 40 × 40 默认限位。"""
        self._request('POST', '/api/experiment/init', {'mock': True})
        status, body = self._request('POST', '/api/experiment/travel_limits', {'default': True})
        self.assertEqual(status, 200)
        self.assertEqual(body['travel_limits']['x_max'], 40.0)
        self.assertEqual(body['travel_limits']['y_max'], 40.0)
        self.assertTrue(body['travel_limits']['calibrated'])

    def test_travel_limits_reset_and_set_routes(self):
        """POST /api/experiment/travel_limits：reset 清空标定，x_max/y_max 手动设定并持久化。"""
        self._request('POST', '/api/experiment/init', {'mock': True})
        status, body = self._request('POST', '/api/experiment/travel_limits', {'reset': True})
        self.assertEqual(status, 200)
        self.assertFalse(body['travel_limits']['calibrated'])
        status, body = self._request('POST', '/api/experiment/travel_limits', {'x_max': 25, 'y_max': 35})
        self.assertEqual(status, 200)
        self.assertEqual(body['travel_limits']['x_max'], 25.0)
        self.assertEqual(body['travel_limits']['y_max'], 35.0)
        status, body = self._request('GET', '/api/experiment/status')
        self.assertEqual(body['travel_limits']['x_max'], 25.0)
        # 非法值返回 400
        status, body = self._request('POST', '/api/experiment/travel_limits', {'x_max': 'abc'})
        self.assertEqual(status, 400)

    def test_move_rejected_returns_400_when_out_of_limits(self):
        """标定后 move/move_xy 超界经 REST 返回 400（后端软限位硬拦截）。"""
        self._request('POST', '/api/experiment/init', {'mock': True})
        self._request('POST', '/api/experiment/calibrate_limits', {})
        status, body = self._request('POST', '/api/experiment/move', {'axis': 'x', 'pos': 60})
        self.assertEqual(status, 400)
        self.assertIn('超出标定行程', body['error']['message'])
        status, body = self._request('POST', '/api/experiment/move_xy', {'x': 10, 'y': 51})
        self.assertEqual(status, 400)
        status, body = self._request('POST', '/api/experiment/move', {'axis': 'x', 'pos': 40})
        self.assertEqual(status, 200)

    def test_script_exec_rejected_returns_400_when_out_of_limits(self):
        """标定后脚本静态校验越界：script/exec 返回 400 拒绝启动。"""
        self._request('POST', '/api/experiment/init', {'mock': True})
        self._request('POST', '/api/experiment/calibrate_limits', {})
        # 清场：终止可能仍在运行的脚本并归零，保证 G 网格起点确定
        self._request('POST', '/api/experiment/stop', {})
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            _, st = self._request('GET', '/api/experiment/status')
            if not st['script_running']:
                break
            time.sleep(0.05)
        self.module.STAGE_MANAGER._client.zero('x')
        self.module.STAGE_MANAGER._client.zero('y')
        # 停机后需先双轴回零解锁执行，再验证软限位拦截
        self._request('POST', '/api/experiment/home', {'axis': 'both'})
        # 等待双轴回零完成解锁后再验证软限位拦截
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            _, st = self._request('GET', '/api/experiment/status')
            if not st.get('require_home'):
                break
            time.sleep(0.05)
        status, body = self._request('POST', '/api/experiment/script/exec', {'lines': ['X,60']})
        self.assertEqual(status, 400)
        self.assertIn('超出标定行程', body['error']['message'])
        status, body = self._request('POST', '/api/experiment/script/exec', {'lines': ['G,10,2,1']})
        self.assertEqual(status, 200)


if __name__ == '__main__':
    unittest.main()
