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

import ctypes
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from simlibs_ui.experiment_stage import default_data_dir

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


def _candidate_files(dll_path=None):
    """按优先级收集候选 DLL 路径；返回 (candidates, configured_missing)。"""
    env = os.environ.get('SIMLIBS_SPECTROMETER_DLL') or os.environ.get('SIMLIBS_SPECTROMETER_DRIVER')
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


def probe_avantes_spectrometer(config=None, runner=subprocess.run, bridge_exe=None):
    """Avantes 光谱仪统一诊断入口（只读，子进程隔离）。"""
    cfg = config if config is not None else SPECTROMETER_CONFIG.get_config()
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


if __name__ == '__main__' and len(sys.argv) == 3 and sys.argv[1] == '--probe':
    sys.stdout.reconfigure(encoding='utf-8')
    dll = Path(sys.argv[2])
    try:
        payload = probe_avaspec_dll_inprocess(dll)
    except Exception as error:
        print(json.dumps({'error': f'{type(error).__name__}: {error}', 'devices': []}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(payload, ensure_ascii=False))
