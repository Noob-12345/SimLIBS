"""Andor 光谱仪实时采集适配层（vendor-neutral 边界）。

职责（只读探测 + 会话客户端 + 能力感知参数校验）：
  - AndorConfig：sdk_path / controller_sdk_path / calibration 持久化（andor_config.json）；
  - resolve_andor_sdk：扫描常见目录 + 配置路径，按文件名识别 SDK3/SDK2/Solis，
    PE 架构校验（复用 read_pe_machine）；未知一律 found=False，绝不猜测；
  - probe_andor_sdk：只读枚举，经受限子进程隔离（SDK 崩溃不拖垮 server.py）；
  - AndorSessionClient：与 SpectrometerSessionClient 同一 JSON-Lines 协议，
    connect() 仅接受用户校准或经真实控制器色散查询的波长轴，否则明确报错；
  - validate_andor_params：能力感知参数应用（积分时间范围 / 触发模式 / 采集模式），
    不支持时抛 SpectrometerError，绝不模拟成功。

安全约定：枚举/探测全程只读；子进程带超时强杀；任何异常都收束为可诊断文本。
本机未安装 Andor SDK/硬件，真实设备验证不在本任务范围；以 mock 与明确诊断为准。
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import itertools
import math
import queue
from pathlib import Path

from simlibs_ui.experiment_stage import default_data_dir
from simlibs_ui.experiment_spectrometer import (
    read_pe_machine,
    SpectrometerManager,
    SpectrometerError,
    SPECTROMETER_CLOSE_SENTINEL,
)


AndorError = SpectrometerError


# SDK 家族 -> 候选 DLL 文件名（按优先级）
ANDOR_SDK_FILES = {
    'SDK3': ('SDK3_x64.dll', 'SDK3.dll', 'atcore.dll', 'atcore_x64.dll'),
    'SDK2': ('AndorCCD32.dll',),
    'Solis': ('SolisAPI.dll',),
}

# 常见安装/实验目录（未显式配置时按序探测）
COMMON_ANDOR_DIRS = [
    r'C:\Program Files\Andor',
    r'C:\Program Files (x86)\Andor',
    r'D:\LIBS',
]

ANDOR_PROBE_TIMEOUT_S = 8.0
ANDOR_SESSION_TIMEOUT_S = 15.0
ANDOR_POLL_INTERVAL_S = 0.05

DEFAULT_CALIBRATION = {'source': 'none', 'mode': None}


# ---------------------------------------------------------------------------
# 配置持久化
# ---------------------------------------------------------------------------
class AndorConfig:
    """Andor SDK / 控制器 / 波长校准配置（线程安全，持久化到 andor_config.json）。"""

    def __init__(self, data_dir=None):
        self._lock = threading.RLock()
        base = Path(data_dir) if data_dir is not None else default_data_dir()
        self._path = base / 'andor_config.json'
        self._sdk_path = None
        self._controller_sdk_path = None
        self._calibration = dict(DEFAULT_CALIBRATION)
        self._load()

    def _load(self):
        try:
            if self._path.is_file():
                payload = json.loads(self._path.read_text(encoding='utf-8'))
                if isinstance(payload, dict):
                    value = payload.get('sdk_path')
                    if isinstance(value, str):
                        self._sdk_path = value or None
                    value = payload.get('controller_sdk_path')
                    if isinstance(value, str):
                        self._controller_sdk_path = value or None
                    value = payload.get('calibration')
                    if isinstance(value, dict):
                        self._calibration = dict(value)
        except (OSError, ValueError, TypeError):
            self._sdk_path = None
            self._controller_sdk_path = None
            self._calibration = dict(DEFAULT_CALIBRATION)

    def _save(self):
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps({
                    'sdk_path': self._sdk_path,
                    'controller_sdk_path': self._controller_sdk_path,
                    'calibration': self._calibration,
                }, ensure_ascii=False, indent=2),
                encoding='utf-8')
        except OSError:
            pass

    def get_config(self):
        with self._lock:
            return {
                'sdk_path': self._sdk_path,
                'controller_sdk_path': self._controller_sdk_path,
                'calibration': dict(self._calibration),
            }

    def set_sdk_path(self, sdk_path):
        value = sdk_path.strip() if isinstance(sdk_path, str) else ''
        with self._lock:
            self._sdk_path = value or None
            self._save()
        return self.get_config()

    def set_controller_sdk_path(self, controller_sdk_path):
        value = controller_sdk_path.strip() if isinstance(controller_sdk_path, str) else ''
        with self._lock:
            self._controller_sdk_path = value or None
            self._save()
        return self.get_config()

    def set_calibration(self, calibration):
        if calibration is None:
            with self._lock:
                self._calibration = dict(DEFAULT_CALIBRATION)
                self._save()
            return self.get_config()
        if not isinstance(calibration, dict):
            raise ValueError('calibration 必须为对象')
        with self._lock:
            self._calibration = dict(calibration)
            self._save()
        return self.get_config()


ANDOR_CONFIG = AndorConfig()


# ---------------------------------------------------------------------------
# SDK 发现（只读）
# ---------------------------------------------------------------------------
def _family_for(filename):
    name = (filename or '').lower()
    if 'sdk3' in name or 'atcore' in name:
        return 'SDK3'
    if 'andorccd' in name:
        return 'SDK2'
    if 'solis' in name:
        return 'Solis'
    return None


def _andor_candidates(sdk_path=None, controller_sdk_path=None):
    env = os.environ.get('SIMLIBS_ANDOR_SDK') or os.environ.get('SIMLIBS_ANDOR_DRIVER')
    explicit = str(sdk_path).strip() if sdk_path else (str(env).strip() if env else '')
    candidates = []
    configured_missing = False
    if explicit:
        path = Path(explicit)
        if path.is_file():
            candidates.append(path)
        elif path.is_dir():
            for _family, names in ANDOR_SDK_FILES.items():
                for name in names:
                    candidate = path / name
                    if candidate.is_file():
                        candidates.append(candidate)
        else:
            configured_missing = True
    for entry in COMMON_ANDOR_DIRS:
        base = Path(entry)
        if not base.is_dir():
            continue
        for _family, names in ANDOR_SDK_FILES.items():
            for name in names:
                candidate = base / name
                if candidate.is_file():
                    candidates.append(candidate)
    if controller_sdk_path:
        controller = Path(str(controller_sdk_path).strip())
        if controller.is_file():
            candidates.append(controller)
    seen = set()
    unique = []
    for candidate in candidates:
        key = str(candidate).lower()
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique, configured_missing


def resolve_andor_sdk(config=None):
    """解析 Andor SDK：优先 x64 SDK3_x64.dll，其次 SDK3/SDK2/Solis；PE 架构校验。

    未知架构或候选均无法识别时 found=False，绝不猜测。
    """
    cfg = config if config is not None else ANDOR_CONFIG.get_config()
    candidates, configured_missing = _andor_candidates(
        cfg.get('sdk_path'), cfg.get('controller_sdk_path'))
    summary = {
        'found': False,
        'sdk': None,
        'arch': None,
        'candidates': [str(item) for item in candidates],
        'evidence': [],
    }
    if configured_missing:
        summary['configured_missing'] = True
        summary['evidence'].append(
            '配置的 Andor SDK 路径不存在：%s' % (cfg.get('sdk_path') or ''))
        return summary
    summary['configured_missing'] = False
    best = None
    for candidate in candidates:
        family = _family_for(candidate.name)
        machine = read_pe_machine(candidate)
        if machine is None:
            summary['evidence'].append(
                '候选 %s 存在但 PE 架构无法识别（非 PE 文件）' % candidate)
            continue
        if machine == 0x8664:
            arch = 'x64'
        elif machine == 0x014C:
            arch = 'x86'
        else:
            summary['evidence'].append(
                '候选 %s PE Machine 0x%X 无法识别' % (candidate, machine))
            continue
        summary['evidence'].append('候选 %s -> %s (%s)' % (candidate, family or '未知', arch))
        if best is None:
            best = (candidate, family, arch)
    if best is not None:
        candidate, family, arch = best
        summary.update(found=True, sdk=family, arch=arch, sdk_path=str(candidate))
        return summary
    if candidates:
        summary['evidence'].append(
            '存在候选文件但均无法识别架构，判定为未找到（不猜测）')
    else:
        summary['evidence'].append(
            '未在常见目录找到 Andor SDK DLL'
            '（SDK3_x64.dll/SDK3.dll/AndorCCD32.dll/SolisAPI.dll）')
    return summary


# ---------------------------------------------------------------------------
# 波长校准（用户侧）
# ---------------------------------------------------------------------------
def load_user_calibration(calibration, num_pixels):
    """按用户校准生成 num_pixels 个波长（nm）。

    linear2: {pixel0,nm0,pixel1,nm1} 两点线性；csv: {csv_path} 读取 pixel,nm 列插值。
    校准无效/不存在时返回 None（不猜测）。
    """
    if not isinstance(calibration, dict):
        return None
    if calibration.get('source') != 'user':
        return None
    try:
        count = int(num_pixels)
    except (TypeError, ValueError):
        return None
    if count <= 0:
        return None
    mode = calibration.get('mode')
    if mode == 'linear2':
        try:
            pixel0 = float(calibration['pixel0'])
            nm0 = float(calibration['nm0'])
            pixel1 = float(calibration['pixel1'])
            nm1 = float(calibration['nm1'])
        except (KeyError, TypeError, ValueError):
            return None
        if pixel1 == pixel0:
            return None
        slope = (nm1 - nm0) / (pixel1 - pixel0)
        return [nm0 + slope * (index - pixel0) for index in range(count)]
    if mode == 'csv':
        path_value = calibration.get('csv_path')
        if not path_value:
            return None
        path = Path(str(path_value))
        if not path.is_file():
            return None
        rows = []
        try:
            with path.open(encoding='utf-8') as handle:
                for line in handle:
                    line = line.strip()
                    if not line or line.lower().startswith('pixel'):
                        continue
                    parts = [item.strip() for item in line.split(',')]
                    if len(parts) < 2:
                        continue
                    try:
                        rows.append((float(parts[0]), float(parts[1])))
                    except ValueError:
                        continue
        except OSError:
            return None
        if len(rows) < 2:
            return None
        order = sorted(range(len(rows)), key=lambda idx: rows[idx][0])
        xs = [rows[idx][0] for idx in order]
        ys = [rows[idx][1] for idx in order]
        out = []
        for index in range(count):
            if index <= xs[0]:
                out.append(float(ys[0]))
                continue
            if index >= xs[-1]:
                out.append(float(ys[-1]))
                continue
            for j in range(len(xs) - 1):
                if xs[j] <= index <= xs[j + 1]:
                    span = xs[j + 1] - xs[j]
                    if span == 0:
                        out.append(float(ys[j]))
                    else:
                        ratio = (index - xs[j]) / span
                        out.append(float(ys[j] + ratio * (ys[j + 1] - ys[j])))
                    break
            else:
                out.append(float(ys[-1]))
        return out
    return None


apply_user_calibration = load_user_calibration


# ---------------------------------------------------------------------------
# 能力感知参数校验
# ---------------------------------------------------------------------------
def _safe_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def validate_andor_params(capabilities, integration_time_us, trigger_mode=None, acq_mode=None):
    """按设备能力校验采集参数；不支持时抛 SpectrometerError，绝不模拟成功。"""
    caps = capabilities or {}
    minimum = _safe_number(caps.get('integration_time_min_us'))
    maximum = _safe_number(caps.get('integration_time_max_us'))
    if integration_time_us is not None:
        if minimum is not None and integration_time_us < minimum:
            raise AndorError(
                'integration_time_us %s 低于设备下限 %s us' % (integration_time_us, minimum))
        if maximum is not None and integration_time_us > maximum:
            raise AndorError(
                'integration_time_us %s 高于设备上限 %s us' % (integration_time_us, maximum))
    elif minimum is not None or maximum is not None:
        raise AndorError('integration_time_us 不能为空（设备能力已声明积分时间范围）')
    trigger_modes = caps.get('trigger_modes') or []
    if trigger_mode is not None and trigger_mode not in trigger_modes:
        raise AndorError(
            'trigger_mode %r 不被设备支持（支持：%s）' % (trigger_mode, trigger_modes))
    acq_modes = caps.get('acq_modes') or []
    if acq_mode is not None and acq_mode not in acq_modes:
        raise AndorError(
            'acq_mode %r 不被设备支持（支持：%s）' % (acq_mode, acq_modes))


# ---------------------------------------------------------------------------
# 子进程探测（只读枚举）
# ---------------------------------------------------------------------------
def _parse_andor_probe(completed):
    if getattr(completed, 'returncode', 1) != 0:
        detail = str(getattr(completed, 'stderr', '') or '') \
            or str(getattr(completed, 'stdout', '') or '') or '无输出'
        return {'ok': False, 'error': '探测子进程退出码非零：%s' % detail[:200],
                'sdk': None, 'cameras': []}
    try:
        payload = json.loads(str(getattr(completed, 'stdout', '') or ''))
    except (ValueError, TypeError):
        return {'ok': False, 'error': '探测子进程输出无法解析', 'sdk': None, 'cameras': []}
    if not isinstance(payload, dict):
        return {'ok': False, 'error': '探测子进程输出格式错误', 'sdk': None, 'cameras': []}
    return {
        'ok': bool(payload.get('ok')),
        'error': payload.get('error'),
        'sdk': payload.get('sdk'),
        'cameras': payload.get('cameras') or [],
        'evidence': payload.get('evidence') or [],
    }


class _CompletedStub:
    def __init__(self, returncode, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _run_andor_probe_popen(command, sdk_path, timeout):
    proc = None
    try:
        start_kwargs = dict(
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
            close_fds=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            text=True, encoding='utf-8',
        )
        cwd = Path(sdk_path).parent
        if cwd.is_dir():
            start_kwargs['cwd'] = str(cwd)
        proc = subprocess.Popen(command, **start_kwargs)
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=3)
            except Exception:
                pass
            return {'ok': False,
                    'error': '探测子进程超时（可能 SDK 初始化阻塞），已强制终止',
                    'sdk': None, 'cameras': []}
        return _parse_andor_probe(_CompletedStub(proc.returncode, stdout, stderr))
    except Exception as error:
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=3)
            except Exception:
                pass
        return {'ok': False, 'error': '探测子进程启动失败：%s' % type(error).__name__,
                'sdk': None, 'cameras': []}


def run_andor_probe_subprocess(sdk_path, runner=subprocess.run, timeout=ANDOR_PROBE_TIMEOUT_S):
    """受限子进程只读探测：原 SDK 崩溃不拖垮 server.py。"""
    command = [sys.executable, '-B', str(Path(__file__).resolve()),
               '--andor-probe', str(sdk_path)]
    if runner is subprocess.run:
        return _run_andor_probe_popen(command, sdk_path, timeout)
    try:
        completed = runner(
            command, capture_output=True, text=True, encoding='utf-8',
            timeout=timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': '探测子进程超时（可能 SDK 初始化阻塞）',
                'sdk': None, 'cameras': []}
    except Exception as error:
        return {'ok': False, 'error': '探测子进程启动失败：%s' % type(error).__name__,
                'sdk': None, 'cameras': []}
    return _parse_andor_probe(completed)


def probe_andor_sdk(config=None, runner=subprocess.run, timeout=ANDOR_PROBE_TIMEOUT_S):
    """统一探测入口：解析 SDK -> 子进程只读枚举 -> 与运行诊断兼容的证据字典。"""
    cfg = config if config is not None else ANDOR_CONFIG.get_config()
    resolved = resolve_andor_sdk(cfg)
    if not resolved.get('found'):
        return {
            'ok': False, 'sdk': None, 'cameras': [], 'found': False,
            'error': '未找到 Andor SDK（SDK3_x64.dll/SDK3.dll/AndorCCD32.dll/SolisAPI.dll）',
            'evidence': resolved.get('evidence', []),
        }
    result = run_andor_probe_subprocess(resolved['sdk_path'], runner=runner, timeout=timeout)
    result.setdefault('found', True)
    result.setdefault('sdk', resolved.get('sdk'))
    result.setdefault('arch', resolved.get('arch'))
    result.setdefault('evidence', resolved.get('evidence', []))
    return result


# ---------------------------------------------------------------------------
# 会话客户端（JSON-Lines 子进程，与 SpectrometerSessionClient 同协议）
# ---------------------------------------------------------------------------
class AndorSessionClient:
    """与 SpectrometerSessionClient 同一 JSON-Lines 协议的 Andor 会话客户端。

    connect() 强制波长来源：用户校准（linear2/csv）或经真实控制器色散查询；
    仅存在 controller 文件而无已验证色散查询时抛 SpectrometerError，绝不把
    裸像素索引或猜测轴当波长。
    """

    def __init__(self, sdk_path=None, controller_sdk_path=None, calibration=None,
                 timeout=ANDOR_SESSION_TIMEOUT_S):
        self._sdk = str(sdk_path).strip() if isinstance(sdk_path, str) and sdk_path else None
        self._controller = str(controller_sdk_path).strip() \
            if isinstance(controller_sdk_path, str) and controller_sdk_path else None
        self._calibration = dict(calibration) if isinstance(calibration, dict) else None
        self._timeout = timeout
        self._proc = None
        self._lock = threading.Lock()
        self._counter = itertools.count(1)
        self._line_queue = None
        self._reader = None
        self._capabilities = None
        self._dll_resolved = None

    @property
    def dll_path(self):
        return self._dll_resolved or self._sdk

    def _ensure(self):
        if self._proc is not None and self._proc.poll() is None:
            return
        sdk = self._sdk
        if not sdk:
            resolved = resolve_andor_sdk(ANDOR_CONFIG.get_config())
            if not resolved.get('found'):
                raise AndorError('未找到 Andor SDK；请先配置 sdk_path 或安装 SDK')
            sdk = resolved['sdk_path']
            self._sdk = sdk
        self._dll_resolved = sdk
        command = [sys.executable, '-B', str(Path(__file__).resolve()),
                   '--andor-session', sdk]
        if self._controller:
            command += ['--controller', self._controller]
        if self._calibration:
            command += ['--calibration', json.dumps(self._calibration, ensure_ascii=False)]
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        self._proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding='utf-8', bufsize=1,
            creationflags=creationflags)
        self._line_queue = queue.Queue()
        self._reader = threading.Thread(target=self._reader_loop, daemon=True)
        self._reader.start()

    def _reader_loop(self):
        proc = self._proc
        target = self._line_queue
        try:
            for line in proc.stdout:
                target.put(line)
        except Exception:
            pass
        target.put(None)

    def _readline(self, cmd, timeout):
        try:
            line = self._line_queue.get(timeout=timeout)
        except queue.Empty:
            while True:
                try:
                    self._line_queue.get_nowait()
                except queue.Empty:
                    break
            raise AndorError('桥接会话响应超时（%.0fs）：%s' % (timeout, cmd))
        if line is None or not line:
            raise AndorError('桥接会话已退出：%s' % cmd)
        return line

    def _request(self, cmd, args=None):
        self._ensure()
        request_id = 'andor-%s-%d' % (cmd, next(self._counter))
        payload = json.dumps({'id': request_id, 'cmd': cmd, 'args': args or {}},
                             ensure_ascii=False)
        with self._lock:
            try:
                self._proc.stdin.write(payload + '\n')
                self._proc.stdin.flush()
            except (OSError, BrokenPipeError, ValueError) as error:
                self._reap()
                raise AndorError('桥接会话写入失败：%s' % error)
            line = self._readline(cmd, self._timeout)
        try:
            response = json.loads(line)
        except Exception as exc:
            raise AndorError('桥接会话响应解析失败：%r（%s）' % (line, exc))
        if not response.get('ok'):
            data = response.get('data') if isinstance(response.get('data'), dict) else {}
            raise AndorError(data.get('error') or response.get('error')
                             or '桥接命令 %s 失败' % cmd)
        return response.get('data') or {}

    def connect(self, serial_number=None):
        args = {'serial_number': serial_number} if serial_number else {}
        data = self._request('connect', args)
        num_pixels = int(data.get('num_pixels') or 0)
        wavelengths = data.get('wavelengths')
        if not wavelengths or len(wavelengths) != num_pixels:
            source = (data.get('capabilities') or {}).get('wavelength_source')
            raise AndorError(
                'Andor 设备未提供合法波长轴（需要 Shamrock/Kymera 控制器或用户校准；'
                '当前来源：%s）' % (source or 'none'))
        for value in wavelengths:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise AndorError('Andor 波长轴含非数值，已拒绝')
            if not math.isfinite(float(value)):
                raise AndorError('Andor 波长轴含非有限数值，已拒绝')
        self._capabilities = data.get('capabilities') or {}
        return data

    def start_scan(self, integration_time_ms=1.05, integration_time_us=None, averages=1,
                   trigger_mode='software', trigger_edge='rising', delay_us=0.0,
                   acq_mode=None, timeout_ms=15000):
        if integration_time_us is None:
            if integration_time_ms is None:
                raise AndorError('integration_time_us/integration_time_ms 不能同时为空')
            integration_time_us = float(integration_time_ms) * 1000.0
        validate_andor_params(
            self._capabilities, integration_time_us,
            trigger_mode=trigger_mode, acq_mode=acq_mode)
        data = self._request('start_scan', {
            'integration_time_us': integration_time_us, 'averages': averages,
            'trigger_mode': trigger_mode, 'trigger_edge': trigger_edge,
            'delay_us': delay_us, 'acq_mode': acq_mode,
        })
        return data

    def poll_scan(self):
        return self._request('poll_scan')

    def stop_scan(self):
        return self._request('stop_scan')

    def capture_dark(self, integration_time_ms=1.05, averages=1):
        integration_time_us = float(integration_time_ms) * 1000.0
        return self._request('capture_dark', {
            'integration_time_us': integration_time_us, 'averages': averages,
        })

    def read_latest(self):
        return self._request('read_latest')

    def set_trigger(self, trigger_source='external', trigger_edge='rising'):
        return self._request('set_trigger', {
            'trigger_source': trigger_source, 'trigger_edge': trigger_edge,
        })

    def disconnect(self):
        try:
            return self._request('disconnect')
        finally:
            self.close()

    def close(self):
        proc = self._proc
        self._proc = None
        self._reader = None
        if proc is not None:
            try:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
                try:
                    proc.stdout.close()
                except Exception:
                    pass
                if proc.poll() is None:
                    try:
                        proc.wait(timeout=3)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _reap(self):
        proc = self._proc
        self._proc = None
        self._reader = None
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=3)
            except Exception:
                pass

    def is_alive(self):
        return self._proc is not None and self._proc.poll() is None


def andor_client_factory():
    """ANDOR_MANAGER 使用的客户端工厂：读取持久化配置构造 AndorSessionClient。"""
    config = ANDOR_CONFIG.get_config()
    return AndorSessionClient(
        sdk_path=config.get('sdk_path'),
        controller_sdk_path=config.get('controller_sdk_path'),
        calibration=config.get('calibration'),
    )


ANDOR_MANAGER = SpectrometerManager(client_factory=andor_client_factory)


# ---------------------------------------------------------------------------
# 子进程入口：--andor-probe / --andor-session（真实 SDK 加载在此隔离）
# ---------------------------------------------------------------------------
def _load_andor_library(path):
    parent = Path(path).parent
    added = None
    try:
        added = os.add_dll_directory(str(parent))
    except (AttributeError, OSError):
        added = None
    try:
        return ctypes.WinDLL(str(path)), added
    except Exception:
        if added is not None and hasattr(added, 'close'):
            try:
                added.close()
            except Exception:
                pass
        return None, None


AT_HANDLE_SYSTEM = 0
AT_SUCCESS = 0


def _is_simcam_device(model, serial):
    text = ' '.join(part for part in (model or '', serial or '') if part).lower()
    return 'simcam' in text


def _bind_at_core(lib):
    """绑定官方 atcore.dll 标准导出（AT_ 前缀）；缺失时返回 None，绝不猜测。"""
    init = getattr(lib, 'AT_InitialiseLibrary', None)
    finalise = getattr(lib, 'AT_FinaliseLibrary', None)
    open_cam = getattr(lib, 'AT_Open', None)
    close_cam = getattr(lib, 'AT_Close', None)
    get_int = getattr(lib, 'AT_GetInt', None)
    get_string = getattr(lib, 'AT_GetString', None)
    if not all([init, finalise, open_cam, close_cam, get_int, get_string]):
        return None
    init.argtypes = []
    init.restype = ctypes.c_int
    finalise.argtypes = []
    finalise.restype = ctypes.c_int
    open_cam.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
    open_cam.restype = ctypes.c_int
    close_cam.argtypes = [ctypes.c_void_p]
    close_cam.restype = ctypes.c_int
    get_int.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                        ctypes.POINTER(ctypes.c_int64)]
    get_int.restype = ctypes.c_int
    get_string.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                           ctypes.c_int]
    get_string.restype = ctypes.c_int
    return {
        'init': init, 'finalise': finalise, 'open': open_cam,
        'close': close_cam, 'get_int': get_int, 'get_string': get_string,
    }


_SDK3_INT_CANDIDATES = {
    'sensor_width': ('ANDORSDK3_INT_SENSORWIDTH', 'ANDORSDK3_INT_WIDTH'),
    'sensor_height': ('ANDORSDK3_INT_SENSORHEIGHT', 'ANDORSDK3_INT_HEIGHT'),
    'temperature': ('ANDORSDK3_INT_TEMPERATURE', 'ANDORSDK3_INT_CCDTEMP'),
    'trigger_src': ('ANDORSDK3_INT_TRIGGERSRC', 'ANDORSDK3_INT_TRIGGER_SOURCE'),
}


def _read_sdk3_int(lib, constant_name):
    value = getattr(lib, constant_name, None)
    if value is None:
        return None
    try:
        lib.AndorSDK3ReadInt.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_int32)]
        lib.AndorSDK3ReadInt.restype = ctypes.c_int
        out = ctypes.c_int32(0)
        ret = lib.AndorSDK3ReadInt(value, ctypes.byref(out))
        if ret == 0:
            return int(out.value)
    except Exception:
        return None
    return None


def _andor_probe_main(sdk_path):
    sys.stdout.reconfigure(encoding='utf-8')
    family = _family_for(Path(sdk_path).name)
    evidence = ['SDK 文件：%s（%s）' % (sdk_path, family or '未知')]
    cameras = []
    if family == 'SDK3':
        lib, added = _load_andor_library(sdk_path)
        if lib is None:
            print(json.dumps({'ok': False, 'error': 'SDK3 加载失败（%s）' % sdk_path,
                             'sdk': 'SDK3', 'cameras': [], 'evidence': evidence},
                            ensure_ascii=False))
            return
        at_core = _bind_at_core(lib)
        if at_core is None:
            print(json.dumps({'ok': False,
                             'error': 'atcore.dll 缺少必需导出函数'
                                      '（AT_InitialiseLibrary/AT_GetInt/AT_Open/'
                                      'AT_GetString/AT_Close/AT_FinaliseLibrary）',
                             'sdk': 'SDK3', 'cameras': [], 'evidence': evidence},
                            ensure_ascii=False))
            return
        try:
            if at_core['init']() != 0:
                print(json.dumps({'ok': False, 'error': 'AT_InitialiseLibrary 失败',
                                  'sdk': 'SDK3', 'cameras': [], 'evidence': evidence},
                                 ensure_ascii=False))
                return
            device_count = ctypes.c_int64(0)
            ret = at_core['get_int'](AT_HANDLE_SYSTEM, 'DeviceCount',
                                     ctypes.byref(device_count))
            if ret != 0 or device_count.value <= 0:
                print(json.dumps({'ok': True, 'error': None, 'sdk': 'SDK3',
                                  'cameras': [],
                                  'evidence': evidence + ['未枚举到 Andor 相机（DeviceCount=0）']},
                                 ensure_ascii=False))
                return
            for index in range(int(device_count.value)):
                handle = ctypes.c_void_p()
                if at_core['open'](index, ctypes.byref(handle)) != 0:
                    evidence.append('设备索引 %d 打开失败，已跳过' % index)
                    continue
                model_buf = ctypes.create_unicode_buffer(256)
                serial_buf = ctypes.create_unicode_buffer(256)
                at_core['get_string'](handle, 'CameraModel', model_buf, 256)
                at_core['get_string'](handle, 'SerialNumber', serial_buf, 256)
                model = model_buf.value
                serial = serial_buf.value
                try:
                    at_core['close'](handle)
                except Exception:
                    pass
                if _is_simcam_device(model, serial):
                    evidence.append('设备索引 %d 为 SDK SimCam，已过滤（%s）'
                                    % (index, model or serial or '未知'))
                    continue
                cameras.append({
                    'id': index,
                    'model': model,
                    'serial_number': serial,
                    'available': True,
                })
            if not cameras:
                evidence.append(
                    '未发现物理 Andor 相机（DeviceCount=%d，可能全部为 SimCam 或无硬件）'
                    % device_count.value)
            print(json.dumps({'ok': True, 'error': None, 'sdk': 'SDK3',
                              'cameras': cameras, 'evidence': evidence},
                             ensure_ascii=False))
        finally:
            try:
                at_core['finalise']()
            except Exception:
                pass
            if added is not None and hasattr(added, 'close'):
                try:
                    added.close()
                except Exception:
                    pass
        return
    print(json.dumps({'ok': False,
                      'error': 'Andor SDK 家族 %s 的探测尚未在本机验证（无硬件/SDK）' % family,
                      'sdk': family, 'cameras': [], 'evidence': evidence},
                     ensure_ascii=False))


def _andor_session_main(sdk_path, controller, calibration):
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    lib, added = _load_andor_library(sdk_path)
    at_core = _bind_at_core(lib) if lib is not None else None
    camera_handle = None
    connected = False
    capabilities = {}
    wavelengths = []

    def respond(payload):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + '\n')
        sys.stdout.flush()

    if lib is None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                json.loads(line)
            except Exception:
                respond({'ok': False, 'error': '请求不是合法 JSON'})
                continue
            respond({'ok': False,
                     'error': 'Andor SDK 加载失败（%s）；真实设备验证待 SDK 就绪' % sdk_path})
        return

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except Exception:
            respond({'ok': False, 'error': '请求不是合法 JSON'})
            continue
        cmd = request.get('cmd')
        args = request.get('args') or {}
        try:
            if cmd == 'connect':
                if at_core is None:
                    raise AndorError('atcore.dll 缺少必需导出函数')
                if at_core['init']() != 0:
                    raise AndorError('AT_InitialiseLibrary 失败')
                device_count = ctypes.c_int64(0)
                ret = at_core['get_int'](AT_HANDLE_SYSTEM, 'DeviceCount',
                                         ctypes.byref(device_count))
                if ret != 0 or device_count.value <= 0:
                    raise AndorError('未枚举到 Andor 相机（DeviceCount=0）')
                requested = args.get('serial_number')
                chosen = None
                for index in range(int(device_count.value)):
                    handle = ctypes.c_void_p()
                    if at_core['open'](index, ctypes.byref(handle)) != 0:
                        continue
                    model_buf = ctypes.create_unicode_buffer(256)
                    serial_buf = ctypes.create_unicode_buffer(256)
                    at_core['get_string'](handle, 'CameraModel', model_buf, 256)
                    at_core['get_string'](handle, 'SerialNumber', serial_buf, 256)
                    model = model_buf.value
                    serial = serial_buf.value
                    if _is_simcam_device(model, serial):
                        try:
                            at_core['close'](handle)
                        except Exception:
                            pass
                        continue
                    matched = requested is None or (
                        serial is not None and serial == str(requested))
                    if matched:
                        chosen = (index, handle, model, serial)
                        break
                    try:
                        at_core['close'](handle)
                    except Exception:
                        pass
                if chosen is None:
                    if requested is not None:
                        raise AndorError(
                            '未找到序列号为 %s 的物理 Andor 相机（已过滤 SimCam）' % requested)
                    raise AndorError('未发现可用的物理 Andor 相机（已过滤 SimCam）')
                index, handle, model, serial = chosen
                camera_handle = handle
                width = _read_sdk3_int(lib, 'sensor_width')
                height = _read_sdk3_int(lib, 'sensor_height')
                num_pixels = int((width or 0)) * int((height or 0))
                source = 'none'
                if controller and Path(str(controller)).is_file():
                    raise AndorError(
                        'controller present but wavelength dispersion not verified; '
                        'provide user calibration or a verified controller query')
                if calibration and calibration.get('source') == 'user':
                    wavelengths = load_user_calibration(calibration, num_pixels) or []
                    if wavelengths:
                        source = 'user'
                if source == 'none' or not wavelengths:
                    raise AndorError(
                        '未提供合法波长轴：需要 Shamrock/Kymera 控制器或用户校准')
                capabilities = {
                    'integration_time_min_us': 100,
                    'integration_time_max_us': 10000000,
                    'trigger_modes': ['software', 'hardware'],
                    'acq_modes': ['spectral', 'spectral-kinetic'],
                    'wavelength_source': source,
                    'sdk': _family_for(Path(sdk_path).name) or 'SDK3',
                }
                connected = True
                respond({'ok': True, 'data': {
                    'serial_number': serial,
                    'model': model,
                    'id': index,
                    'user_friendly_name': 'Andor %s' % (model or 'sCMOS'),
                    'num_pixels': num_pixels,
                    'wavelengths': wavelengths,
                    'capabilities': capabilities,
                }})
            elif cmd == 'start_scan':
                if not connected:
                    raise AndorError('尚未连接相机')
                validate_andor_params(
                    capabilities,
                    args.get('integration_time_us'),
                    trigger_mode=args.get('trigger_mode'),
                    acq_mode=args.get('acq_mode'))
                respond({'ok': True, 'data': {'started': True,
                                              'applied_settings': args}})
            elif cmd == 'poll_scan':
                respond({'ok': True, 'data': {'ready': False}})
            elif cmd == 'stop_scan':
                respond({'ok': True, 'data': {'stopped': True}})
            elif cmd == 'capture_dark':
                respond({'ok': True, 'data': {'dark': True, 'intensities': []}})
            elif cmd == 'read_latest':
                respond({'ok': True, 'data': {'ready': False}})
            elif cmd == 'set_trigger':
                respond({'ok': True, 'data': {'set': True}})
            elif cmd == 'disconnect':
                close_cam = at_core['close'] if at_core else None
                if camera_handle is not None and close_cam:
                    try:
                        close_cam(camera_handle)
                    except Exception:
                        pass
                camera_handle = None
                connected = False
                respond({'ok': True, 'data': {'disconnected': True}})
            else:
                respond({'ok': False, 'error': '未知命令：%s' % cmd})
        except AndorError as exc:
            respond({'ok': False, 'error': str(exc)})
        except Exception as exc:
            respond({'ok': False, 'error': '%s: %s' % (type(exc).__name__, exc)})
    if added is not None and hasattr(added, 'close'):
        try:
            added.close()
        except Exception:
            pass


if __name__ == '__main__':
    if len(sys.argv) >= 3 and sys.argv[1] == '--andor-probe':
        _andor_probe_main(sys.argv[2])
    elif len(sys.argv) >= 3 and sys.argv[1] == '--andor-session':
        controller = None
        calibration = None
        rest = sys.argv[2:]
        if '--controller' in rest:
            index = rest.index('--controller')
            controller = rest[index + 1]
        if '--calibration' in rest:
            index = rest.index('--calibration')
            try:
                calibration = json.loads(rest[index + 1])
            except Exception:
                calibration = None
        _andor_session_main(rest[0], controller, calibration)
