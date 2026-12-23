"""Avantes AvaSpec-ULS2048CL-EVO-RS 光谱仪连接检测模块。

职责（只读）：
  - SpectrometerConfig：dll_path 配置持久化（spectrometer_config.json）；
  - read_pe_machine：PE 头位数识别（x64/x86）；
  - resolve_avantes_dll：按优先级解析 64 位 avaspecx64.dll，识别 32 位误配；
  - probe_avaspec_dll_inprocess：ctypes 只读枚举（AVS_Init → AVS_UpdateUSBDevices
    → AVS_GetList → AVS_Done，finally 必释放，绝不锁死硬件）；
  - run_avantes_probe_subprocess：受限子进程隔离探针（原生 DLL 崩溃不拖垮 server.py）；
  - probe_avantes_spectrometer：统一诊断入口，输出与运行诊断兼容的证据字典。

安全约定：枚举全程只读；子进程带超时；任何异常都被收敛为证据文本。
"""

from __future__ import annotations

import csv
import ctypes
import io
import inspect
import json
import os
import subprocess
import sys
import threading
import time
import itertools
import math
import queue
from array import array
from pathlib import Path

from simlibs_ui.experiment_stage import default_data_dir
from simlibs_ui.spectrum_avantes import encode_avs84

# PE Machine 字段
PE_MACHINE_X64 = 0x8664
PE_MACHINE_X86 = 0x014C

# 32 位 Avantes 桥接程序（avaspec.dll 无法在 64 位 Python 加载）
_DEFAULT_AVANTES_BRIDGE_EXE = Path(__file__).resolve().parents[1] / 'spectrometer_bridge' / 'SimLIBS.AvantesBridge.exe'

AVS_SERIAL_LEN = 10
USER_ID_LEN = 64


class AvsIdentityType(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ('SerialNumber', ctypes.c_char * AVS_SERIAL_LEN),
        ('UserFriendlyName', ctypes.c_char * USER_ID_LEN),
        ('Status', ctypes.c_ubyte),
    ]


# 状态码 -> (status_name, status_label, interface, available, in_use_by_other)
DEVICE_STATUS = {
    0: ('UNKNOWN', '未知状态', 'unknown', False, False),
    1: ('USB_AVAILABLE', 'USB 已连接，空闲可用', 'usb', True, False),
    2: ('USB_IN_USE_BY_APPLICATION', 'USB 已连接，本程序占用', 'usb', True, False),
    3: ('USB_IN_USE_BY_OTHER', 'USB 已连接，被其他程序占用（如 AvaSoft 8）', 'usb', False, True),
    4: ('ETH_AVAILABLE', '网口已连接，空闲可用', 'eth', True, False),
    5: ('ETH_IN_USE_BY_APPLICATION', '网口已连接，本程序占用', 'eth', True, False),
    6: ('ETH_IN_USE_BY_OTHER', '网口已连接，被其他程序占用', 'eth', False, True),
    7: ('ETH_ALREADY_IN_USE_USB', '已通过 USB 占用', 'usb', False, True),
}

# 常见安装与实验目录（未显式配置时按序探测）
COMMON_DLL_DIRS = [
    r'C:\Program Files\Avantes\AvaSoft8',
    r'C:\Program Files\Avantes\AvaSpecX64',
    r'C:\Program Files\Avantes',
    r'C:\Program Files (x86)\Avantes\AvaSoft8',
    r'C:\Program Files (x86)\Avantes',
    r'D:\LIBS\光谱仪',
    r'D:\LIBS\Avantes',
    r'D:\LIBS',
]
# 需扫描一级子目录的目录
SCAN_SUBDIRS = (r'C:\Program Files\Avantes', r'C:\Program Files (x86)\Avantes')


class SpectrometerConfig:
    """光谱仪 dll_path 配置（线程安全，持久化到 spectrometer_config.json）。"""

    def __init__(self, data_dir=None):
        self._lock = __import__('threading').RLock()
        base = Path(data_dir) if data_dir is not None else default_data_dir()
        self._path = base / 'spectrometer_config.json'
        self._dll_path = None
        self._load()

    def _load(self):
        try:
            if self._path.is_file():
                payload = json.loads(self._path.read_text(encoding='utf-8'))
                if isinstance(payload, dict):
                    value = payload.get('dll_path')
                    if isinstance(value, str):
                        self._dll_path = value or None
        except (OSError, ValueError, TypeError):
            self._dll_path = None

    def _save(self):
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps({'dll_path': self._dll_path}, ensure_ascii=False, indent=2),
                encoding='utf-8')
        except OSError:
            pass

    def get_config(self):
        with self._lock:
            return {'dll_path': self._dll_path}

    def set_dll_path(self, dll_path):
        value = dll_path.strip() if isinstance(dll_path, str) else ''
        with self._lock:
            self._dll_path = value or None
            self._save()
        return self.get_config()


SPECTROMETER_CONFIG = SpectrometerConfig()


# 进程内探测互斥锁：并发 /api/diagnostics 时串行化子进程探测，
# 避免多个 SimLIBS.AvantesBridge.exe 同时争抢同一份 avaspec.dll / USB 设备。
_PROBE_LOCK = threading.Lock()


def read_pe_machine(path):
    """读取 PE 头 Machine 字段：0x8664=x64，0x014C=x86；非 PE 返回 None。"""
    try:
        with open(path, 'rb') as handle:
            header = handle.read(0x40)
    except OSError:
        return None
    if len(header) < 0x40 or header[:2] != b'MZ':
        return None
    try:
        import struct
        e_lfanew = struct.unpack_from('<I', header, 0x3C)[0]
        with open(path, 'rb') as handle:
            handle.seek(e_lfanew)
            if handle.read(4) != b'PE\x00\x00':
                return None
            return struct.unpack('<H', handle.read(2))[0]
    except (OSError, struct.error, IndexError):
        return None


def _candidate_files(dll_path=None, *, use_env=True):
    """按优先级收集候选 DLL 路径；返回 (candidates, configured_missing)。"""
    env = (os.environ.get('SIMLIBS_SPECTROMETER_DLL') or os.environ.get('SIMLIBS_SPECTROMETER_DRIVER')) if use_env else None
    explicit = str(dll_path).strip() if dll_path else (str(env).strip() if env else '')
    if explicit:
        path = Path(explicit)
        if path.is_file():
            return [path], False
        if path.is_dir():
            found = []
            for name in ('avaspecx64.dll', 'avaspec.dll'):
                candidate = path / name
                if candidate.is_file():
                    found.append(candidate)
            return found, False
        return [path], True  # 显式配置但路径不存在
    candidates = []
    for entry in COMMON_DLL_DIRS:
        base = Path(entry)
        if not base.is_dir():
            continue
        for name in ('avaspecx64.dll', 'avaspec.dll'):
            candidate = base / name
            if candidate.is_file():
                candidates.append(candidate)
        if entry in SCAN_SUBDIRS:
            try:
                for sub in base.iterdir():
                    if sub.is_dir():
                        for name in ('avaspecx64.dll', 'avaspec.dll'):
                            candidate = sub / name
                            if candidate.is_file():
                                candidates.append(candidate)
            except OSError:
                pass
    return candidates, False


def resolve_avantes_dll(dll_path=None):
    """解析 Avantes 驱动：优先 x64 avaspecx64.dll（Python 直连），
    其次 x86 avaspec.dll（经 32 位桥接程序）。"""
    candidates, configured_missing = _candidate_files(dll_path)
    summary = {
        'dll_path': str(candidates[0]) if candidates else None,
        'found': False,
        'configured_missing': configured_missing,
        'arch_mismatch': False,
        'arch': None,
        'candidates': [str(item) for item in candidates],
    }
    if configured_missing:
        return summary
    x64 = next((c for c in candidates if read_pe_machine(c) == PE_MACHINE_X64), None)
    if x64 is not None:
        summary.update(dll_path=str(x64), found=True, arch='x64')
        return summary
    x86 = next((c for c in candidates if read_pe_machine(c) == PE_MACHINE_X86), None)
    if x86 is not None:
        summary.update(dll_path=str(x86), found=True, arch='x86')
        return summary
    return summary


def _decode_identity(item):
    status_code = int(getattr(item, 'Status', 0) or 0)
    status_name, status_label, interface, available, in_use_by_other = DEVICE_STATUS.get(
        status_code, ('UNKNOWN_STATUS', '未知状态码', 'unknown', False, False))
    return {
        'serial_number': item.SerialNumber.decode('utf-8', 'replace').strip('\x00').strip(),
        'user_friendly_name': item.UserFriendlyName.decode('utf-8', 'replace').strip('\x00').strip(),
        'status_code': status_code,
        'status_name': status_name,
        'status_label': status_label,
        'interface': interface,
        'available': available,
        'in_use_by_other': in_use_by_other,
    }


def probe_avaspec_dll_inprocess(dll_path, loader=None):
    """加载 avaspecx64.dll 并只读枚举设备；finally 中必调 AVS_Done()。"""
    lib = None
    added_dir = None
    try:
        if loader is None:
            parent = Path(dll_path).parent
            try:
                added_dir = os.add_dll_directory(str(parent))
            except (AttributeError, OSError):
                added_dir = None
            lib = ctypes.WinDLL(str(dll_path))
        else:
            lib = loader(str(dll_path))
        lib.AVS_Init.argtypes = [ctypes.c_short]
        lib.AVS_Init.restype = ctypes.c_int
        lib.AVS_GetList.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
                                    ctypes.POINTER(AvsIdentityType)]
        lib.AVS_GetList.restype = ctypes.c_int
        update = getattr(lib, 'AVS_UpdateUSBDevices', None)
        if callable(update):
            update.argtypes = []
            update.restype = ctypes.c_int

        init_ret = lib.AVS_Init(0)
        if init_ret < 0:
            return {'devices': [], 'error': f'AVS_Init 返回错误码 {init_ret}'}
        if callable(update):
            try:
                usb_count = int(update() or 0)
            except Exception:
                usb_count = 0

        req_size = ctypes.c_uint32(0)
        found_count = lib.AVS_GetList(ctypes.c_uint32(0), ctypes.byref(req_size), None)
        count = max(init_ret, usb_count, found_count, req_size.value // ctypes.sizeof(AvsIdentityType))
        devices = []
        if count > 0:
            arr = (AvsIdentityType * count)()
            got = lib.AVS_GetList(ctypes.c_uint32(ctypes.sizeof(arr)), ctypes.byref(req_size), arr)
            if got > 0:
                items = arr[:min(got, count)]
            elif req_size.value > 0:
                items = arr[:req_size.value // ctypes.sizeof(AvsIdentityType)]
            else:
                items = arr
            for item in items:
                devices.append(_decode_identity(item))
        return {'devices': devices, 'error': None}
    finally:
        if lib is not None:
            try:
                lib.AVS_Done()
            except Exception:
                pass
        if added_dir is not None and hasattr(added_dir, 'close'):
            try:
                added_dir.close()
            except Exception:
                pass


def run_avantes_probe_subprocess(dll_path, runner=subprocess.run, timeout=8, arch='x64', bridge_exe=None):
    """受限子进程隔离探针：原生 DLL 崩溃不会拖垮 server.py。

    arch='x64'：Python 直连 avaspecx64.dll；arch='x86'：经 32 位桥接程序枚举 avaspec.dll。
    默认 runner==subprocess.run 时改用 Popen + 超时强杀，杜绝孤儿进程；
    传入自定义 runner（测试 mock）则保持原有调用签名与行为。
    """
    if arch == 'x86':
        exe = Path(bridge_exe) if bridge_exe else _DEFAULT_AVANTES_BRIDGE_EXE
        if not exe.is_file():
            return {'ok': False, 'error': '缺少 32 位 Avantes 桥接程序 SimLIBS.AvantesBridge.exe', 'devices': []}
        command = [str(exe), '--probe', str(dll_path)]
    else:
        command = [sys.executable, '-B', str(Path(__file__).resolve()), '--probe', str(dll_path)]

    if runner is subprocess.run:
        return _run_probe_popen(command, dll_path, timeout)

    try:
        completed = runner(command, capture_output=True, text=True, encoding='utf-8',
                           timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': '探测子进程超时（可能 DLL 初始化阻塞）', 'devices': []}
    except Exception as error:
        return {'ok': False, 'error': f'探测子进程启动失败：{type(error).__name__}', 'devices': []}
    return _parse_probe_result(completed)


def _error_result_from_output(stdout, stderr):
    """非零退出码：优先解析 stdout 的 JSON 错误详情（如桥接的 LoadLibrary 失败），
    否则回退 stderr / stdout / 无输出，避免真实错误码被丢弃。"""
    payload = None
    try:
        payload = json.loads(str(stdout or '').strip())
    except (ValueError, TypeError):
        payload = None
    if isinstance(payload, dict) and payload.get('error'):
        return {'ok': False, 'error': str(payload['error']), 'devices': payload.get('devices') or []}
    detail = str(stderr or '').strip() or str(stdout or '').strip()
    return {'ok': False, 'error': f'探测子进程退出码非零：{detail[:200] or "无输出"}', 'devices': []}


def _parse_probe_result(completed):
    if getattr(completed, 'returncode', 1) != 0:
        return _error_result_from_output(
            getattr(completed, 'stdout', '') or '', getattr(completed, 'stderr', '') or '')
    try:
        payload = json.loads(str(getattr(completed, 'stdout', '') or ''))
    except (ValueError, TypeError):
        return {'ok': False, 'error': '探测子进程输出无法解析', 'devices': []}
    if not isinstance(payload, dict):
        return {'ok': False, 'error': '探测子进程输出格式错误', 'devices': []}
    return {'ok': True, 'error': payload.get('error'), 'devices': payload.get('devices') or []}


def _run_probe_popen(command, dll_path, timeout):
    """默认探针路径：Popen 启动子进程，超时/异常一律强杀，绝不遗留存活进程。"""
    proc = None
    try:
        startkwargs = dict(
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
            close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW,
            text=True, encoding='utf-8',
        )
        cwd = Path(dll_path).parent
        if cwd.is_dir():
            startkwargs['cwd'] = str(cwd)
        with _PROBE_LOCK:
            proc = subprocess.Popen(command, **startkwargs)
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
                return {'ok': False, 'error': '探测子进程超时（可能 DLL 初始化阻塞），已强制终止', 'devices': []}
        if proc.returncode != 0:
            return _error_result_from_output(stdout, stderr)
        try:
            payload = json.loads(str(stdout or ''))
        except (ValueError, TypeError):
            return {'ok': False, 'error': '探测子进程输出无法解析', 'devices': []}
        if not isinstance(payload, dict):
            return {'ok': False, 'error': '探测子进程输出格式错误', 'devices': []}
        return {'ok': True, 'error': payload.get('error'), 'devices': payload.get('devices') or []}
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
        return {'ok': False, 'error': f'探测子进程启动失败：{type(error).__name__}', 'devices': []}


def _device_lines(devices):
    if not devices:
        return []
    available = [item for item in devices if item.get('available')]
    if available:
        serials = '、'.join(item.get('serial_number') or '未知序列号' for item in available)
        return [f'可用设备 {len(available)} 台：{serials}']
    return [f'检测到设备 {len(devices)} 台，但均不可用']


def probe_avantes_spectrometer(config=None, runner=subprocess.run, bridge_exe=None,
                               reuse_active_session=True):
    """Avantes 光谱仪统一诊断入口（只读，子进程隔离）。"""
    cfg = config if config is not None else SPECTROMETER_CONFIG.get_config()
    # 活跃采集会话已占用设备：直接复用，避免拉起第二个 --probe 误报占用
    if reuse_active_session and SPECTROMETER_MANAGER.is_connected():
        st = SPECTROMETER_MANAGER.status()
        return {
            'id': 'spectrometer', 'name': '光谱仪（Avantes AvaSpec）', 'state': 'ok',
            'ready': True, 'configured': bool(cfg.get('dll_path')),
            'driver': st.get('driver') or 'active-session', 'dll_path': None,
            'dll_found': True,
            'devices': [{
                'serial_number': st.get('serial_number') or '未知序列号',
                'user_friendly_name': st.get('user_friendly_name') or 'AvaSpec（活跃会话）',
                'available': True, 'in_use_by_other': False,
            }],
            'summary': f'采集会话已占用光谱仪（序列号 {st.get("serial_number") or "未知"}），检测直接复用',
            'guidance': '光谱仪正被实时采集会话占用；本检测不重复打开设备。',
            'evidence': ['活跃采集会话已连接，直接返回设备信息（检测不重复打开设备）'],
        }
    resolved = resolve_avantes_dll(cfg.get('dll_path'))
    dll_path = resolved.get('dll_path')
    arch = resolved.get('arch')
    evidence = [
        f"驱动解析：{'找到 ' + (arch or '未知架构') + ' 驱动' if resolved['found'] else '未找到 Avantes 驱动'}",
        f"驱动架构：{'x64 64-bit（Python 直连）' if arch == 'x64' else 'x86 32-bit（经 SimLIBS.AvantesBridge.exe 桥接）' if arch == 'x86' else '未知'}",
        f"候选路径：{'；'.join(resolved['candidates']) or '（无）'}",
    ]
    if resolved['configured_missing']:
        return {
            'id': 'spectrometer', 'name': '光谱仪（Avantes AvaSpec）', 'state': 'error',
            'ready': False, 'configured': True, 'driver': 'none', 'dll_path': cfg.get('dll_path'),
            'dll_found': False, 'devices': [], 'summary': '光谱仪驱动配置路径不存在',
            'guidance': '请修正已配置的 avaspecx64.dll 路径（实验页「光谱仪 DLL」或 SIMLIBS_SPECTROMETER_DLL 环境变量），或清空配置回到自动检测。',
            'evidence': evidence + [f"配置路径不存在：{cfg.get('dll_path')}"],
        }
    if resolved['found'] and arch is None:
        return {
            'id': 'spectrometer', 'name': '光谱仪（Avantes AvaSpec）', 'state': 'error',
            'ready': False, 'configured': True, 'driver': 'none', 'dll_path': cfg.get('dll_path'),
            'dll_found': False, 'devices': [], 'summary': '检测到 Avantes 驱动，但 PE 架构无法识别（非 x64/x86）',
            'guidance': '请确认 avaspecx64.dll / avaspec.dll 文件完整，或改选 Avantes 官方驱动目录。',
            'evidence': evidence + ['PE Machine 非 0x8664/0x014C，架构无法识别'],
        }
    if not resolved['found']:
        return {
            'id': 'spectrometer', 'name': '光谱仪（Avantes AvaSpec）', 'state': 'error',
            'ready': False, 'configured': False, 'driver': 'none', 'dll_path': None,
            'dll_found': False, 'devices': [], 'summary': '未检测到 Avantes 驱动 avaspecx64.dll',
            'guidance': '请安装 Avantes AvaSpec 驱动/SDK（AvaSoft 8），或在实验页「光谱仪 DLL」填写 avaspecx64.dll 的完整路径。',
            'evidence': evidence,
        }

    result = run_avantes_probe_subprocess(dll_path, runner=runner, arch=arch, bridge_exe=bridge_exe)
    result_devices = result.get('devices') or []
    if not result.get('ok') or result.get('error'):
        return {
            'id': 'spectrometer', 'name': '光谱仪（Avantes AvaSpec）', 'state': 'error',
            'ready': False, 'configured': bool(cfg.get('dll_path')), 'driver': str(dll_path),
            'dll_path': str(dll_path), 'dll_found': True, 'devices': result_devices,
            'summary': f'Avantes 驱动加载/枚举失败：{result.get("error") or "未知原因"}',
            'guidance': '请确认 avaspecx64.dll 未被占用、依赖 DLL 齐全，且无其他程序（如 AvaSoft 8）独占设备。',
            'evidence': evidence + [f'子进程探测失败：{result.get("error")}'],
        }
    if not result_devices:
        return {
            'id': 'spectrometer', 'name': '光谱仪（Avantes AvaSpec）', 'state': 'error',
            'ready': False, 'configured': bool(cfg.get('dll_path')), 'driver': str(dll_path),
            'dll_path': str(dll_path), 'dll_found': True, 'devices': [],
            'summary': 'Avantes 驱动已就绪，但未检测到已连接的 USB 光谱仪',
            'guidance': '请确认光谱仪已通过 USB 连接且驱动识别成功；本检测为只读，不会打开采集会话。',
            'evidence': evidence + ['枚举到 0 台设备'],
        }
    available = [item for item in result_devices if item.get('available')]
    if available:
        serials = '、'.join(item.get('serial_number') or '未知序列号' for item in available)
        return {
            'id': 'spectrometer', 'name': '光谱仪（Avantes AvaSpec）', 'state': 'ok',
            'ready': True, 'configured': bool(cfg.get('dll_path')), 'driver': str(dll_path),
            'dll_path': str(dll_path), 'dll_found': True, 'devices': result_devices,
            'summary': f'已检测到 Avantes 光谱仪（序列号 {serials}，可用）',
            'guidance': '光谱仪连接正常；采集会话请在实验流程中按需打开，本检测不占用设备。',
            'evidence': evidence + _device_lines(result_devices),
        }
    serials = '、'.join(item.get('serial_number') or '未知序列号' for item in result_devices)
    return {
        'id': 'spectrometer', 'name': '光谱仪（Avantes AvaSpec）', 'state': 'warning',
        'ready': False, 'configured': bool(cfg.get('dll_path')), 'driver': str(dll_path),
        'dll_path': str(dll_path), 'dll_found': True, 'devices': result_devices,
        'summary': f'已检测到 Avantes 光谱仪（序列号 {serials}），当前被其他程序占用（如 AvaSoft 8）',
        'guidance': '请关闭占用光谱仪的其他程序（如 AvaSoft 8）后重新检测；本次检测为只读。',
        'evidence': evidence + _device_lines(result_devices),
    }


# ---------------------------------------------------------------------------
# 实时采集管理器（32 位桥接会话 + Mock 客户端）
# ---------------------------------------------------------------------------

class SpectrometerError(RuntimeError):
    """光谱仪采集相关错误。"""


def resolve_avantes_bridge_dll(dll_path=None):
    """按 PE 架构为 32 位会话查找 SDK，兼容探测页配置的 x64 安装路径。"""
    candidates, _ = _candidate_files(dll_path)
    x64 = None
    for path in candidates:
        machine = read_pe_machine(path)
        if machine == PE_MACHINE_X86:
            return str(path.resolve())
        if machine == PE_MACHINE_X64:
            x64 = path
    if x64:
        common, _ = _candidate_files(use_env=False)
        for path in [x64.with_name('avaspec.dll'), *common]:
            if read_pe_machine(path) == PE_MACHINE_X86:
                return str(path.resolve())
        raise SpectrometerError(f'找到 64 位驱动 {x64}，请安装或指定 32 位 avaspec.dll')
    raise SpectrometerError('未找到有效的 32 位 Avantes 驱动，请配置 avaspec.dll 路径')


def timestamp_label(data):
    value = data.get('timestamp_label')
    return value if type(value) is int and 0 <= value <= 0xffffffff else None


def timestamp_delta_ms(previous, current):
    if previous is None or current is None:
        return None
    return ((current - previous) & 0xffffffff) * 0.01


SPECTROMETER_CLOSE_SENTINEL = object()


# 采集生命周期常量：轮询退避、无数据超时、SDK 锁竞争上限（均为有界、可测）。
SPECTROMETER_POLL_INTERVAL_S = 0.05
# 硬件外触发按发平均：子发之间轮询间隔缩短到 5ms，防 10-20Hz 高重频激光漏发。
SPECTROMETER_HW_POLL_INTERVAL_S = 0.005
SPECTROMETER_NO_DATA_TIMEOUT_S = 15.0
SPECTROMETER_TRIGGER_TIMEOUT_S = 60.0
SPECTROMETER_RUN_CLEANUP_TIMEOUT_S = 2.0
SPECTROMETER_SDK_LOCK_TIMEOUT_S = 10.0

# 桥接/SDK 调用串行化锁：同一时刻只允许一个线程与设备会话交互，
# 竞争超过上限即显式失败，避免旧线程占用 SDK 阻塞新代次。
_SDK_LOCK = threading.Lock()


def _safe_finite(value):
    """有限数值转换；非法/非有限返回 None（用于解析 SDK 应答）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _require_finite(value, name):
    """严格校验提交参数：拒绝非数字、bool、非有限数。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SpectrometerError(f'{name} 必须为数字')
    value = float(value)
    if not math.isfinite(value):
        raise SpectrometerError(f'{name} 必须为有限数')
    return value


def _valid_intensities(intensities):
    """拒绝空帧/非列表/含非有限或非数值的帧。"""
    if not isinstance(intensities, (list, tuple)) or not intensities:
        return False
    for value in intensities:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if not math.isfinite(float(value)):
            return False
    return True


def _extract_applied_settings(data):
    """仅从 SDK 应答中提取 applied_settings；无 armed:true 或字段非法时返回 None，绝不合成。"""
    if not isinstance(data, dict) or data.get('armed') is not True:
        return None
    raw = data.get('applied_settings')
    if not isinstance(raw, dict):
        return None
    out = {}
    for key in ('integration_time_ms', 'averages', 'trigger_mode', 'trigger_edge',
                'delay_us', 'delay_ticks'):
        if key not in raw:
            continue
        value = raw[key]
        if key in ('trigger_mode', 'trigger_edge'):
            if isinstance(value, str) and value:
                out[key] = value
        elif key == 'averages':
            if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
                out[key] = int(value)
        else:
            num = _safe_finite(value)
            if num is not None:
                out[key] = num
    return out or None


import contextlib


def _supports_single_scan_trigger(client):
    """True when client.start_scan declares the single_scan_trigger keyword.

    Custom test stubs that only accept **kwargs must not be forced to accept
    the new keyword, so capability is detected from the signature instead of
    being assumed.
    """
    try:
        params = inspect.signature(client.start_scan).parameters
    except (TypeError, ValueError):
        return False
    return 'single_scan_trigger' in params


def _supports_continuous_stream(client):
    """True when client.start_scan declares the continuous_stream keyword.

    Capability is detected from the signature so custom test stubs that only
    accept **kwargs are not forced to accept the new keyword.
    """
    try:
        params = inspect.signature(client.start_scan).parameters
    except (TypeError, ValueError):
        return False
    return 'continuous_stream' in params


_AVS84_EXTRA_PARAMS = None


def _avs84_extra_kwargs(timestamp_label, sequence_index):
    """Return timestamp_label/sequence_index kwargs only when encode_avs84 supports them.

    A parallel worker adds these optional params to encode_avs84; probing the
    signature keeps .RAW8 writing from crashing before that lands.
    """
    global _AVS84_EXTRA_PARAMS
    if _AVS84_EXTRA_PARAMS is None:
        try:
            params = inspect.signature(encode_avs84).parameters
        except (TypeError, ValueError):
            params = {}
        _AVS84_EXTRA_PARAMS = {'timestamp_label', 'sequence_index'} & set(params)
    extra = {}
    if 'timestamp_label' in _AVS84_EXTRA_PARAMS:
        extra['timestamp_label'] = int(timestamp_label or 0)
    if 'sequence_index' in _AVS84_EXTRA_PARAMS:
        extra['sequence_index'] = int(sequence_index)
    return extra


@contextlib.contextmanager
def _sdk_lock(timeout=SPECTROMETER_SDK_LOCK_TIMEOUT_S):
    if not _SDK_LOCK.acquire(timeout=timeout):
        raise SpectrometerError(f'SDK 锁竞争超时（{timeout:.0f}s），采集已取消')
    try:
        yield
    finally:
        _SDK_LOCK.release()


class _SpecRun:
    """单次采集运行代次：隔离参数、帧计数、武装与清理状态。"""

    def __init__(self, generation, mode, frame_count, trigger_mode, submitted_settings,
                 interval_ms, subtract_dark, wavelengths, dark_intensities,
                 extra_start_settings=None):
        self.generation = generation
        self.mode = mode
        self.frame_count = int(frame_count)
        self.trigger_mode = trigger_mode
        self.submitted_settings = dict(submitted_settings)
        self.applied_settings = None
        # 硬件外触发按发平均：目标平均发数、当前累计进度与按发平均标记。
        self.averages_target = int(submitted_settings.get('averages', 1))
        self.averages_progress = 0
        self.hw_per_shot_averaging = (trigger_mode == 'hardware' and self.averages_target > 1)
        self.interval_ms = float(interval_ms)
        self.subtract_dark = bool(subtract_dark)
        self.wavelengths = list(wavelengths or [])
        self.dark_intensities = list(dark_intensities) if dark_intensities else None
        self.extra_start_settings = dict(extra_start_settings or {})
        self.stop_event = threading.Event()
        self.armed_event = threading.Event()
        self.armed_ok = False
        self.arming = True
        self.stopping = False
        self.frames_acquired = 0
        self.latest_frame = None
        self.last_error = None
        self.stop_error = None
        self.created_at = time.time()
        self.last_acquired_at = None
        self.last_timestamp_label = None
        self.timestamp_delta_ms = None
        self.last_frame_elapsed_ms = None
        # 逐发记录：每个有效硬件触发子发的单调时间戳与原始时间标签。
        # 用于联合采集能量逐发匹配，不参与 SSE 广播。
        self._sub_shots = []
        self.ended_at = None
        self.cleanup_event = threading.Event()
        self.thread = None


class _SpecQueue:
    """有界 SSE 广播队列（maxsize=8），满时丢弃最旧。"""

    def __init__(self, maxsize=8):
        import queue as _queue
        self._queue = _queue.Queue(maxsize=maxsize)

    def put(self, item):
        try:
            self._queue.put_nowait(item)
        except Exception:
            try:
                self._queue.get_nowait()
            except Exception:
                pass
            try:
                self._queue.put_nowait(item)
            except Exception:
                pass

    def get(self, timeout=None):
        try:
            return self._queue.get(timeout=timeout)
        except Exception:
            return None

    def qsize(self):
        return self._queue.qsize()


class SpectrometerSessionClient:
    """管理 SimLIBS.AvantesBridge.exe --session <dll> 的 JSON-Lines 采集会话。

    非阻塞三命令模式：start_scan / poll_scan / stop_scan，
    Python 端轮询 poll_scan 时随时可插入 stop_scan，绝不死锁。
    """

    def __init__(self, exe_path=None, dll_path=None, timeout=15.0):
        self._exe = Path(exe_path) if exe_path else _DEFAULT_AVANTES_BRIDGE_EXE
        self._dll = str(dll_path) if dll_path else None
        self._dll_resolved = None
        self._timeout = timeout
        self._proc = None
        self._lock = threading.RLock()
        self._counter = itertools.count(1)
        self._line_queue = None
        self._reader = None

    @property
    def dll_path(self):
        return self._dll_resolved or self._dll

    def _ensure(self):
        if self._proc is not None and self._proc.poll() is None:
            return
        dll = self._dll
        # 显式缺失的路径仍可启动独立于 SDK 的会话 ping；connect 会报告加载错误。
        if not dll or Path(dll).exists():
            dll = resolve_avantes_bridge_dll(dll or SPECTROMETER_CONFIG.get_config().get('dll_path'))
        self._dll_resolved = dll
        if not self._exe.exists():
            raise SpectrometerError(f'桥接程序不存在：{self._exe}')
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        self._proc = subprocess.Popen(
            [str(self._exe), '--session', dll],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding='utf-8', bufsize=1,
            creationflags=creationflags)
        self._line_queue = queue.Queue()
        self._reader = threading.Thread(target=self._reader_loop, daemon=True)
        self._reader.start()

    def _reader_loop(self):
        proc = self._proc
        q = self._line_queue
        try:
            for line in proc.stdout:
                q.put(line)
        except Exception:
            pass
        q.put(None)

    def _readline(self, cmd, timeout):
        try:
            line = self._line_queue.get(timeout=timeout)
        except queue.Empty:
            # 超时后清空残留行，避免迟到响应被下一条命令误消费（跨命令串扰）
            while True:
                try:
                    self._line_queue.get_nowait()
                except queue.Empty:
                    break
            raise SpectrometerError(f'桥接响应超时（{timeout:.0f}s）：{cmd}')
        if line is None or not line:
            raise SpectrometerError(f'桥接会话意外退出：{cmd}')
        return line

    def _request(self, cmd, args=None):
        self._ensure()
        req_id = f'spec-{next(self._counter)}-{int(time.time() * 1000)}'
        payload = json.dumps({'id': req_id, 'cmd': cmd, 'args': args or {}}, ensure_ascii=False)
        with self._lock:
            try:
                self._proc.stdin.write(payload + '\n')
                self._proc.stdin.flush()
            except (OSError, BrokenPipeError, ValueError) as error:
                self._reap()
                raise SpectrometerError(f'桥接会话写入失败：{error}')
            line = self._readline(cmd, self._timeout)
        try:
            resp = json.loads(line)
        except Exception as exc:
            raise SpectrometerError(f'桥接响应解析失败：{line!r}（{exc}）')
        if not resp.get('ok'):
            # 桥接把错误放在 data.error（ok:false）；兼容旧的顶层 error 字段
            data = resp.get('data') if isinstance(resp.get('data'), dict) else {}
            raise SpectrometerError(data.get('error') or resp.get('error') or f'桥接命令 {cmd} 失败')
        return resp.get('data') or {}

    def connect(self, serial_number=None):
        args = {'serial_number': serial_number} if serial_number else {}
        return self._request('connect', args)

    def start_scan(self, integration_time_ms=1.05, averages=1, trigger_mode='software',
                   trigger_edge='rising', delay_us=0.0, timeout_ms=15000,
                   single_scan_trigger=False, continuous_stream=False):
        args = {
            'integration_time_ms': integration_time_ms, 'averages': averages,
            'trigger_mode': trigger_mode, 'trigger_edge': trigger_edge, 'delay_us': delay_us,
        }
        if single_scan_trigger:
            args['single_scan_trigger'] = True
        if continuous_stream:
            args['continuous_stream'] = True
        data = self._request('start_scan', args)
        # keep the bridge native ACK (armed) and the real nested
        # applied_settings (including SDK echo delay_ticks); never
        # synthesize missing keys from inputs, or the manager cannot
        # tell real applied values from requested defaults. only add
        # the sdk trigger facts callers need.
        sdk = data.get('sdk') or {}
        native = dict(data)
        native.setdefault('sdk_trigger_mode', sdk.get('trigger_mode'))
        native.setdefault('sdk_trigger_source', sdk.get('trigger_source'))
        native.setdefault('sdk_trigger_source_type', sdk.get('trigger_source_type'))
        return native

    def poll_scan(self):
        return self._request('poll_scan')

    def stop_scan(self):
        return self._request('stop_scan')

    def capture_dark(self, integration_time_ms=1.05, averages=1):
        return self._request('capture_dark', {
            'integration_time_ms': integration_time_ms, 'averages': averages,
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


class MockSpectrometerClient:
    """确定性 Mock 客户端（仅单测）：固定波长轴与可复现计数谱。"""

    def __init__(self, num_pixels=64, wavelength_min=200.0, wavelength_max=1100.0,
                 serial_number='MOCK-2048CL-EVO'):
        self.num_pixels = num_pixels
        self.wavelengths = [
            wavelength_min + (wavelength_max - wavelength_min) * i / (num_pixels - 1)
            for i in range(num_pixels)
        ]
        self._serial = serial_number
        self._frames = 0
        self._timestamp_label = 0
        self._latest = None
        self._started = False
        self._stopped = False

    def connect(self, serial_number=None):
        return {
            'serial_number': self._serial,
            'user_friendly_name': 'AvaSpec-ULS2048CL-EVO-RS (Mock)',
            'num_pixels': self.num_pixels,
            'wavelengths': list(self.wavelengths),
            'high_res_adc': True,
            'high_res_adc_error': None,
        }

    def start_scan(self, integration_time_ms=1.05, averages=1, trigger_mode='software',
                   trigger_edge='rising', delay_us=0.0, timeout_ms=15000,
                   single_scan_trigger=False, continuous_stream=False):
        self._started = True
        self._stopped = False
        self._continuous = bool(continuous_stream)
        delay_ticks = math.floor(delay_us * 48 + 0.5)
        self._integration_ms = integration_time_ms
        period_ms = integration_time_ms + delay_ticks / 48000.0
        self._period_ticks = max(1, round(period_ms * 100))
        self._ready_at = time.monotonic() + period_ms / 1000
        return {'started': True, 'armed': True, 'applied_settings': {
            'integration_time_ms': integration_time_ms, 'averages': averages,
            'trigger_mode': trigger_mode, 'trigger_edge': trigger_edge,
            'delay_us': delay_ticks / 48.0, 'delay_ticks': delay_ticks,
        }, 'sdk_trigger_source': 0}

    def poll_scan(self):
        if not self._started or self._stopped or time.monotonic() < self._ready_at:
            return {'ready': False}
        if self._continuous:
            # continuous stream: re-arm the next shot after one period so a
            # single armed measure keeps yielding successive laser pulses.
            self._ready_at = time.monotonic() + self._integration_ms / 1000.0
        else:
            self._ready_at = math.inf  # single frame done, wait for rearm
        self._frames += 1
        self._timestamp_label = (self._timestamp_label + self._period_ticks) & 0xffffffff
        peak = 100.0 * self._integration_ms
        intensities = [
            max(0.0, peak * math.exp(-((w - 632.8) / 40.0) ** 2)) + 50.0
            for w in self.wavelengths
        ]
        self._latest = intensities
        return {'ready': True, 'intensities': list(intensities), 'timestamp_label': self._timestamp_label}

    def stop_scan(self):
        self._stopped = True
        return {'stopped': True}

    def capture_dark(self, integration_time_ms=1.05, averages=1):
        peak = 300.0
        return {'dark': True, 'intensities': [
            max(0.0, peak * math.exp(-((w - 632.8) / 40.0) ** 2)) + 50.0
            for w in self.wavelengths
        ]}

    def read_latest(self):
        if self._latest is None:
            return {'ready': False}
        return {'ready': True, 'source': 'latest', 'intensities': list(self._latest),
                'timestamp_label': self._timestamp_label}

    def disconnect(self):
        self._stopped = True
        return {'disconnected': True}

    def close(self):
        pass

    def is_alive(self):
        return self._started


class SpectrometerManager:
    """实时采集管理器：暗谱、单次/连续/LIBS/时序采集、扣暗背景、饱和判定与 SSE 广播。"""

    def __init__(self, client_factory=None):
        self._client_factory = client_factory
        self._client = None
        # RLock: _acquire_loop runs synchronously inside start_measure while
        # this lock is held, and it now broadcasts status (armed /
        # first-frame readiness and timely terminal errors) from
        # within that window.
        self._lock = threading.RLock()
        self._subscribers = set()
        self._counter = itertools.count(1)

        self.connected = False
        self.acquiring = False
        self.applied_settings = None
        self.run = None
        self.run_id = None
        self._preview_frames = []
        self._preview_wavelengths = []
        self.preview_capacity = 256
        self.mode = None
        self.integration_time_ms = 1.05
        self.averages = 1
        self.trigger_mode = 'software'
        self.trigger_edge = 'rising'
        self.delay_us = 1.0
        self.frame_count = 50
        self.interval_ms = 100.0
        self.subtract_dark = False
        self.frames_acquired = 0
        self.peak_intensity = None
        self.peak_wavelength_nm = None
        self.saturated = False
        self.wavelengths = []
        self.intensities = []
        self.last_acquired_at = None
        self.last_error = None
        self.serial_number = ''
        self.user_friendly_name = ''
        self.num_pixels = 0
        self.driver = ''
        self._dark_intensities = None
        self.has_dark = False
        self.dark_captured_at = None
        self._dark_settings = None
        self._latest_frame = None
        self.high_res_adc = None
        self.high_res_adc_error = None

    # ---- 客户端 ----

    def _ensure_client(self):
        with self._lock:
            if self._client is None:
                factory = self._client_factory or (lambda: SpectrometerSessionClient())
                self._client = factory()
            return self._client

    def connect(self, serial_number=None):
        """连接光谱仪；serial_number 为空时沿用桥接默认设备。

        - 已连接同一台设备：直接复用当前会话，不重复打开桥接。
        - 空闲且目标设备不同：先安全释放当前会话，再按序列号连接。
        - 采集中一律禁止切换设备。
        - 连接失败时保持未连接状态，不把 UI 标成已连接。
        """
        requested = str(serial_number).strip() if isinstance(serial_number, str) else ''
        with self._lock:
            run = self.run
            if self.acquiring or (run is not None and not run.cleanup_event.is_set()):
                raise SpectrometerError('光谱仪采集中，禁止切换设备')
            previous_client = None
            if self.connected:
                if not requested or requested == self.serial_number:
                    return self.status()
                previous_client = self._client
                self._client = None
                self.connected = False
                self.serial_number = ''
                self.user_friendly_name = ''
                self.wavelengths = []
                self._dark_intensities = None
                self.has_dark = False
                self.dark_captured_at = None
                # 切换设备：旧设备的暗谱参数与采集历史全部作废。
                self._dark_settings = None
                self._preview_frames = []
                self._latest_frame = None
                self.intensities = []
                self.last_acquired_at = None
                self.peak_intensity = None
                self.peak_wavelength_nm = None
                self.saturated = False
                self.frames_acquired = 0
                self.mode = None
                self.applied_settings = None
                self.run = None
                self.run_id = None
        if previous_client is not None:
            try:
                previous_client.disconnect()
            except Exception:
                pass
        client = self._ensure_client()
        try:
            data = client.connect(serial_number=requested or None)
        except Exception as exc:
            with self._lock:
                self.connected = False
                self.last_error = f'连接失败：{type(exc).__name__}: {exc}'
            self._broadcast()
            raise
        with self._lock:
            self.connected = True
            self.last_error = None
            self.serial_number = str(data.get('serial_number') or requested)
            self.user_friendly_name = str(data.get('user_friendly_name') or '')
            self.num_pixels = int(data.get('num_pixels') or 0)
            self.wavelengths = list(data.get('wavelengths') or [])
            self.driver = str(getattr(client, 'dll_path', '') or '')
            hr = data.get('high_res_adc')
            self.high_res_adc = hr if isinstance(hr, bool) else None
            hr_err = data.get('high_res_adc_error')
            self.high_res_adc_error = hr_err if isinstance(hr_err, int) and not isinstance(hr_err, bool) else None
        self._broadcast()
        return self.status()

    def is_connected(self):
        return bool(self.connected)

    # ---- 暗谱 ----

    def capture_dark(self, integration_time_ms=1.05, averages=1):
        if not self.connected:
            self.connect()
        integration_time_ms = _require_finite(integration_time_ms, 'integration_time_ms')
        if integration_time_ms <= 0:
            raise SpectrometerError('integration_time_ms 必须为正数')
        if isinstance(averages, bool) or not isinstance(averages, int) or averages < 1:
            raise SpectrometerError('averages 必须 >= 1')
        client = self._client
        data = client.capture_dark(integration_time_ms=integration_time_ms, averages=averages)
        if not data or not data.get('dark'):
            raise SpectrometerError('暗谱采集失败：设备未返回数据')
        if not _valid_intensities(data.get('intensities')):
            raise SpectrometerError('暗谱采集失败：设备返回的暗谱数据为空或非法')
        self._dark_intensities = [float(v) for v in data['intensities']]
        self._dark_settings = {
            'integration_time_ms': float(integration_time_ms),
            'averages': int(averages),
            'delay_us': 0.0,
            'delay_ticks': 0,
            'trigger_mode': 'software',
        }
        with self._lock:
            self.has_dark = True
            self.dark_captured_at = time.time()
        self._broadcast()
        return self.status()

    # ---- 采集 ----

    def start_measure(self, mode='single', integration_time_ms=1.05, averages=1,
                      trigger_mode='software', trigger_edge='rising', delay_us=1.0,
                      frame_count=50, interval_ms=100.0, subtract_dark=False,
                      extra_start_settings=None):
        if mode not in ('single', 'continuous', 'libs', 'time-series'):
            raise SpectrometerError(f'mode 必须为 single/continuous/libs/time-series，收到 {mode!r}')
        integration_time_ms = _require_finite(integration_time_ms, 'integration_time_ms')
        if integration_time_ms <= 0:
            raise SpectrometerError('integration_time_ms 必须为正数')
        if isinstance(averages, bool) or not isinstance(averages, int) or averages < 1:
            raise SpectrometerError('averages 必须 >= 1')
        delay_us = _require_finite(delay_us, 'delay_us')
        if delay_us < 0:
            raise SpectrometerError('delay_us 不能为负')
        if isinstance(frame_count, bool) or not isinstance(frame_count, int) or frame_count < 1:
            raise SpectrometerError('frame_count 必须 >= 1')
        interval_ms = _require_finite(interval_ms, 'interval_ms')
        if interval_ms < 0:
            raise SpectrometerError('interval_ms 不能为负')
        if trigger_mode not in ('software', 'hardware'):
            raise SpectrometerError(f'trigger_mode 必须为 software/hardware，收到 {trigger_mode!r}')
        if trigger_edge not in ('rising', 'falling'):
            raise SpectrometerError(f'trigger_edge 必须为 rising/falling，收到 {trigger_edge!r}')
        if extra_start_settings is not None and not isinstance(extra_start_settings, dict):
            raise SpectrometerError('extra_start_settings 必须为对象')
        if not self.connected:
            self.connect()
        if mode == 'libs':
            trigger_mode = 'hardware'
        previous = None
        with self._lock:
            current = self.run
            if self.acquiring or (current is not None and not current.cleanup_event.is_set()):
                raise SpectrometerError('采集正在进行中，请先停止当前采集再启动新一轮')
            previous = current
            if previous is not None:
                self._teardown_run_locked()
            if mode == 'libs' and frame_count > self.preview_capacity:
                raise SpectrometerError(
                    f'LIBS 目标帧数 {frame_count} 超过预览容量上限 {self.preview_capacity}，已拒绝启动')
        # 上一轮清理（disarm + 线程退出）必须先完成，再原子占用新一轮；
        # 否则旧线程 finally 可能覆盖新 run 的状态。
        if previous is not None and not previous.cleanup_event.wait(
                timeout=SPECTROMETER_RUN_CLEANUP_TIMEOUT_S):
            raise SpectrometerError('上一轮采集清理未完成，已拒绝启动新一轮')
        with self._lock:
            current = self.run
            if self.acquiring or (current is not None and not current.cleanup_event.is_set()):
                raise SpectrometerError('采集正在进行中，请先停止当前采集再启动新一轮')
            self.mode = mode
            self.integration_time_ms = float(integration_time_ms)
            self.averages = int(averages)
            self.trigger_mode = trigger_mode
            self.trigger_edge = trigger_edge
            self.delay_us = float(delay_us)
            self.frame_count = int(frame_count)
            self.interval_ms = float(interval_ms)
            self.subtract_dark = bool(subtract_dark)
            self.acquiring = True
            self.frames_acquired = 0
            self._latest_frame = None
            # 新一轮开始：清上轮显示数据（强度、峰值、饱和、时间），
            # 保留连接、暗谱、参数和波长轴。
            self.intensities = []
            self.peak_intensity = None
            self.peak_wavelength_nm = None
            self.saturated = False
            self.last_acquired_at = None
            self.last_error = None
            submitted_settings = {
                'integration_time_ms': float(integration_time_ms),
                'averages': int(averages),
                'trigger_mode': trigger_mode,
                'trigger_edge': trigger_edge,
                'delay_us': float(delay_us),
            }
            run = _SpecRun(
                generation=next(self._counter),
                mode=mode,
                frame_count=int(frame_count),
                trigger_mode=trigger_mode,
                submitted_settings=submitted_settings,
                interval_ms=float(interval_ms),
                subtract_dark=bool(subtract_dark),
                wavelengths=list(self.wavelengths),
                dark_intensities=list(self._dark_intensities) if self._dark_intensities else None,
                extra_start_settings=dict(extra_start_settings or {}),
            )
            run.thread = threading.Thread(target=self._acquire_loop, args=(run,), daemon=True,
                                         name='spec-acquire')
            self.run = run
            self.run_id = f'run-{run.generation}'
            self._preview_frames = []
            self._preview_wavelengths = run.wavelengths
        run.thread.start()
        self._broadcast()
        return self.status()

    def _teardown_run_locked(self):
        run = self.run
        if run is not None:
            run.stop_event.set()
            run.arming = False
            run.armed_event.set()
            run.stopping = True
        self.run = None
        self.run_id = None

    def _rearm_kwargs(self, run, client_supports_ss, hw_per_shot):
        """Build rearm start_scan kwargs honoring single-scan-trigger capability."""
        kwargs = dict(
            integration_time_ms=run.submitted_settings['integration_time_ms'],
            trigger_mode=run.submitted_settings['trigger_mode'],
            trigger_edge=run.submitted_settings['trigger_edge'],
            delay_us=run.submitted_settings['delay_us'])
        if run.trigger_mode == 'hardware':
            if client_supports_ss:
                kwargs['averages'] = 1 if hw_per_shot else run.averages_target
                kwargs['single_scan_trigger'] = True
            else:
                kwargs['averages'] = 1
        else:
            kwargs['averages'] = run.submitted_settings['averages']
        kwargs.update(run.extra_start_settings)
        return kwargs

    def _acquire_loop(self, run):
        client = self._client
        # 硬件外触发按发平均时轮询更密，避免高重频激光在 50ms 间隔内漏发。
        poll_interval = SPECTROMETER_HW_POLL_INTERVAL_S if run.trigger_mode == 'hardware' \
            else SPECTROMETER_POLL_INTERVAL_S
        acc_sum = None
        acc_count = 0
        last_timestamp_label_seen = None
        client_supports_ss = _supports_single_scan_trigger(client)
        client_supports_cs = _supports_continuous_stream(client)
        hw_per_shot = run.hw_per_shot_averaging
        is_continuous_stream = False
        # 重复 timestamp_label 防重只在 SS 回退路径启用：旧款/不支持 SS 的客户端
        # （如 _HardwareShotClient）timestamp_label 不随子发递增，不能误伤。
        dedup_labels = False  # recomputed after start_scan (needs continuous_stream)
        try:
            with _sdk_lock():
                start_kwargs = dict(
                    integration_time_ms=run.submitted_settings['integration_time_ms'],
                    trigger_mode=run.submitted_settings['trigger_mode'],
                    trigger_edge=run.submitted_settings['trigger_edge'],
                    delay_us=run.submitted_settings['delay_us'])
                if run.trigger_mode == 'hardware':
                    if hw_per_shot:
                        start_kwargs['averages'] = 1
                        if client_supports_ss:
                            start_kwargs['single_scan_trigger'] = True
                        if client_supports_cs and run.interval_ms <= 0:
                            start_kwargs['continuous_stream'] = True
                    elif client_supports_ss:
                        start_kwargs['averages'] = 1
                        start_kwargs['single_scan_trigger'] = True
                    else:
                        start_kwargs['averages'] = 1
                else:
                    start_kwargs['averages'] = run.submitted_settings['averages']
                start_kwargs.update(run.extra_start_settings)
                frame_start = time.monotonic()
                data = client.start_scan(**start_kwargs)
            applied = _extract_applied_settings(data)
            is_continuous_stream = data.get('continuous_stream') is True
            sdk_trigger_mode = data.get('sdk_trigger_mode')
            if run.trigger_mode == 'hardware' and hw_per_shot:
                # hardware external trigger with averages > 1: always average in
                # software per laser pulse. The SDK must never receive averages=N.
                if applied is not None:
                    applied['averaging_mode'] = 'per-trigger-shot'
                    applied['averages'] = run.averages_target
                    if sdk_trigger_mode is not None:
                        applied['sdk_trigger_mode'] = sdk_trigger_mode
            elif run.trigger_mode == 'hardware' and client_supports_ss:
                # averages == 1: hardware-native single scan per trigger.
                applied_averages = (applied or {}).get('averages')
                ss_fallback = bool(data.get('ss_trigger_fallback'))
                if not ss_fallback and sdk_trigger_mode == 2 \
                        and applied_averages == run.averages_target:
                    if applied is not None:
                        applied['averaging_mode'] = 'hardware-ss-trigger'
                        applied['sdk_trigger_mode'] = 2
                else:
                    hw_per_shot = True
                    if applied is not None:
                        applied['averaging_mode'] = 'per-trigger-shot'
                        applied['sdk_trigger_mode'] = sdk_trigger_mode
            elif run.trigger_mode == 'hardware':
                if applied is not None:
                    applied['averaging_mode'] = 'per-trigger-shot'
                    applied['averages'] = run.averages_target
            else:
                if applied is not None:
                    applied['averaging_mode'] = 'hardware-internal'
            # duplicate timestamp_label protection applies to both the continuous
            # stream path and the per-trigger-shot fallback path.
            dedup_labels = (hw_per_shot or is_continuous_stream) and client_supports_ss
            with self._lock:
                if self.run is not run or run.stop_event.is_set():
                    return
                run.applied_settings = applied
                run.arming = False
                run.armed_ok = True
                run.armed_event.set()
            # first-frame readiness: broadcast immediately once armed so
            # subscribers see arming -> acquiring/waiting-trigger without
            # waiting for the first frame or stop.
            self._broadcast()
            start = time.monotonic()
            last_progress = start
            armed_at = start
            consecutive_poll_errors = 0
            while not run.stop_event.is_set():
                # 帧数上限只约束 libs / time-series；continuous 一直采集到 stop。
                if run.mode in ('libs', 'time-series') \
                        and run.frames_acquired >= run.frame_count:
                    break
                now = time.monotonic()
                if run.trigger_mode == 'hardware':
                    # 硬件触发：phase=waiting-trigger；等待物理触发，bounded deadline
                    # 由 SPECTROMETER_TRIGGER_TIMEOUT_S 控制（操作员可预期），超时按错误上报。
                    if now - armed_at > SPECTROMETER_TRIGGER_TIMEOUT_S:
                        run.last_error = '等待硬件触发超时：未收到物理触发信号'
                        raise SpectrometerError('等待硬件触发超时：未收到物理触发信号')
                else:
                    # software 触发：无效 ready 帧不算进度，无数据/持续非法帧都计入超时。
                    if now - last_progress > SPECTROMETER_NO_DATA_TIMEOUT_S:
                        run.last_error = '采集超时：设备未返回任何光谱数据'
                        raise SpectrometerError('采集超时：设备未返回任何光谱数据')
                try:
                    with _sdk_lock():
                        data = client.poll_scan()
                        frame_end = time.monotonic()
                except Exception:
                    consecutive_poll_errors += 1
                    time.sleep(poll_interval)
                    if consecutive_poll_errors >= 3:
                        run.last_error = '轮询连续失败：设备无响应'
                        raise SpectrometerError('轮询连续失败：设备无响应')
                    continue
                consecutive_poll_errors = 0
                if not data or data.get('ready') is not True:
                    time.sleep(poll_interval)
                    continue
                if hw_per_shot:
                    label = timestamp_label(data)
                    if dedup_labels and label is not None and label == last_timestamp_label_seen:
                        # 重复 timestamp_label：旧帧残留，忽略不计入 acc_count。
                        time.sleep(poll_interval)
                        continue
                    shot_raw = data.get('intensities')
                    if not _valid_intensities(shot_raw):
                        continue
                    last_timestamp_label_seen = label
                    # 每一发激光外触发拿到一发有效原始光谱：逐像素累加，
                    # 累计进度实时广播；凑满 N 发才输出 1 帧平均光谱。
                    if acc_sum is None:
                        acc_sum = [float(v) for v in shot_raw]
                    else:
                        acc_sum = [a + b for a, b in zip(acc_sum, shot_raw)]
                    acc_count += 1
                    # 逐发记录：有效硬件触发子发的单调时间戳与原始标签。
                    run._sub_shots.append((frame_end, label))
                    with self._lock:
                        if self.run is not run:
                            return
                        run.averages_progress = acc_count
                    self._broadcast()
                    if acc_count < run.averages_target:
                        if is_continuous_stream:
                            # continuous stream: no re-arm between shots; keep polling.
                            continue
                        # 子发之间：立即重新武装等待下一发激光，绝不 sleep(interval_ms)。
                        if run.stop_event.is_set() or self.run is not run:
                            break
                        with _sdk_lock():
                            if run.stop_event.is_set() or self.run is not run:
                                break
                            rearm_kwargs = self._rearm_kwargs(run, client_supports_ss, True)
                            frame_start = time.monotonic()
                            client.start_scan(**rearm_kwargs)
                            armed_at = time.monotonic()
                        continue
                    averaged_raw = [value / run.averages_target for value in acc_sum]
                    acc_sum = None
                    acc_count = 0
                    with self._lock:
                        run.averages_progress = 0
                    self._on_frame(run, averaged_raw, label,
                                   (frame_end - frame_start) * 1000)
                else:
                    label = timestamp_label(data)
                    last_timestamp_label_seen = label
                    shot_raw = data.get('intensities')
                    if not _valid_intensities(shot_raw):
                        continue
                    # 逐发记录：非按发平均时每帧即一发。
                    run._sub_shots.append((frame_end, label))
                    self._on_frame(run, shot_raw, label,
                                   (frame_end - frame_start) * 1000)
                last_progress = time.monotonic()
                if run.trigger_mode == 'hardware':
                    # hardware trigger deadline is per-frame: reset armed_at
                    # after each successful frame so legitimate long
                    # acquisitions (N frames x trigger interval) are not
                    # killed by a cumulative deadline, while a missing
                    # trigger still fails explicitly and bounded.
                    armed_at = time.monotonic()
                if run.mode == 'single':
                    break
                # libs/time-series 达到目标帧数后不再 rearm（到达 N 即停）
                if run.mode in ('libs', 'time-series') \
                        and run.frames_acquired >= run.frame_count:
                    break
                # rearm 门：stop 可能在取帧与 rearm 之间到达；owned 检查确保旧 run
                # 不会在新 run 启动后继续 rearm（ghost armed）。
                if run.stop_event.is_set() or self.run is not run:
                    break
                if not is_continuous_stream and run.mode in ('continuous', 'libs', 'time-series'):
                    # rearm must complete inside _sdk_lock with an
                    # ownership re-check under the lock: calling start_scan
                    # outside the lock let a stale run fire a ghost rearm
                    # between lock release and a newer run's start, poisoning
                    # the device session and leaving the new run at 0 frames.
                    with _sdk_lock():
                        if run.stop_event.is_set() or self.run is not run:
                            break
                        rearm_kwargs = self._rearm_kwargs(run, client_supports_ss, hw_per_shot)
                        frame_start = time.monotonic()
                        client.start_scan(**rearm_kwargs)
                        armed_at = time.monotonic()
                if run.interval_ms > 0 and run.mode in ('time-series', 'continuous', 'libs'):
                    self._sleep_interruptible(run, run.interval_ms)
        except SpectrometerError as exc:
            with self._lock:
                if self.run is run:
                    self.last_error = str(exc)
                run.last_error = str(exc)
                run.arming = False
                run.armed_event.set()
            # timely terminal broadcast: no-data / trigger-timeout /
            # poll failures surface to subscribers without waiting for finally.
            self._broadcast()
        except Exception as exc:
            with self._lock:
                if self.run is run:
                    self.last_error = f'{type(exc).__name__}: {exc}'
                run.last_error = f'{type(exc).__name__}: {exc}'
                run.arming = False
                run.armed_event.set()
        finally:
            # 由当前采集线程统一停扫，清理期间仍保留本轮占用。
            stop_error = None
            if self.run is run:
                try:
                    # cleanup stop uses the full SDK lock budget: rearm now
                    # runs under the lock, so queueing here cannot hurt a
                    # newer run; the old 1s cap gave up while the bridge was
                    # merely slow and left the device measuring, which
                    # produced 0 frames on the next start.
                    with _sdk_lock(timeout=SPECTROMETER_SDK_LOCK_TIMEOUT_S):
                        if self.run is run:
                            stop_data = client.stop_scan()
                            # native bridge StopScan returns stopped:true
                            # plus a stop_error integer on failure (not
                            # always an exception): surface the real code.
                            err = stop_data.get('stop_error') if isinstance(stop_data, dict) else None
                            if isinstance(err, int) and not isinstance(err, bool) and err != 0:
                                stop_error = f'AVS_StopMeasure error {err}'
                except Exception as exc:
                    # a failed stop must not be swallowed silently
                    stop_error = f'{type(exc).__name__}: {exc}'
            with self._lock:
                if self.run is run or self.run is None:
                    self.acquiring = False  # disconnect 也可能已摘除本轮
                if self.run is run:
                    self.frames_acquired = run.frames_acquired
                    self._latest_frame = run.latest_frame
                    self.last_acquired_at = run.last_acquired_at
                    if run.applied_settings is not None:
                        self.applied_settings = dict(run.applied_settings)
                run.ended_at = time.time()
                if run is not None:
                    run.stop_error = stop_error
                if stop_error is not None:
                    # stop failure is the most actionable terminal fact:
                    # surface it through last_error/status instead of hiding it
                    run.last_error = stop_error
                    if self.run is run:
                        self.last_error = stop_error
                run.cleanup_event.set()
                # 在下一轮能占用设备前，先将本轮终态加入订阅队列。
                self._broadcast()

    def _sleep_interruptible(self, run, ms):
        deadline = time.time() + ms / 1000.0
        while not run.stop_event.is_set() and time.time() < deadline:
            time.sleep(min(0.02, max(0.0, deadline - time.time())))

    def _on_frame(self, run, intensities, label, elapsed_ms):
        with self._lock:
            if self.run is not run:
                return
            raw = [float(v) for v in intensities]
            run.latest_frame = list(raw)
            if run.subtract_dark and run.dark_intensities is not None \
                    and len(run.dark_intensities) == len(raw):
                displayed = [max(0.0, a - b) for a, b in zip(raw, run.dark_intensities)]
            else:
                displayed = raw
            run.frames_acquired += 1
            run.timestamp_delta_ms = timestamp_delta_ms(run.last_timestamp_label, label)
            run.last_timestamp_label = label
            run.last_frame_elapsed_ms = elapsed_ms
            self.frames_acquired = run.frames_acquired
            self._latest_frame = list(raw)
            self.intensities = displayed
            self.peak_intensity = max(displayed)
            if run.wavelengths and len(run.wavelengths) == len(displayed):
                self.peak_wavelength_nm = run.wavelengths[displayed.index(self.peak_intensity)]
            else:
                self.peak_wavelength_nm = None
            sat_threshold = 16200.0 if self.high_res_adc is False else 65000.0
            self.saturated = bool(max(raw) >= sat_threshold)
            run.last_acquired_at = time.time()
            self.last_acquired_at = run.last_acquired_at
            self._preview_frames.append({
                'index': run.frames_acquired,
                'intensities': array('d', displayed),
                'acquired_at': run.last_acquired_at,
                # 原始未扣暗谱计数：即使前端勾选扣暗背景，.RAW8 导出仍用原始 scope。
                'raw_intensities': array('d', raw),
                'settings': dict(run.applied_settings or run.submitted_settings),
                'dark_intensities': array('d', run.dark_intensities) if run.dark_intensities else None,
                'timestamp_label': label,
            })
        self._broadcast()

    def stop(self, run_id=None):
        """请求停止当前采集；可选 run_id 用于条件停止。"""
        with self._lock:
            run = self.run
            if (run is None or run.cleanup_event.is_set()
                    or (run_id is not None and run_id != self.run_id)):
                return self.status()
            run.stopping = True
            run.stop_event.set()
            run.arming = False
            run.armed_event.set()
        if not run.cleanup_event.wait(timeout=SPECTROMETER_RUN_CLEANUP_TIMEOUT_S):
            self._broadcast()
        return self.status()

    def clear_preview(self):
        """清除当前预览光谱与缓存帧。

        保留连接状态、已采集暗谱与用户参数设置；采集中拒绝清除，
        避免与采集线程竞争预览帧与计数状态。
        """
        if self.acquiring or (self.run is not None and not self.run.cleanup_event.is_set()):
            raise SpectrometerError('正在采集中，请先停止采集再清除光谱')
        with self._lock:
            self.intensities = []
            self._latest_frame = None
            self._preview_frames = []
            self.frames_acquired = 0
            self.peak_intensity = None
            self.peak_wavelength_nm = None
            self.saturated = False
            self.last_acquired_at = None
            self.last_error = None
            run = self.run
            if run is not None:
                # 已结束的旧 run 一并清空，避免残留计数与最近帧被后续读取。
                run.frames_acquired = 0
                run.latest_frame = None
                run.last_acquired_at = None
                run.last_error = None
                run.stop_error = None
        self._broadcast()
        return self.status()

    def wait_armed(self, timeout=5.0):
        """等待 start_scan 返回（首轮武装完成）。可取消：stop 后立即返回 False。
        武装失败（异常）时 armed_event 被唤醒但 armed_ok 为 False，返回 False。"""
        with self._lock:
            run = self.run
        if run is None:
            return False
        deadline = time.monotonic() + timeout
        while not run.armed_event.is_set():
            if run.stop_event.is_set():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            run.armed_event.wait(timeout=min(remaining, 0.05))
        return run.armed_ok

    def get_sub_shots(self, run_id=None):
        """返回本轮已记录的有效子发列表 [(mono_ts, label), ...]。
        用于联合采集能量逐发匹配，不参与 SSE 广播。"""
        with self._lock:
            current = self.run_id
            if run_id is not None and run_id != current:
                return []
            run = self.run
            if run is None:
                return []
            return list(run._sub_shots)

    def preview_frames(self, run_id=None, after=0, limit=32):
        """分页返回本轮已保留的有效帧；旧 run_id 不混入新批。"""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise SpectrometerError('limit 必须为正整数')
        if isinstance(after, bool) or not isinstance(after, int) or after < 0:
            raise SpectrometerError('after 必须为非负整数')
        with self._lock:
            current = self.run_id
            if run_id is not None and run_id != current:
                return {'run_id': current, 'wavelengths': list(self.wavelengths),
                        'frames': [], 'total': 0}
            frames = [
                {
                    'index': item['index'],
                    'intensities': list(item['intensities']),
                    'acquired_at': item['acquired_at'],
                    'timestamp_label': item.get('timestamp_label'),
                }
                for item in self._preview_frames[after:after + limit]
            ]
            return {'run_id': current, 'wavelengths': list(self._preview_wavelengths or self.wavelengths),
                    'frames': frames, 'total': len(self._preview_frames)}

    # ---- 原生 AVS84 .RAW8 保存 ----

    @staticmethod
    def _raw8_stamp(timestamp):
        """本地时间戳 -> YYYYMMDD_HHMMSS_fff（毫秒 3 位）。"""
        if timestamp is None:
            timestamp = time.time()
        fraction = float(timestamp) - math.floor(float(timestamp))
        millis = min(999, int(round(fraction * 1000)))
        return time.strftime('%Y%m%d_%H%M%S', time.localtime(float(timestamp))) + f'_{millis:03d}'

    def _raw8_entry(self, *, wavelengths, scope, dark, settings, timestamp, serial,
                    user_friendly_name, trigger_mode, used_names, dark_only=False,
                    timestamp_label=0, sequence_index=0):
        """生成一条 .RAW8 条目：原生 AVS84 二进制字节 + 逐帧时间戳文件名。"""
        delay_ticks = settings.get('delay_ticks')
        if delay_ticks is None:
            delay_ticks = round(float(settings.get('delay_us', 0.0) or 0.0) * 48.0)
        trigger = 1 if str(settings.get('trigger_mode') or trigger_mode) == 'hardware' else 0
        raw_bytes = encode_avs84(
            wavelengths, scope,
            dark=dark,
            reference=None,
            serial=serial or '',
            user_friendly_name=user_friendly_name or '',
            integration_ms=float(settings.get('integration_time_ms') or 1.05),
            integration_delay_ticks=int(delay_ticks),
            averages=int(settings.get('averages') or 1),
            trigger_mode=trigger,
            trigger_source=0,
            trigger_source_type=0,
            measurement_mode=0,
            channel=0,
            **_avs84_extra_kwargs(timestamp_label, sequence_index),
        )
        stamp = self._raw8_stamp(timestamp)
        if dark_only:
            filename = f'{stamp}_dark.RAW8'
            collision = lambda n: f'{stamp}_dark_{n:02d}.RAW8'
        else:
            filename = f'{stamp}.RAW8'
            collision = lambda n: f'{stamp}_{n:02d}.RAW8'
        counter = 0
        while filename in used_names:
            counter += 1
            filename = collision(counter)
        used_names.add(filename)
        return {'filename': filename, 'raw_bytes': raw_bytes, 'is_dark_only': dark_only}

    def _build_raw8_entries(self, directory=None):
        """生成本次要落盘的 .RAW8 条目（原生 AVS84 二进制，不打包 ZIP）。

        采集中禁止导出；优先全部保留帧，其次单帧，最后纯暗谱。
        directory 给出时把目录中已存在的 .RAW8 文件名计入占用，防覆盖。
        """
        if self.acquiring:
            raise SpectrometerError('正在采集中，请先停止采集再保存 .RAW8 文件')
        wavelengths = list(self.wavelengths) if self.wavelengths else None
        used_names = set()
        if directory is not None:
            try:
                for path in Path(directory).glob('*.RAW8'):
                    used_names.add(path.name)
            except OSError:
                pass
        entries = []
        for frame in self._preview_frames:
            raw = list(frame.get('raw_intensities') or frame['intensities'])
            settings = dict(frame.get('settings') or {})
            dark = frame.get('dark_intensities')
            dark = list(dark) if dark else None
            entries.append(self._raw8_entry(
                wavelengths=wavelengths, scope=raw, dark=dark, settings=settings,
                timestamp=frame.get('acquired_at') or time.time(),
                serial=self.serial_number, user_friendly_name=self.user_friendly_name,
                trigger_mode=self.trigger_mode, used_names=used_names,
                timestamp_label=frame.get('timestamp_label'), sequence_index=frame.get('index', 0)))
        is_dark_only = False
        if not entries and self._latest_frame is not None:
            # 无保留帧但有最近一帧：生成 1 条单帧条目。
            raw = [float(v) for v in self._latest_frame]
            settings = dict(self.applied_settings or {
                'integration_time_ms': self.integration_time_ms,
                'averages': self.averages,
                'trigger_mode': self.trigger_mode,
                'delay_us': self.delay_us,
            })
            entries.append(self._raw8_entry(
                wavelengths=wavelengths, scope=raw,
                dark=list(self._dark_intensities) if self._dark_intensities else None,
                settings=settings,
                timestamp=self.last_acquired_at or time.time(),
                serial=self.serial_number, user_friendly_name=self.user_friendly_name,
                trigger_mode=self.trigger_mode, used_names=used_names))
        if not entries and self._dark_intensities and wavelengths:
            # 仅有暗谱：scope 与 dark 均写入原始暗谱向量。
            dark = [float(v) for v in self._dark_intensities]
            settings = dict(self._dark_settings or {
                'integration_time_ms': self.integration_time_ms,
                'averages': self.averages,
                'delay_us': self.delay_us,
                'delay_ticks': 0,
                'trigger_mode': 'software',
            })
            is_dark_only = True
            entries.append(self._raw8_entry(
                wavelengths=wavelengths, scope=dark, dark=dark, settings=settings,
                timestamp=self.dark_captured_at or time.time(),
                serial=self.serial_number, user_friendly_name=self.user_friendly_name,
                trigger_mode='software', used_names=used_names, dark_only=True))
        if not entries:
            raise SpectrometerError('当前尚未采集到光谱或暗谱数据')
        return entries, is_dark_only

    def save_raw8_files(self, directory):
        """把 .RAW8 条目逐个写入 directory（独立文件，绝不打包 ZIP）。"""
        if not isinstance(directory, str) or not directory.strip():
            raise SpectrometerError('directory 必须为非空字符串路径')
        target = Path(directory).expanduser()
        try:
            target.mkdir(parents=True, exist_ok=True)
            if not target.is_dir():
                raise SpectrometerError(f'目录不可写：{target}')
        except OSError as exc:
            raise SpectrometerError(f'目录创建失败：{exc}') from exc
        entries, _ = self._build_raw8_entries(directory=str(target))
        files = []
        paths = []
        total_bytes = 0
        for entry in entries:
            path = target / entry['filename']
            try:
                with open(path, 'wb') as handle:
                    handle.write(entry['raw_bytes'])
            except OSError as exc:
                raise SpectrometerError(f'.RAW8 写入失败：{exc}') from exc
            files.append(entry['filename'])
            paths.append(str(path))
            total_bytes += len(entry['raw_bytes'])
        return {
            'directory': str(target),
            'count': len(files),
            'files': files,
            'paths': paths,
            'total_bytes': total_bytes,
            'is_dark_only': bool(entries) and all(e['is_dark_only'] for e in entries),
        }

    def export_raw8_single(self):
        """非桌面浏览器开发态单文件下载兜底：返回 (filename, raw_bytes)。"""
        entries, _ = self._build_raw8_entries()
        if len(entries) > 1:
            raise SpectrometerError(
                '多帧采集请在桌面端选择目录保存 .RAW8，或调用 export_raw8_frame(index=...) 逐帧导出')
        entry = entries[0]
        return entry['filename'], entry['raw_bytes']

    def export_raw8_frame(self, index=0):
        """按索引导出单帧 .RAW8：返回 (filename, raw_bytes)。"""
        entries, _ = self._build_raw8_entries()
        if isinstance(index, bool) or not isinstance(index, int):
            raise SpectrometerError('index 必须为整数')
        if index < 0 or index >= len(entries):
            raise SpectrometerError(f'index 越界：{index}（共 {len(entries)} 条）')
        entry = entries[index]
        return entry['filename'], entry['raw_bytes']

    def disconnect(self):
        try:
            self.stop()
        finally:
            with self._lock:
                if self.run is not None:
                    self._teardown_run_locked()
                client = self._client
                self._client = None
                self.connected = False
                self.high_res_adc = None
                self.high_res_adc_error = None
            if client is not None:
                try:
                    client.disconnect()
                except Exception:
                    pass
            self._broadcast()

    # ---- 送入浏览器 ----

    def read_latest(self):
        """返回最近一次采集的原始帧（无需等待新帧）；无帧返回 None。"""
        # 清除光谱后 _latest_frame 为 None：不得再从底层桥接的 LastScopeData
        # 把已清除的旧帧重新读出来。
        if self._latest_frame is None:
            return None
        client = self._client
        if client is None or not self.connected:
            return None
        try:
            data = client.read_latest()
        except Exception:
            return None
        if not data or not data.get('ready'):
            return None
        return data

    def send_to_browser(self, browser_store, name=None, all_frames=False):
        if not isinstance(all_frames, bool):
            raise SpectrometerError('all_frames 必须为布尔值')
        if name is None:
            stamp = time.strftime('%Y%m%d-%H%M%S')
            name = f'avantes_{stamp}.csv'
        if all_frames:
            return self._send_all_frames_to_browser(browser_store, name)
        with self._lock:
            wavelengths = list(self.wavelengths)
            intensities = list(self.intensities)
        if not wavelengths or not intensities:
            raise SpectrometerError('当前尚未采集到光谱数据')
        lines = ['Wavelength (nm),Intensity (counts)']
        lines.extend(f'{w:.2f},{i:.4f}' for w, i in zip(wavelengths, intensities))
        csv_bytes = ('\n'.join(lines) + '\n').encode('utf-8')
        ingested = browser_store.ingest_bytes(name, csv_bytes)
        return {'file': name, 'payload': ingested}

    def _send_all_frames_to_browser(self, browser_store, name):
        from simlibs_ui import spectrum_browser

        if not isinstance(name, str):
            raise SpectrometerError('name 必须为字符串')
        frames_per_file = 16  # 光谱浏览一次最多选择 16 列曲线。
        with self._lock:
            frame_count = len(self._preview_frames)
            if not frame_count:
                raise SpectrometerError('本轮尚未采集到光谱数据')
            max_frames = frames_per_file * spectrum_browser.MAX_DOCUMENTS
            if frame_count > max_frames:
                raise SpectrometerError(f'本轮 {frame_count} 帧超过光谱浏览单批上限 {max_frames} 帧，已保留采集历史')
            # 这些数组和波长轴在加入历史后不再修改，下一轮只替换列表。
            frames = tuple(self._preview_frames)
            wavelengths = self._preview_wavelengths
        if not wavelengths or any(len(frame['intensities']) != len(wavelengths) for frame in frames):
            raise SpectrometerError('本轮光谱数据与波长轴长度不匹配，已保留采集历史')

        if not browser_store.gate.acquire(timeout=5.0):
            raise SpectrometerError('已有两个导入请求，请等待或取消')
        try:
            # 先在独立缓存中解析整批。命中总容量时，ingest_bytes 会淘汰旧分片；
            # 检出后整批报错，共享缓存只在所有分片都可保留时才更新。
            staged = spectrum_browser.BrowserStore()
            documents = []
            raw_bytes = 0
            stem, suffix = os.path.splitext(name)
            for start in range(0, frame_count, frames_per_file):
                chunk = frames[start:start + frames_per_file]
                part = start // frames_per_file + 1
                filename = name if part == 1 else f'{stem}-{part}{suffix or ".csv"}'
                with io.StringIO() as output:
                    writer = csv.writer(output, lineterminator='\n')
                    labels = [f"Frame {frame['index']} (counts)" for frame in chunk]
                    writer.writerow(['Wavelength (nm)', *labels])
                    for row in zip(wavelengths, *(frame['intensities'] for frame in chunk)):
                        writer.writerow(row)
                        # 表头与数值均为 ASCII，字符数即 CSV 字节数。
                        if output.tell() > spectrum_browser.MAX_BYTES:
                            raise SpectrometerError('本轮单份 CSV 超过光谱浏览文件上限，已保留采集历史')
                    data = output.getvalue().encode('ascii')
                raw_bytes += len(data)
                if raw_bytes > spectrum_browser.MAX_RAW:
                    raise SpectrometerError('本轮原始文件总量超过光谱浏览容量，已保留采集历史')
                try:
                    documents.append(staged.ingest_bytes(filename, data))
                except ValueError as exc:
                    raise SpectrometerError(f'本轮光谱导入失败，已保留采集历史：{exc}') from exc
                if len(staged.documents) != len(documents):
                    raise SpectrometerError('本轮解析数据总量超过光谱浏览缓存容量，已保留采集历史')

            cache_bytes = sum(doc['_cache_bytes'] for _, doc in staged.documents.values())
            with browser_store.lock:
                cache = browser_store.documents
                now = time.monotonic()
                for key in [key for key, (stamp, _) in cache.items() if now - stamp > spectrum_browser.CACHE_TTL]:
                    cache.pop(key)
                while cache and (
                    len(cache) + len(documents) > spectrum_browser.MAX_DOCUMENTS
                    or sum(doc['bytes'] for _, doc in cache.values()) + raw_bytes > spectrum_browser.MAX_RAW
                    or sum(doc['_cache_bytes'] for _, doc in cache.values()) + cache_bytes > spectrum_browser.MAX_CACHE
                ):
                    cache.popitem(last=False)
                cache.update((key, (now, doc)) for key, (_, doc) in staged.documents.items())
            return {'file': name, 'documents': documents, 'frame_count': frame_count}
        finally:
            browser_store.gate.release()

    # ---- 状态与 SSE ----

    def status(self):
        with self._lock:
            run = self.run
            if run is not None and run.stopping and run.ended_at is None:
                phase = 'stopping'
            elif self.acquiring and run is not None and run.arming:
                phase = 'arming'
            elif self.acquiring and run is not None and run.trigger_mode == 'hardware':
                phase = 'waiting-trigger'
            elif self.acquiring:
                phase = 'acquiring'
            elif run is not None and (run.last_error or run.stop_error):
                phase = 'error'
            else:
                phase = 'idle'
            return {
                'connected': self.connected,
                'acquiring': self.acquiring,
                'run_id': self.run_id,
                'phase': phase,
                'applied_settings': (dict(run.applied_settings) if run is not None and
                                     run.applied_settings is not None else
                                     (dict(self.applied_settings) if self.applied_settings else None)),
                'preview_frame_count': len(self._preview_frames),
                'driver': self.driver,
                'serial_number': self.serial_number,
                'user_friendly_name': self.user_friendly_name,
                'num_pixels': self.num_pixels,
                'wavelength_min_nm': self.wavelengths[0] if self.wavelengths else None,
                'wavelength_max_nm': self.wavelengths[-1] if self.wavelengths else None,
                'has_dark': self.has_dark,
                'has_latest_frame': self._latest_frame is not None,
                'dark_captured_at': self.dark_captured_at,
                'mode': self.mode,
                'integration_time_ms': self.integration_time_ms,
                'averages': self.averages,
                'averages_progress': run.averages_progress if (run is not None and self.acquiring) else 0,
                'averages_target': run.averages_target if (run is not None and self.acquiring) else self.averages,
                'trigger_mode': self.trigger_mode,
                'trigger_edge': self.trigger_edge,
                'delay_us': self.delay_us,
                'frame_count': self.frame_count,
                'interval_ms': self.interval_ms,
                'subtract_dark': self.subtract_dark,
                'frames_acquired': self.frames_acquired,
                'peak_intensity': self.peak_intensity,
                'peak_wavelength_nm': self.peak_wavelength_nm,
                'saturated': self.saturated,
                'high_res_adc': self.high_res_adc,
                'high_res_adc_error': self.high_res_adc_error,
                'wavelengths': list(self.wavelengths),
                'intensities': list(self.intensities),
                'last_acquired_at': self.last_acquired_at,
                'last_timestamp_label': run.last_timestamp_label if run else None,
                'timestamp_delta_ms': run.timestamp_delta_ms if run else None,
                'last_frame_elapsed_ms': run.last_frame_elapsed_ms if run else None,
                'last_error': self.last_error,
                'stop_error': run.stop_error if run is not None else None,
            }

    def subscribe(self):
        q = _SpecQueue(maxsize=8)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subscribers.discard(q)

    def _broadcast(self):
        snapshot = self.status()
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            q.put(snapshot)

    def shutdown(self):
        try:
            self.disconnect()
        finally:
            with self._lock:
                subs = list(self._subscribers)
                self._subscribers.clear()
            for q in subs:
                q.put(SPECTROMETER_CLOSE_SENTINEL)


SPECTROMETER_MANAGER = SpectrometerManager()


# ---------------------------------------------------------------------------
# 设备枚举（只读，供前端设备列表）
# ---------------------------------------------------------------------------
_AVANTES_LAST_ENUMERATION = None
_AVANTES_ENUM_LOCK = threading.Lock()


def _avantes_device_entries(devices, active_serial=''):
    """把 Avantes 探测结果映射成前端设备列表项。"""
    entries = []
    for item in devices or []:
        serial = str(item.get('serial_number') or '').strip() or '未知序列号'
        entries.append({
            'id': 'avantes-' + serial,
            'driver': 'avantes',
            'model': str(item.get('user_friendly_name') or item.get('model')
                         or 'Avantes AvaSpec'),
            'serial_number': serial,
            'available': bool(item.get('available')),
            'in_use_by_other': bool(item.get('in_use_by_other')),
        })
    for entry in entries:
        if active_serial and entry['serial_number'] == active_serial:
            entry['in_use_by_session'] = True
    return entries


def enumerate_avantes_devices():
    """只读枚举 Avantes 设备。

    实际采集中复用最近一次实际枚举（浅缓存），避免丢掉第二台；
    空闲时显式绕过活跃会话复用，走只做 AVS_GetList 的探测并替换缓存，
    再把当前会话同一序列合并为可用；探测失败时保留当前连接证据。
    """
    global _AVANTES_LAST_ENUMERATION
    probe = None
    try:
        acquiring = bool(SPECTROMETER_MANAGER.status().get('acquiring'))
    except Exception:
        acquiring = False
    with _AVANTES_ENUM_LOCK:
        if acquiring and _AVANTES_LAST_ENUMERATION is not None:
            devices = [dict(item) for item in _AVANTES_LAST_ENUMERATION]
        else:
            probe = probe_avantes_spectrometer(reuse_active_session=False)
            devices = [dict(item) for item in (probe.get('devices') or [])]
            if probe.get('state') in ('ok', 'warning'):
                _AVANTES_LAST_ENUMERATION = devices or None
    try:
        active_serial = str(SPECTROMETER_MANAGER.status().get('serial_number') or '')
    except Exception:
        active_serial = ''
    if active_serial:
        matched = False
        for item in devices:
            if str(item.get('serial_number') or '') == active_serial:
                item['available'] = True
                item['in_use_by_other'] = False
                matched = True
                break
        if not matched:
            devices.append({
                'serial_number': active_serial,
                'user_friendly_name': 'AvaSpec（当前会话）',
                'available': True,
                'in_use_by_other': False,
            })
    if not devices:
        summary = (probe or {}).get('summary') or '未枚举到 Avantes 设备'
        raise SpectrometerError(summary)
    return _avantes_device_entries(devices, active_serial)


if __name__ == '__main__' and len(sys.argv) == 3 and sys.argv[1] == '--probe':
    sys.stdout.reconfigure(encoding='utf-8')
    dll = Path(sys.argv[2])
    try:
        payload = probe_avaspec_dll_inprocess(dll)
    except Exception as error:
        print(json.dumps({'error': f'{type(error).__name__}: {error}', 'devices': []}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(payload, ensure_ascii=False))
