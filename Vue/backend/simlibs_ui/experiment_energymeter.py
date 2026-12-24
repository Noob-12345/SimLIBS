"""Thorlabs PM100USB + ES220C 能量计连接检测模块。

职责（只读）：
  - EnergyMeterConfig：dll_path 配置持久化（energymeter_config.json）；
  - read_pe_machine：PE 头位数识别（x64/x86）；
  - resolve_thorlabs_dll：按优先级解析 64 位 TLPMX_64.dll，识别 32 位误配；
  - probe_thorlabs_dll_inprocess：ctypes 只读枚举（TLPM_findRsrc →
    TLPM_getRsrcName → TLPM_getRsrcInfo → TLPM_init → TLPM_getSensorInfo →
    TLPM_close，finally 必释放，绝不锁死硬件）；
  - run_thorlabs_probe_subprocess：受限子进程隔离探针（原生 DLL 崩溃不拖垮 server.py）；
  - probe_thorlabs_energymeter：统一诊断入口，输出与运行诊断兼容的证据字典。

安全约定：枚举全程只读；init 使用 IDQuery=False、resetDevice=False；
子进程带超时；任何异常都被收敛为证据文本。
"""

from __future__ import annotations

import ctypes
import json
import os
import struct
import subprocess
import sys
import math
import threading
import queue
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from simlibs_ui.experiment_stage import default_data_dir

# PE Machine 字段
PE_MACHINE_X64 = 0x8664
PE_MACHINE_X86 = 0x014C

VI_ERROR_TMO = -1073807339  # 0xBFFF0015
VI_INSTR_WARN_NAN = 0x3FFC0903

# IVI TLPM 传感器类型常量映射
SENSOR_TYPE_INFO = {
    0x0: ('NO_SENSOR', '未接探头'),
    0x1: ('PD_SINGLE', '光电二极管功率探头'),
    0x2: ('THERMO', '热电堆功率探头'),
    0x3: ('PYRO', '热释电脉冲能量探头'),
}
UNKNOWN_SENSOR_TYPE = ('UNKNOWN', '未知传感器类型')

# 常见安装与实验目录（未显式配置时按序探测）
COMMON_DLL_DIRS = [
    r'C:\Program Files\IVI Foundation\VISA\Win64\Bin',
    r'C:\Program Files\Thorlabs\Optical Power Monitor',
    r'C:\Program Files (x86)\Thorlabs\Optical Power Monitor',
    r'C:\Program Files (x86)\IVI Foundation\VISA\WinNT\Bin',
    r'D:\LIBS\能量计',
    r'D:\LIBS\Thorlabs',
    r'D:\LIBS',
]

# 64 位优先，其次 32 位；仅用于目录扫描与位数判断
DLL_NAME_PRIORITY = ('TLPMX_64.dll', 'TLPM_64.dll', 'TLPMX_32.dll', 'TLPM_32.dll', 'TLPMX.dll', 'TLPM.dll')

# 逐发匹配的单发最大时间容差上限（秒）。真实硬件（USB VISA + 热释电恢复）
# 抖动可达 50~150ms，故放宽到 250ms；仍严格受 diff < half_spacing 约束，
# 高重频激光（10Hz/20Hz）半间距更小，不会跨发错配。
_PER_SHOT_MAX_TOLERANCE_S = 0.25


class EnergyMeterConfig:
    """能量计 dll_path 配置（线程安全，持久化到 energymeter_config.json）。"""

    def __init__(self, data_dir=None):
        self._lock = threading.RLock()
        base = Path(data_dir) if data_dir is not None else default_data_dir()
        self._path = base / 'energymeter_config.json'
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


ENERGYMETER_CONFIG = EnergyMeterConfig()

# x86 bridge EXE for 32-bit DLL enumeration
_DEFAULT_ENERGYMETER_BRIDGE_EXE = Path(__file__).resolve().parents[1] / 'energymeter_bridge' / 'SimLIBS.EnergyMeterBridge.exe'

# 串行化探测，防止并发桥接进程争抢设备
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
        e_lfanew = struct.unpack_from('<I', header, 0x3C)[0]
        with open(path, 'rb') as handle:
            handle.seek(e_lfanew)
            if handle.read(4) != b'PE\x00\x00':
                return None
            return struct.unpack('<H', handle.read(2))[0]
    except (OSError, struct.error, IndexError):
        return None


def _text(value):
    """把 ctypes 字符缓冲或任意文本值解码为去除 NUL 的字符串。"""
    if value is None:
        return ''
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace').split('\x00', 1)[0].strip()
    return str(value).strip()


def _dll_candidates(dll_path=None):
    """按优先级收集候选 DLL；返回 (candidates, configured_missing)。"""
    env = os.environ.get('SIMLIBS_ENERGYMETER_DLL') or os.environ.get('SIMLIBS_ENERGYMETER_DRIVER')
    explicit = str(dll_path).strip() if dll_path else (str(env).strip() if env else '')
    if explicit:
        path = Path(explicit)
        if path.is_file():
            return [path], False
        if path.is_dir():
            found = []
            for name in DLL_NAME_PRIORITY:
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
        for name in DLL_NAME_PRIORITY:
            candidate = base / name
            if candidate.is_file():
                candidates.append(candidate)
    # TLPMX_64 优先于 TLPM_64，再保持目录顺序
    candidates.sort(key=lambda item: (DLL_NAME_PRIORITY.index(item.name), str(item.parent)))
    return candidates, False


def resolve_thorlabs_dll(dll_path=None):
    """解析 Thorlabs OPM DLL：优先 64 位直连，其次 32 位走桥接。"""
    candidates, configured_missing = _dll_candidates(dll_path)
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
    # 优先 64 位
    for candidate in candidates:
        if read_pe_machine(candidate) == PE_MACHINE_X64:
            summary.update(dll_path=str(candidate), found=True, arch='x64')
            return summary
    # 无 64 位但有 32 位：走桥接，不再报错
    for candidate in candidates:
        if read_pe_machine(candidate) == PE_MACHINE_X86:
            summary.update(dll_path=str(candidate), found=True, arch='x86', arch_mismatch=False)
            return summary
    # 有候选但既非 x64 也非 x86
    if candidates and not summary['found']:
        summary['arch_mismatch'] = True
    return summary


def _sensor_type_fields(sensor_type, sensor_flags, sensor_name):
    """根据传感器类型、常量标记与探头名判定能量探头。"""
    try:
        type_value = int(sensor_type)
    except (TypeError, ValueError):
        type_value = 0
    try:
        flags_value = int(sensor_flags) & 0xFFFF
    except (TypeError, ValueError):
        flags_value = 0
    sensor_type_name, sensor_type_label = SENSOR_TYPE_INFO.get(type_value, UNKNOWN_SENSOR_TYPE)
    is_energy_sensor = (
        type_value == 0x3
        or bool(flags_value & 0x02)
        or 'ES' in _text(sensor_name).upper()
    )
    return type_value, sensor_type_name, sensor_type_label, is_energy_sensor


def _read_optional_hw(lib, prefix, session):
    """读取可选硬件参数（波长/量程/自动量程/触发阈值等）。

    TLPMX_ 导出带 channel 参数（uint16，默认 1）；TLPM_ 旧版无 channel。
    任何读取失败都静默返回 {}，绝不因可选函数缺失而中断枚举。
    """
    hw = {}
    is_x = prefix == 'TLPMX_'

    def _get_double(name, attr):
        try:
            func = getattr(lib, prefix + name)
            func.restype = ctypes.c_int32
            if is_x:
                # 官方 TLPMX.py：getWavelength(session, attribute, wavelength, channel)——channel 在指针之后
                func.argtypes = [ctypes.c_uint32, ctypes.c_uint16,
                                 ctypes.POINTER(ctypes.c_double), ctypes.c_uint16]
                out = ctypes.c_double(0)
                if func(ctypes.c_uint32(session), ctypes.c_uint16(attr), ctypes.byref(out),
                        ctypes.c_uint16(1)) >= 0:
                    return out.value
            else:
                func.argtypes = [ctypes.c_uint32, ctypes.c_uint16,
                                 ctypes.POINTER(ctypes.c_double)]
                out = ctypes.c_double(0)
                if func(ctypes.c_uint32(session), ctypes.c_uint16(attr),
                        ctypes.byref(out)) >= 0:
                    return out.value
        except Exception:
            pass
        return None

    def _get_short(name):
        try:
            func = getattr(lib, prefix + name)
            func.restype = ctypes.c_int32
            if is_x:
                # 官方：getAvgCnt(session, output, channel)——channel 在指针之后
                func.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_int16), ctypes.c_uint16]
                out = ctypes.c_int16(0)
                if func(ctypes.c_uint32(session), ctypes.byref(out), ctypes.c_uint16(1)) >= 0:
                    return out.value
            else:
                func.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_int16)]
                out = ctypes.c_int16(0)
                if func(ctypes.c_uint32(session), ctypes.byref(out)) >= 0:
                    return out.value
        except Exception:
            pass
        return None

    wl_cur = _get_double('getWavelength', 0)
    wl_min = _get_double('getWavelength', 1)
    wl_max = _get_double('getWavelength', 2)
    if wl_cur is not None:
        hw['wavelength_nm'] = wl_cur
    if wl_min is not None:
        hw['wavelength_min_nm'] = wl_min
    if wl_max is not None:
        hw['wavelength_max_nm'] = wl_max

    er = _get_double('getEnergyRange', 0)
    if er is not None:
        hw['measurement_mode'] = 'energy'
        hw['range_unit'] = 'J'
        hw['range_current'] = er
        hw['range_min'] = _get_double('getEnergyRange', 1)
        hw['range_max'] = _get_double('getEnergyRange', 2)
    else:
        pr = _get_double('getPowerRange', 0)
        if pr is not None:
            hw['measurement_mode'] = 'power'
            hw['range_unit'] = 'W'
            hw['range_current'] = pr
            hw['range_min'] = _get_double('getPowerRange', 1)
            hw['range_max'] = _get_double('getPowerRange', 2)

    autorange = _get_short('getPowerAutorange')
    if autorange is None:
        autorange = _get_short('getPowerAutoRange')
    if autorange is not None:
        hw['autorange'] = bool(autorange)

    pt_cur = _get_double('getPeakThreshold', 0)
    if pt_cur is not None:
        hw['trigger_threshold'] = pt_cur
        hw['trigger_threshold_min'] = _get_double('getPeakThreshold', 1)
        hw['trigger_threshold_max'] = _get_double('getPeakThreshold', 2)
    # 读取实际平均次数：兼容原整数和 ctypes.value
    avg_cnt = _get_short('getAvgCnt')
    if avg_cnt is not None and avg_cnt > 0:
        hw['avg_count'] = avg_cnt
    return hw


def _visa_error(stage, status, resource=''):
    code = status & 0xFFFFFFFF
    reason = {
        0xBFFF000F: '资源已锁定',
        0xBFFF0011: '资源已不可见',
        0xBFFF0015: 'VISA 操作超时',
        0xBFFF0072: '资源正被占用',
    }.get(code, '驱动调用失败')
    location = f' {resource}' if resource else ''
    return f'{stage}{location}：{reason}（0x{code:08X}）'


def _bind_sensor_getter(lib, prefix):
    getter = getattr(lib, prefix + 'getSensorInfo')
    short_pointer = ctypes.POINTER(ctypes.c_int16)
    getter.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                       short_pointer, short_pointer, short_pointer]
    getter.restype = ctypes.c_int32
    if prefix == 'TLPMX_':
        getter.argtypes = [*getter.argtypes, ctypes.c_uint16]
        return lambda *args: getter(*args, ctypes.c_uint16(1))
    return getter


def _read_meter_resource(get_rsrc_name, get_rsrc_info, index, errors):
    resource_buf = ctypes.create_string_buffer(512)
    model_buf = ctypes.create_string_buffer(256)
    serial_buf = ctypes.create_string_buffer(256)
    manufacturer_buf = ctypes.create_string_buffer(256)
    available_flag = ctypes.c_int16(0)
    resource_manager, resource_index = ctypes.c_uint32(0), ctypes.c_uint32(index)
    name_status = get_rsrc_name(resource_manager, resource_index, resource_buf)
    resource = _text(resource_buf.value)
    if name_status < 0 or not resource:
        errors.append(_visa_error('getRsrcName', name_status, f'#{index}') if name_status < 0
                      else f'getRsrcName #{index}：驱动返回空资源名')
        return None, None
    info_status = get_rsrc_info(resource_manager, resource_index, model_buf, serial_buf,
                               manufacturer_buf, ctypes.byref(available_flag))
    model = _text(model_buf.value)
    manufacturer = _text(manufacturer_buf.value)
    is_usb = resource.upper().startswith('USB')
    is_thorlabs = manufacturer.lower().startswith('thorlabs')
    if info_status < 0:
        if is_usb or is_thorlabs:
            errors.append(_visa_error('getRsrcInfo', info_status, resource))
        return None, None
    # VISA can list generic ports as resources and echo the VISA address as the model.
    # A non-USB resource needs explicit Thorlabs identification in its metadata.
    if not model or model.lower() == resource.lower() or '::' in model or not (is_usb or is_thorlabs):
        return None, None
    return resource_buf, {
        'resource_name': resource,
        'model_name': model,
        'serial_number': _text(serial_buf.value),
        'manufacturer': manufacturer,
        'rsrc_info_status': info_status,
        'rsrc_info_available': available_flag.value != 0,
    }


def probe_thorlabs_dll_inprocess(dll_path, loader=None):
    """加载 Thorlabs OPM DLL 并只读枚举资源；finally 中必释放已打开会话。"""
    lib = None
    added_dir = None
    try:
        if loader is None:
            parent = Path(dll_path).parent
            try:
                added_dir = os.add_dll_directory(str(parent))
            except (AttributeError, OSError):
                added_dir = None
            lib = ctypes.WinDLL(str(dll_path)) if sys.platform == 'win32' else ctypes.CDLL(str(dll_path))
        else:
            lib = loader(str(dll_path))

        prefix = 'TLPMX_' if hasattr(lib, 'TLPMX_findRsrc') else 'TLPM_'
        find_rsrc = getattr(lib, prefix + 'findRsrc')
        get_rsrc_name = getattr(lib, prefix + 'getRsrcName')
        get_rsrc_info = getattr(lib, prefix + 'getRsrcInfo')
        init = getattr(lib, prefix + 'init')
        get_sensor_info = _bind_sensor_getter(lib, prefix)
        close = getattr(lib, prefix + 'close')
        if not all(callable(func) for func in
                   (find_rsrc, get_rsrc_name, get_rsrc_info, init, get_sensor_info, close)):
            return {'devices': [], 'error': f'DLL 缺少 {prefix} 导出函数'}

        find_rsrc.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
        find_rsrc.restype = ctypes.c_int32
        get_rsrc_name.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        get_rsrc_name.restype = ctypes.c_int32
        get_rsrc_info.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                  ctypes.c_void_p, ctypes.c_void_p,
                                  ctypes.POINTER(ctypes.c_int16)]
        get_rsrc_info.restype = ctypes.c_int32
        init.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16,
                         ctypes.POINTER(ctypes.c_uint32)]
        init.restype = ctypes.c_int32
        close.argtypes = [ctypes.c_uint32]
        close.restype = ctypes.c_int32

        count = ctypes.c_uint32(0)
        status = find_rsrc(ctypes.c_uint32(0), ctypes.byref(count))
        if status < 0:
            return {'devices': [], 'error': _visa_error(prefix + 'findRsrc', status)}

        devices = []
        errors = []
        for index in range(count.value):
            resource_buf, device = _read_meter_resource(get_rsrc_name, get_rsrc_info, index, errors)
            if device is None:
                continue
            device.update({
                'available': False,
                'in_use_by_other': True,
                'sensor_name': None,
                'sensor_serial': None,
                'sensor_type': None,
                'sensor_type_label': None,
                'is_energy_sensor': False,
                'init_status': None,
                'init_status_hex': None,
                'status_label': '被其他程序占用（如 Thorlabs OPM）',
            })

            session = ctypes.c_uint32(0)
            session_open = False
            init_status = init(resource_buf, ctypes.c_uint16(0), ctypes.c_uint16(0),
                              ctypes.byref(session))
            if init_status >= 0:
                session_open = True
                device['available'] = True
                device['in_use_by_other'] = False
                device['init_status'] = init_status
                device['status_label'] = '空闲可用'
                try:
                    sensor_name_buf = ctypes.create_string_buffer(256)
                    sensor_serial_buf = ctypes.create_string_buffer(256)
                    sensor_message_buf = ctypes.create_string_buffer(256)
                    sensor_type = ctypes.c_int16(0)
                    sensor_subtype = ctypes.c_int16(0)
                    sensor_flags = ctypes.c_int16(0)
                    sensor_status = get_sensor_info(session, sensor_name_buf, sensor_serial_buf,
                                                    sensor_message_buf, ctypes.byref(sensor_type),
                                                    ctypes.byref(sensor_subtype), ctypes.byref(sensor_flags))
                    if sensor_status < 0:
                        device['status_label'] = _visa_error('getSensorInfo', sensor_status, device['resource_name'])
                    else:
                        sensor_name = _text(sensor_name_buf.value)
                        type_value, _, type_label, is_energy = _sensor_type_fields(
                            sensor_type.value, sensor_flags.value, sensor_name)
                        device.update({
                            'sensor_name': sensor_name,
                            'sensor_serial': _text(sensor_serial_buf.value),
                            'sensor_type': type_value,
                            'sensor_type_label': type_label,
                            'is_energy_sensor': is_energy,
                        })
                except Exception as error:
                    device['status_label'] = f'探头信息读取异常：{type(error).__name__}'
                try:
                    device['hardware'] = _read_optional_hw(lib, prefix, session) or {}
                except Exception:
                    device['hardware'] = {}
                finally:
                    if session_open:
                        close(session)
                        session_open = False
            else:
                device['init_status'] = init_status
                device['init_status_hex'] = '0x%08X' % (init_status & 0xFFFFFFFF)
                busy_code = init_status & 0xFFFFFFFF
                in_use_by_other = busy_code in (0xBFFF0072, 0xBFFF000F)
                device['in_use_by_other'] = in_use_by_other
                device['status_label'] = _visa_error('init', init_status, device['resource_name'])
            devices.append(device)

        return {'devices': devices, 'error': '；'.join(errors) if errors and not devices else None}
    finally:
        if added_dir is not None and hasattr(added_dir, 'close'):
            try:
                added_dir.close()
            except Exception:
                pass


def run_thorlabs_probe_subprocess(dll_path, runner=subprocess.run, timeout=8, arch='x64', bridge_exe=None):
    """受限子进程隔离探针：原生 DLL 崩溃不会拖垮 server.py。

    arch='x64'：Python 直连 TLPMX_64.dll；arch='x86'：经 32 位桥接程序枚举。
    串行化探测防止并发争抢设备；超时强制 kill 防孤儿进程。
    """
    if arch == 'x86':
        exe = Path(bridge_exe) if bridge_exe else _DEFAULT_ENERGYMETER_BRIDGE_EXE
        if not exe.is_file():
            return {'ok': False, 'error': '缺少 32 位 Thorlabs 能量计桥接程序 SimLIBS.EnergyMeterBridge.exe', 'devices': []}
        command = [str(exe), '--probe', str(dll_path)]
        cwd = str(Path(dll_path).parent) if Path(dll_path).parent.is_dir() else None
    else:
        command = [sys.executable, '-B', str(Path(__file__).resolve()), '--probe', str(dll_path)]
        cwd = None
    if runner is subprocess.run:
        with _PROBE_LOCK:
            proc = None
            try:
                proc = subprocess.Popen(command, cwd=cwd, close_fds=True,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        stdin=subprocess.DEVNULL,
                                        creationflags=subprocess.CREATE_NO_WINDOW)
                out_bytes, err_bytes = proc.communicate(timeout=timeout)
                stdout = (out_bytes or b'').decode('utf-8', 'replace')
                stderr = (err_bytes or b'').decode('utf-8', 'replace')
                completed = SimpleNamespace(returncode=proc.returncode, stdout=stdout,
                                           stderr=stderr)
            except subprocess.TimeoutExpired:
                if proc is not None:
                    try:
                        proc.kill()
                        proc.wait(timeout=3)
                    except Exception:
                        pass
                return {'ok': False, 'error': '探测子进程超时（可能 DLL 初始化阻塞）', 'devices': []}
            except Exception as error:
                if proc is not None:
                    try:
                        proc.kill()
                        proc.wait(timeout=3)
                    except Exception:
                        pass
                return {'ok': False, 'error': f'探测子进程启动失败：{type(error).__name__}: {error}', 'devices': []}
    else:
        try:
            completed = runner(command, capture_output=True, text=True, encoding='utf-8',
                              timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired:
            return {'ok': False, 'error': '探测子进程超时（可能 DLL 初始化阻塞）', 'devices': []}
        except Exception as error:
            return {'ok': False, 'error': f'探测子进程启动失败：{type(error).__name__}', 'devices': []}
    if getattr(completed, 'returncode', 1) != 0:
        stdout_text = str(getattr(completed, 'stdout', '') or '')
        stderr_text = str(getattr(completed, 'stderr', '') or '').strip()
        # Try parsing stdout JSON for bridge error details first
        try:
            payload_err = json.loads(stdout_text)
            if isinstance(payload_err, dict) and payload_err.get('error'):
                return {'ok': False, 'error': f'探测子进程退出码非零：{payload_err["error"]}', 'devices': []}
        except (ValueError, TypeError):
            pass
        # Merge stderr and stdout for full error detail
        detail = (stderr_text + (' ' + stdout_text.strip() if stdout_text.strip() else '')).strip()
        return {'ok': False, 'error': f'探测子进程退出码非零：{detail[:300] or "无输出"}', 'devices': []}
    try:
        payload = json.loads(str(getattr(completed, 'stdout', '') or ''))
    except (ValueError, TypeError):
        return {'ok': False, 'error': '探测子进程输出无法解析', 'devices': []}
    if not isinstance(payload, dict):
        return {'ok': False, 'error': '探测子进程输出格式错误', 'devices': []}
    return {'ok': True, 'error': payload.get('error'), 'devices': payload.get('devices') or []}


def _available_devices(devices):
    return [item for item in devices if item.get('available')]


def _no_probe_hint(device):
    if device.get('sensor_name'):
        return ''
    return '未识别到探头，请确认 ES220C 已连接'


# Known sensor nominal specs for fallback when hardware getters are unavailable
_SENSOR_NOMINAL = {
    'ES220C': {'wl_min': 185, 'wl_max': 25000, 'range_min': 1e-4, 'range_max': 2.0, 'unit': 'J', 'mode': 'energy'},
    'ES111C': {'wl_min': 185, 'wl_max': 25000, 'range_min': 1e-5, 'range_max': 0.15, 'unit': 'J', 'mode': 'energy'},
    'ES245C': {'wl_min': 185, 'wl_max': 25000, 'range_min': 1e-4, 'range_max': 2.0, 'unit': 'J', 'mode': 'energy'},
    'S120C': {'wl_min': 400, 'wl_max': 1100, 'range_min': 5e-8, 'range_max': 0.05, 'unit': 'W', 'mode': 'power'},
    'S121C': {'wl_min': 400, 'wl_max': 1100, 'range_min': 5e-8, 'range_max': 0.05, 'unit': 'W', 'mode': 'power'},
    'S130C': {'wl_min': 400, 'wl_max': 1100, 'range_min': 5e-8, 'range_max': 0.05, 'unit': 'W', 'mode': 'power'},
    'S401C': {'wl_min': 190, 'wl_max': 20000, 'range_min': 5e-8, 'range_max': 0.5, 'unit': 'W', 'mode': 'power'},
    'S425C': {'wl_min': 190, 'wl_max': 20000, 'range_min': 5e-8, 'range_max': 0.5, 'unit': 'W', 'mode': 'power'},
}

# Common laser wavelengths for quick-select
_COMMON_WAVELENGTHS = [266, 355, 532, 633, 635, 808, 1064, 1550]

# 用户指定的四个固定波长预设（经探头实际范围筛选后暴露）
_PRESET_WAVELENGTHS = [193, 532, 633, 1064]

# 能量计四档标称量程（ES220C：6.8 mJ / 68 mJ / 680 mJ / 6.8 J；实际输入值以设备回读为准）
_ES220C_RANGE_STEPS_J = [6.8e-3, 68e-3, 0.68, 6.8]

# 首次监控默认触发阈值（%）
_DEFAULT_TRIGGER_THRESHOLD = 10.0


def _trim_number(value):
    number = float(value)
    return str(int(number)) if number.is_integer() else str(number)


def _format_range_label(value, unit):
    """Format a range value as a human-readable label."""
    if unit == 'J':
        if value >= 1.0:
            return f'{_trim_number(value)} J'
        elif value >= 1e-3:
            return f'{_trim_number(value * 1e3)} mJ'
        elif value >= 1e-6:
            return f'{_trim_number(value * 1e6)} µJ'
        else:
            return f'{value * 1e9:.0f} nJ'
    else:  # W
        if value >= 1.0:
            return f'{_trim_number(value)} W'
        elif value >= 1e-3:
            return f'{_trim_number(value * 1e3)} mW'
        elif value >= 1e-6:
            return f'{_trim_number(value * 1e6)} µW'
        else:
            return f'{value * 1e9:.0f} nW'


def _gen_range_options(rng_min, rng_max, unit):
    """Generate 1-2-5 decimal range options aligned to real min/max."""
    if not rng_min or not rng_max or rng_max <= rng_min:
        return [{'label': '自动', 'value': 'auto'}]
    # Generate 1-2-5 sequence within [min, max]
    options = []
    base = 10 ** (int(math.floor(math.log10(rng_min))) - 1)
    while base < rng_max * 10:
        for mult in [1, 2, 5]:
            val = base * mult
            if rng_min <= val <= rng_max:
                options.append({'label': _format_range_label(val, unit), 'value': val})
        base *= 10
    if not options:
        options = [{'label': _format_range_label(rng_min, unit), 'value': rng_min},
                   {'label': _format_range_label(rng_max, unit), 'value': rng_max}]
    # Add auto option
    options.insert(0, {'label': '自动', 'value': 'auto'})
    return options


def build_device_presets(device):
    """Build structured presets from real hardware values + sensor knowledge table."""
    return _build_device_presets(device)


def _energy_range_options(sensor_name, rng_min, rng_max, unit='J'):
    """能量计量程选项。

    ES220C：仅四档标称标签（6.8 mJ / 68 mJ / 680 mJ / 6.8 J），不含自动。
    其他能量探头：保留自动 + 通用档位。
    """
    name = (sensor_name or '').upper()
    if name == 'ES220C':
        options = []
        for step in _ES220C_RANGE_STEPS_J:
            options.append({'label': _format_range_label(step, unit), 'value': step})
        return options
    # 其他能量探头：保留自动 + 通用档位
    options = [{'label': '自动', 'value': 'auto'}]
    if rng_min and rng_max:
        for step in _gen_range(rng_min, rng_max, unit):
            options.append({'label': _format_range_label(step, unit), 'value': step})
    return options


def _build_device_presets(device):
    sensor_name = device.get('sensor_name') or ''
    is_energy = device.get('is_energy_sensor', False)
    hw = device.get('hardware') or {}

    # Determine mode
    mode = hw.get('measurement_mode')
    if not mode:
        mode = 'energy' if is_energy else 'power'
    unit = hw.get('range_unit')
    if not unit:
        unit = 'J' if mode == 'energy' else 'W'

    # Wavelength
    wl_cur = hw.get('wavelength_nm')
    wl_min = hw.get('wavelength_min_nm')
    wl_max = hw.get('wavelength_max_nm')
    if wl_min is None or wl_max is None:
        nominal = _SENSOR_NOMINAL.get(sensor_name.upper())
        if nominal:
            wl_min = nominal['wl_min']
            wl_max = nominal['wl_max']
    if wl_cur is None:
        # Pick a reasonable default within range
        if wl_min and wl_max:
            wl_cur = 532.0 if 532 >= wl_min and 532 <= wl_max else (wl_min + wl_max) / 2
        else:
            wl_cur = 1064.0

    # Range
    rng_cur = hw.get('range_current')
    rng_min = hw.get('range_min')
    rng_max = hw.get('range_max')
    if rng_min is None or rng_max is None:
        nominal = _SENSOR_NOMINAL.get(sensor_name.upper())
        if nominal:
            rng_min = nominal['range_min']
            rng_max = nominal['range_max']
            if rng_cur is None:
                rng_cur = rng_min

    # Display unit
    if unit == 'J':
        display_unit = 'mJ' if (rng_max or 0) >= 1e-3 else ('µJ' if (rng_max or 0) >= 1e-6 else 'J')
    else:
        display_unit = 'mW' if (rng_max or 0) >= 1e-3 else ('µW' if (rng_max or 0) >= 1e-6 else 'W')

    # Wavelength options
    # 四个固定预设（193/532/633/1064）经实际范围筛选；保留其余常用波长供自由输入
    wl_options = [w for w in _PRESET_WAVELENGTHS if wl_min and wl_max and wl_min <= w <= wl_max]
    wl_options += [w for w in _COMMON_WAVELENGTHS
                   if w not in wl_options and wl_min and wl_max and wl_min <= w <= wl_max]
    if wl_cur and wl_cur not in wl_options and wl_min and wl_max and wl_min <= wl_cur <= wl_max:
        wl_options.append(int(wl_cur))
    wl_options = sorted(set(wl_options))

    # Range options
    if mode == 'energy' and rng_min and rng_max:
        range_options = _energy_range_options(sensor_name, rng_min, rng_max)
    else:
        range_options = _gen_range_options(rng_min, rng_max, unit) if rng_min and rng_max else [{'label': '自动', 'value': 'auto'}]
    range_default = 'auto' if (hw.get('autorange') is True or rng_cur is None) else rng_cur

    # Trigger threshold
    trigger_supported = is_energy or (hw.get('trigger_threshold') is not None)
    trigger_threshold = hw.get('trigger_threshold')
    trigger_min = hw.get('trigger_threshold_min')
    trigger_max = hw.get('trigger_threshold_max')
    if trigger_threshold is None and trigger_supported:
        trigger_threshold = _DEFAULT_TRIGGER_THRESHOLD
        if trigger_min is None:
            trigger_min = 0.0
        if trigger_max is None:
            trigger_max = 100.0

    return {
        'mode': mode,
        'display_unit': display_unit,
        'wavelength_nm': round(wl_cur, 1) if wl_cur else None,
        'wavelength_min_nm': wl_min,
        'wavelength_max_nm': wl_max,
        'wavelength_options': wl_options,
        'range_options': range_options,
        'range_default': range_default,
        'trigger_supported': trigger_supported,
        'trigger_threshold': trigger_threshold,
        'trigger_min': trigger_min,
        'trigger_max': trigger_max,
        'range_min': rng_min,
        'range_max': rng_max,
    }


def probe_thorlabs_energymeter(config=None, runner=subprocess.run, bridge_exe=None):
    """Thorlabs 能量计统一诊断入口（只读，子进程隔离）。"""
    cfg = config if config is not None else ENERGYMETER_CONFIG.get_config()
    resolved = resolve_thorlabs_dll(cfg.get('dll_path'))
    if config is None and ENERGYMETER_MANAGER.is_connected():
        status = ENERGYMETER_MANAGER.status()
        device = {
            'resource_name': status.get('driver'), 'model_name': status.get('model_name'),
            'serial_number': status.get('serial_number'), 'manufacturer': 'Thorlabs',
            'available': True, 'in_use_by_other': False, 'sensor_name': status.get('sensor_name'),
            'sensor_serial': None,
            'sensor_type': 3 if status.get('mode') == 'energy' else 1,
            'sensor_type_label': '热释电脉冲能量探头' if status.get('mode') == 'energy' else '光电二极管功率探头',
            'is_energy_sensor': status.get('mode') == 'energy', 'status_label': '空闲可用',
        }
        return {
            'id': 'energymeter', 'name': '能量计（Thorlabs PM100USB）', 'state': 'ok', 'arch': 'x86',
            'ready': True, 'configured': bool(cfg.get('dll_path')), 'driver': status.get('driver'),
            'dll_path': cfg.get('dll_path'), 'dll_found': True, 'devices': [device],
            'summary': '能量计已连接并采集：%s（序列号 %s）' % (status.get('model_name') or 'PM100USB',
                                                          status.get('serial_number') or '未知'),
            'guidance': '能量计会话已建立；实时采集由 EnergyMeterManager 维护。',
            'evidence': ['EnergyMeterManager 已连接，跳过重复 --probe 枚举以避免争抢 VISA 句柄'],
            'presets': build_device_presets(device),
        }
    dll_path = resolved.get('dll_path')
    arch = resolved.get('arch')
    evidence = [
        f"驱动解析：{'找到 ' + (arch or '未知架构') + ' Thorlabs OPM DLL' if resolved['found'] else '未找到 Thorlabs OPM DLL'}",
        f"驱动架构：{'x64 64-bit（Python 直连）' if arch == 'x64' else 'x86 32-bit（经 SimLIBS.EnergyMeterBridge.exe 桥接）' if arch == 'x86' else '未知'}",
        f"候选路径：{'；'.join(resolved['candidates']) or '（无）'}",
    ]

    if resolved['configured_missing']:
        return {
            'id': 'energymeter', 'name': '能量计（Thorlabs PM100USB）', 'state': 'error', 'arch': arch,
            'ready': False, 'configured': True, 'driver': 'none', 'dll_path': cfg.get('dll_path'),
            'dll_found': False, 'devices': [], 'summary': '能量计驱动配置路径不存在',
            'guidance': '请修正已配置的 TLPMX_64.dll/TLPM_64.dll/TLPMX_32.dll 路径，或清空配置回到自动检测。',
            'evidence': evidence + [f"配置路径不存在：{cfg.get('dll_path')}"],
        }
    if resolved['arch_mismatch']:
        return {
            'id': 'energymeter', 'name': '能量计（Thorlabs PM100USB）', 'state': 'error', 'arch': arch,
            'ready': False, 'configured': bool(cfg.get('dll_path')), 'driver': 'none',
            'dll_path': cfg.get('dll_path'), 'dll_found': False, 'devices': [],
            'summary': '检测到 Thorlabs 驱动，但 PE 架构无法识别（非 x64/x86）',
            'guidance': '请确认 DLL 文件完整，或改选 Thorlabs 官方驱动目录。',
            'evidence': evidence + ['PE Machine 非 0x8664/0x014C，架构无法识别'],
        }
    if not resolved['found']:
        return {
            'id': 'energymeter', 'name': '能量计（Thorlabs PM100USB）', 'state': 'error', 'arch': arch,
            'ready': False, 'configured': False, 'driver': 'none', 'dll_path': None,
            'dll_found': False, 'devices': [], 'summary': '未检测到 Thorlabs OPM DLL',
            'guidance': '请安装 Thorlabs Optical Power Monitor 驱动/SDK，或在实验页填写 TLPMX_64.dll / TLPMX_32.dll 的完整路径。',
            'evidence': evidence,
        }

    result = run_thorlabs_probe_subprocess(dll_path, runner=runner, arch=arch, bridge_exe=bridge_exe)
    result_devices = result.get('devices') or []
    if not result.get('ok') or result.get('error'):
        return {
            'id': 'energymeter', 'name': '能量计（Thorlabs PM100USB）', 'state': 'error', 'arch': arch,
            'ready': False, 'configured': bool(cfg.get('dll_path')), 'driver': str(dll_path),
            'dll_path': str(dll_path), 'dll_found': True, 'devices': result_devices,
            'summary': f'Thorlabs 驱动加载/枚举失败：{result.get("error") or "未知原因"}',
            'guidance': '请根据失败阶段检查驱动路径、依赖和设备连接后重新检测。',
            'evidence': evidence + [f'子进程探测失败：{result.get("error")}'],
        }
    if not result_devices:
        return {
            'id': 'energymeter', 'name': '能量计（Thorlabs PM100USB）', 'state': 'error', 'arch': arch,
            'ready': False, 'configured': bool(cfg.get('dll_path')), 'driver': str(dll_path),
            'dll_path': str(dll_path), 'dll_found': True, 'devices': [],
            'summary': 'Thorlabs 驱动已就绪，但未检测到已连接的能量计',
            'guidance': '请确认 PM100USB 已通过 USB 连接且驱动识别成功；本检测为只读。',
            'evidence': evidence + ['枚举到 0 台设备'],
        }

    available = _available_devices(result_devices)
    first = available[0] if available else result_devices[0]
    model = first.get('model_name') or 'Thorlabs PM100USB'
    serial = first.get('serial_number') or '未知序列号'
    if available:
        probe_name = first.get('sensor_name') or '未识别探头'
        hint = _no_probe_hint(first)
        summary = f'已检测到 {model}（序列号 {serial}，探头 {probe_name}，可用）'
        if hint:
            summary += f'；{hint}'
        return {
            'id': 'energymeter', 'name': '能量计（Thorlabs PM100USB）', 'state': 'ok', 'arch': arch,
            'ready': True, 'configured': bool(cfg.get('dll_path')), 'driver': str(dll_path),
            'dll_path': str(dll_path), 'dll_found': True, 'devices': result_devices,
            'summary': summary,
            'guidance': '能量计连接正常；采集会话请在实验流程中按需打开，本检测不占用设备。',
            'evidence': evidence + [f'可用设备 {len(available)} 台：{serial}'],
            'presets': build_device_presets(first),
        }

    serials = '、'.join(item.get('serial_number') or '未知序列号' for item in result_devices)
    detail_lines = ['检测到设备 %d 台，但均不可用' % len(result_devices)]
    failures = []
    busy_devices = 0
    for item in result_devices:
        hex_code = item.get('init_status_hex')
        hex_part = (', init_status_hex=' + str(hex_code)) if hex_code else ''
        status = item.get('init_status')
        if isinstance(status, int) and status < 0:
            busy_devices += (status & 0xFFFFFFFF) in (0xBFFF0072, 0xBFFF000F)
            reason = _visa_error('init', status, item.get('resource_name') or '')
        else:
            busy_devices += bool(item.get('in_use_by_other'))
            reason = item.get('status_label') or '设备不可用'
        failures.append(reason)
        detail_lines.append('%s: rsrc_info_available=%s%s；%s' % (
            item.get('serial_number') or '未知序列号',
            item.get('rsrc_info_available'),
            hex_part,
            reason))
    if busy_devices == len(result_devices):
        summary = '当前被其他程序占用（如 Thorlabs OPM）'
        guidance = '请释放占用能量计的 VISA 会话后重新检测。'
    else:
        summary = '；'.join(failures)
        guidance = '请检查设备连接及对应的初始化错误后重新检测。'
    return {
        'id': 'energymeter', 'name': '能量计（Thorlabs PM100USB）', 'state': 'warning', 'arch': arch,
        'ready': False, 'configured': bool(cfg.get('dll_path')), 'driver': str(dll_path),
        'dll_path': str(dll_path), 'dll_found': True, 'devices': result_devices,
        'summary': f'已检测到 {model}（序列号 {serials}），{summary}',
        'guidance': guidance,
        'evidence': evidence + detail_lines,
    }


# ---------------- realtime acquisition manager ----------------

class EnergyMeterError(RuntimeError):

    """能量计会话/采集错误。"""


class _EnergyMeterSessionLost(EnergyMeterError):
    """桥接进程无法继续使用，已终止并回收。"""


ENERGYMETER_CLOSE_SENTINEL = object()


class _EnergyQueue:
    """有界 SSE 广播队列（maxsize=16），供 subscribe() 返回。"""

    def __init__(self, maxsize=16):
        self._q = queue.Queue(maxsize=maxsize)

    def put(self, item):
        try:
            self._q.put(item, block=False)
        except queue.Full:
            pass

    def get(self, timeout=None):
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None

    def empty(self):
        return self._q.empty()


class EnergyMeterSessionClient:
    """管理 SimLIBS.EnergyMeterBridge.exe --session <dll_path>（x86）
    或 64 位 --session-self 会话进程；请求与响应串行化，带超时与进程回收。"""

    def __init__(self, exe_path=None, dll_path=None, arch=None, timeout=5.0):
        self.exe_path = exe_path or _DEFAULT_ENERGYMETER_BRIDGE_EXE
        self.dll_path = dll_path
        self.arch = arch
        self.timeout = timeout
        self._proc = None
        self._stdin = None
        self._lines = queue.Queue()
        self._request_lock = threading.Lock()
        self._id = 0
        self._reader = None

    def start(self):
        resolved = resolve_thorlabs_dll(self.dll_path)
        dll = resolved.get('dll_path')
        arch = resolved.get('arch') or self.arch or 'x64'
        if not resolved.get('found'):
            raise EnergyMeterError('未找到 Thorlabs OPM DLL：%s' % (self.dll_path or ''))
        if arch == 'x86':
            exe = Path(self.exe_path)
            if not exe.is_file():
                raise EnergyMeterError('缺少 32 位桥接程序 %s' % exe)
            command = [str(exe), '--session', str(dll)]
        else:
            command = [sys.executable, '-B', str(Path(__file__).resolve()), '--session-self', str(dll)]
        cwd = str(Path(dll).parent) if Path(dll).parent.is_dir() else None
        try:
            self._proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, cwd=cwd,
                                         creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError as error:
            raise EnergyMeterError('会话进程启动失败：%s' % error)
        self._stdin = self._proc.stdin
        self._lines = queue.Queue()
        self._reader = threading.Thread(target=self._pump, args=(self._proc.stdout, self._lines), daemon=True)
        self._reader.start()
        return self

    def _pump(self, stdout, lines):
        try:
            with stdout:
                for raw in iter(stdout.readline, b''):
                    lines.put(raw)
        except OSError:
            pass
        finally:
            lines.put(None)

    def request(self, cmd, args=None, timeout=None):
        timeout = timeout if timeout is not None else self.timeout
        with self._request_lock:
            if self._proc is None:
                raise _EnergyMeterSessionLost(f'{cmd}：会话进程已退出')
            self._id += 1
            rid = str(self._id)
            payload = {'id': rid, 'cmd': cmd, 'args': args or {}}
            try:
                self._stdin.write((json.dumps(payload, ensure_ascii=False) + '\n').encode('utf-8'))
                self._stdin.flush()
            except (OSError, ValueError) as error:
                self._close_process(force=True)
                raise _EnergyMeterSessionLost(f'{cmd} 会话管道写入失败：{error}') from error
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                try:
                    if remaining <= 0:
                        raise queue.Empty
                    raw = self._lines.get(timeout=remaining)
                except queue.Empty:
                    self._close_process(force=True)
                    raise _EnergyMeterSessionLost(f'{cmd} 会话响应超时（{timeout}s）') from None
                if raw is None:
                    self._close_process(force=True)
                    raise _EnergyMeterSessionLost(f'{cmd}：会话进程已退出')
                try:
                    resp = json.loads(raw.decode('utf-8', 'replace'))
                except ValueError:
                    continue
                if isinstance(resp, dict):
                    if resp.get('id') is None and resp.get('error'):
                        raise EnergyMeterError(resp['error'])
                    if resp.get('id') == rid:
                        if resp.get('ok'):
                            return resp.get('data') or {}
                        # 部分/完全写入失败（ok=false）：返回完整响应供 manager 处理
                        if 'data' in resp:
                            return resp
                        raise EnergyMeterError(resp.get('error') or '未知会话错误')

    def close(self):
        with self._request_lock:
            self._close_process()

    def _close_process(self, force=False):
        proc = self._proc
        if proc is None:
            return
        if force and proc.poll() is None:
            proc.kill()
        if self._stdin is not None:
            try:
                self._stdin.close()
            except (OSError, ValueError):
                pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
        self._proc = self._stdin = None


class MockEnergyMeterClient:
    """纯单测用：可配置 mock 能量脉冲序列或超时。"""

    def __init__(self, pulses=None, open_info=None, unit='J', mode='energy'):
        self.pulses = list(pulses or [])
        self.open_info = open_info or {
            'resource_name': 'USB0::PM100USB', 'model_name': 'PM100USB',
            'serial_number': 'MOCK-SN', 'sensor_name': 'ES220C',
            'sensor_type': 3, 'sensor_type_label': '热释电脉冲能量探头',
            'is_energy_sensor': True, 'hardware': {},
        }
        self.unit = unit
        self.mode = mode
        self._idx = 0
        self._closed = False

    def start(self):
        return self

    def request(self, cmd, args=None, timeout=None):
        if cmd == 'ping':
            return {'pong': True, 'arch': 'mock'}
        if cmd == 'open':
            return dict(self.open_info)
        if cmd == 'set_params':
            return {'applied': True}
        if cmd == 'measure':
            if self._idx < len(self.pulses):
                value = self.pulses[self._idx]
                self._idx += 1
                return {'value': value, 'unit': self.unit, 'timeout': False}
            return {'value': None, 'unit': self.unit, 'timeout': True}
        if cmd == 'close':
            self._closed = True
            return {'closed': True}
        return {}

    def close(self):
        self._closed = True


def _unwrap_applied(raw):
    """桥接/x64 回执统一为 {ok,data}；取 data 作为已确认键（回读实际值）。"""
    if isinstance(raw, dict):
        if isinstance(raw.get('data'), dict):
            return dict(raw['data'])
        return dict(raw)
    return {}


class EnergyMeterManager:
    """能量计实时采集管理器：会话生命周期 + 统计 + SSE 广播。"""

    def __init__(self, client_factory=None, interval=0.03):
        self._lock = threading.RLock()
        # 释放旧会话期间允许读取状态，但新会话须等设备释放。
        self._lifecycle_lock = threading.Lock()
        # 暂停后恢复会复用会话，等上一次脉冲读取返回后再读。
        self._measure_lock = threading.Lock()
        self._client_factory = client_factory
        self._interval = interval
        self._client = None
        self._thread = None
        self._stop_event = threading.Event()
        self._deadline = None
        self._subscribers = set()
        self._values = []
        self.connected = False
        self.monitoring = False
        self.paused = False
        self.driver = None
        self.mode = 'energy'
        self.unit = 'J'
        self.display_unit = 'mJ'
        self.model_name = None
        self.serial_number = None
        self.sensor_name = None
        self.wavelength_nm = None
        self.wavelength_min_nm = None
        self.wavelength_max_nm = None
        self.range_value = 'auto'
        self.trigger_threshold = None
        self.avg_time_ms = None
        self.avg_count = 1
        self.last_value = None
        self.last_timestamp = None
        self.shot_count = 0
        self.mean = None
        self.rsd_percent = None
        self.min_value = None
        self.max_value = None
        self.history = []
        self._trend_history = deque(maxlen=300)
        # 一键采集导出用：完整无截断趋势序列（与 _trend_history 同步追加，上限 20000）。
        self._export_trend_history = deque(maxlen=20000)
        self._last_no_pulse_time = None
        self._hardware = {}
        self._collection_phase = None
        self.waiting_pulse = False
        self.last_error = None
        self._deferred_display = False
        self._deferred_buffer = []
        self._shot_meta_provider = None
        # 逐发匹配：光谱仪有效子发时间戳队列与已匹配索引。
        self._sub_shot_provider = None
        self._pending_sub_shots = []  # [(mono_ts, label, frame_idx, sub_idx)]
        self._matched_sub_shot_keys = set()  # 已匹配的 (frame_idx, sub_idx)
        self._per_shot_matching = False
        self._averages_target = 1
        self._tolerance_map_cache = None  # 缓存原始容差映射，防止匹配移除后扩大
        self._last_sub_shot_ts = None  # 最近一次被移除（已匹配）子发的时间戳，用于 i==0 的左边界
        # 一键联合采集：按顺序关联计数（0 基）与已回填的子发标签 seq_idx -> label
        self._seq_idx = 0
        self._seq_labels = {}

    def _reset_stats(self):
        self._values = []
        self.shot_count = 0
        self.mean = None
        self.rsd_percent = None
        self.min_value = None
        self.max_value = None
        self.last_value = None
        self.last_timestamp = None
        self.history = []
        self._trend_history.clear()
        self._export_trend_history.clear()
        self._last_no_pulse_time = None
        self._collection_phase = None
        self._seq_idx = 0
        self._seq_labels = {}

    def _history_point(self, value, timestamp):
        point = {'value': value, 'timestamp': timestamp, 'index': self.shot_count}
        if self._collection_phase:
            point['phase'] = self._collection_phase
        return point

    def _broadcast(self):
        status = self.status()
        dead = []
        for q in list(self._subscribers):
            try:
                q.put(status)
            except Exception:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    def status(self):
        with self._lock:
            return {
                'connected': self.connected, 'monitoring': self.monitoring, 'paused': self.paused,
                'driver': self.driver, 'mode': self.mode, 'unit': self.unit, 'display_unit': self.display_unit,
                'model_name': self.model_name, 'serial_number': self.serial_number, 'sensor_name': self.sensor_name,
                'wavelength_nm': self.wavelength_nm, 'range_value': self.range_value, 'trigger_threshold': self.trigger_threshold,
                'avg_time_ms': self.avg_time_ms, 'avg_count': self.avg_count,
                'last_value': self.last_value, 'last_timestamp': self.last_timestamp, 'shot_count': self.shot_count,
                'mean': self.mean, 'rsd_percent': self.rsd_percent, 'min_value': self.min_value, 'max_value': self.max_value,
                'history': list(self.history), 'waiting_pulse': self.waiting_pulse, 'last_error': self.last_error,
                'trend_history': list(self._trend_history),
                'hardware': dict(self._hardware),
            }

    def get_export_history(self):
        """一键采集导出用：返回完整无截断趋势序列副本（含无脉冲 0 点与真实脉冲）。"""
        with self._lock:
            return list(self._export_trend_history)

    def subscribe(self):
        q = _EnergyQueue()
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subscribers.discard(q)

    def is_connected(self):
        with self._lock:
            return self.connected

    def _open_client(self):
        if self._client_factory is not None:
            client = self._client_factory(None, None)
        else:
            cfg = ENERGYMETER_CONFIG.get_config()
            resolved = resolve_thorlabs_dll(cfg.get('dll_path'))
            dll = resolved.get('dll_path')
            arch = resolved.get('arch')
            if not resolved.get('found'):
                raise EnergyMeterError('未找到 Thorlabs OPM DLL')
            if arch == 'x86':
                client = EnergyMeterSessionClient(dll_path=dll, arch='x86')
            else:
                client = EnergyMeterSessionClient(dll_path=dll, arch='x64')
        client.start()
        try:
            info = client.request('open')
        except Exception:
            client.close()
            raise
        return client, info

    def start(self, wavelength_nm=None, range_value=None, trigger_threshold=None, mode=None,
              avg_time_ms=None, avg_count=None, duration_s=None, defer_display=False,
              clear_history=False):
        if duration_s is not None:
            try:
                if isinstance(duration_s, bool) or not isinstance(duration_s, (int, float)):
                    raise ValueError
                duration_s = float(duration_s)
                if not math.isfinite(duration_s) or duration_s <= 0:
                    raise ValueError
            except (ValueError, OverflowError):
                raise EnergyMeterError('duration_s 必须为有限正数（秒）') from None
        with self._lifecycle_lock:
            if self.monitoring or (self._thread is not None and self._thread.is_alive()):
                self._stop_event.set()
                self.monitoring = False
                old_thread = self._thread
                if old_thread is not None and old_thread.is_alive():
                    old_thread.join(timeout=1.5)
        with self._lifecycle_lock, self._lock:
            was_connected = self.connected
            hw = getattr(self, '_hardware', None) or {}
            threshold_supported = hw.get('trigger_threshold') is not None or hw.get('trigger_threshold_min') is not None
            if not self.connected:
                try:
                    client, info = self._open_client()
                except Exception as error:
                    self.last_error = str(error)
                    self._broadcast()
                    raise EnergyMeterError(self.last_error)
                self._client = client
                self.connected = True
                self.last_error = None
                self.driver = info.get('resource_name') or 'thorlabs'
                self.model_name = info.get('model_name')
                self.serial_number = info.get('serial_number')
                self.sensor_name = info.get('sensor_name')
                if info.get('is_energy_sensor'):
                    self.mode = 'energy'
                    self.unit = 'J'
                    self.display_unit = 'mJ'
                else:
                    self.mode = 'power'
                    self.unit = 'W'
                    self.display_unit = 'mW'
                hw = info.get('hardware') or {}
                self._hardware = dict(hw)
                threshold_supported = hw.get('trigger_threshold') is not None or hw.get('trigger_threshold_min') is not None
                if hw.get('wavelength_nm') is not None:
                    self.wavelength_nm = hw['wavelength_nm']
                self.wavelength_min_nm = hw.get('wavelength_min_nm')
                self.wavelength_max_nm = hw.get('wavelength_max_nm')
                if hw.get('range_current') is not None:
                    self.range_value = hw['range_current']
                # 首次开始：未显式给阈值且支持阈值时，默认 10% 真实下发（即使设备报旧值）
                # 状态只在读回确认后写入；拒绝时不标为 10%
                if hw.get('trigger_threshold') is not None:
                    self.trigger_threshold = hw['trigger_threshold']
                if hw.get('avg_time_ms') is not None:
                    self.avg_time_ms = hw.get('avg_time_ms')
                if hw.get('avg_count') is not None:
                    self.avg_count = hw.get('avg_count')
            if wavelength_nm is not None:
                try:
                    w = float(wavelength_nm)
                except (TypeError, ValueError):
                    raise EnergyMeterError('波长必须为数字')
                if w <= 0:
                    raise EnergyMeterError('波长必须 > 0')
                wl_min = getattr(self, 'wavelength_min_nm', None)
                wl_max = getattr(self, 'wavelength_max_nm', None)
                if wl_min is not None and wl_max is not None and not (wl_min <= w <= wl_max):
                    raise EnergyMeterError(
                        f'波长 {w:.1f} nm 超出探头范围 {wl_min:.0f}~{wl_max:.0f} nm，请调整波长或更换探头')
                wavelength_nm = w
            params = {}
            if wavelength_nm is not None:
                params['wavelength_nm'] = wavelength_nm
            if range_value is not None:
                params['range_value'] = range_value
            # 显式阈值优先；仅首次开始时设备支持阈值则用默认 10% 下发（状态待读回确认）
            if trigger_threshold is not None:
                params['trigger_threshold'] = trigger_threshold
            elif not was_connected and threshold_supported:
                params['trigger_threshold'] = _DEFAULT_TRIGGER_THRESHOLD
            if avg_time_ms is not None:
                params['avg_time_ms'] = avg_time_ms
            if avg_count is not None:
                params['avg_count'] = avg_count
            self._set_params(params, self.mode if mode is None else mode)
            self.last_error = None  # 成功更新/重试清除旧参数错误
            # 逐发匹配校验：硬件回读后检查实际 mode 和 avg_count
            if defer_display and (self.mode == 'power' or self.avg_count > 1):
                self.monitoring = False
                self._broadcast()
                raise EnergyMeterError(
                    '仅支持逐发能量模式（mode=energy, avg_count=1）；'
                    '功率模式或硬件平均大于1不支持逐发匹配')
            if defer_display:
                # 静默门控：立即开启硬件监控，但对外不显示任何数据
                self._deferred_display = True
                self._deferred_buffer.clear()
                duration_s = None
            if clear_history:
                preserved_phase = self._collection_phase
                self._reset_stats()
                self.waiting_pulse = False
                # 清逐发匹配状态
                self._per_shot_matching = False
                self._pending_sub_shots = []
                self._matched_sub_shot_keys = set()
                self._tolerance_map_cache = None
                self._last_sub_shot_ts = None
                # 保留调用方（如一键采集）预设的采集阶段标记，避免清历史后丢失 pre_roll
                if preserved_phase is not None:
                    self._collection_phase = preserved_phase
            if not self.monitoring or duration_s is not None or self._deadline is not None:
                self._stop_event.set()
                stop_event = self._stop_event = threading.Event()
                self.monitoring = True
                self.paused = False
                self.waiting_pulse = False
                self._last_no_pulse_time = None
                deadline = self._deadline = None if duration_s is None else time.monotonic() + duration_s
                self._thread = threading.Thread(
                    target=self._run, args=(self._client, self.mode, stop_event, deadline), daemon=True)
                self._thread.start()
                if deadline is not None:
                    threading.Thread(target=self._wait_for_deadline,
                                     args=(stop_event, deadline), daemon=True).start()
            self._broadcast()

        return self.status()

    def set_shot_meta_provider(self, provider):
        """注册一键联合采集脉冲元数据回调（线程安全）；None 解绑。"""
        with self._lock:
            self._shot_meta_provider = provider

    def set_sub_shot_provider(self, provider, averages_target=None):
        """注册光谱仪有效子发提供者（线程安全）；None 解绑。
        provider() 返回 [(mono_ts, label, frame_idx, sub_idx), ...] 新子发列表。
        averages_target: 每帧平均子发数，用于容量扩展和容差计算。"""
        with self._lock:
            self._sub_shot_provider = provider
            if averages_target is not None:
                try:
                    self._averages_target = max(1, int(averages_target))
                except (ValueError, TypeError):
                    pass

    def _read_shot_meta(self):
        """安全读取元数据回调；任何异常都不影响能量采样。"""
        with self._lock:
            provider = self._shot_meta_provider
        if provider is None:
            return None
        try:
            meta = provider()
        except Exception:
            return None
        return meta if isinstance(meta, dict) else None

    def _promote_deferred_shot(self, value, iso_ts, meta):
        """把静默缓冲中的一条脉冲按正常逻辑提升为可见历史点。"""
        self._values.append(float(value))
        self.shot_count = len(self._values)
        self.last_value = float(value)
        self.last_timestamp = iso_ts
        self.min_value = min(self._values)
        self.max_value = max(self._values)
        if self._values:
            self.mean = sum(self._values) / len(self._values)
            if self.shot_count >= 2 and self.mean != 0:
                var = sum((v - self.mean) ** 2 for v in self._values) / (len(self._values) - 1)
                std = math.sqrt(var)
                self.rsd_percent = abs(std / self.mean) * 100.0
        point = self._history_point(self.last_value, self.last_timestamp)
        if meta:
            for key, item in meta.items():
                if item is not None:
                    point[key] = item
        self.history.append(point)
        self._trend_history.append(point)
        self._export_trend_history.append(point)
        if len(self.history) > 500:
            self.history = self.history[-500:]

    def _promote_sequential_shot(self, value, iso_ts, meta, label=None):
        """一键联合采集：按顺序把一条真实脉冲提升为可见历史点，永不丢弃。
        seq_idx 为 0 基顺序计数；spec_frame_index / spec_sub_shot_index 由
        averages_target 推导，match_basis 固定为 'sequence'。"""
        with self._lock:
            seq_idx = self._seq_idx
            self._seq_idx += 1
            n = max(1, int(self._averages_target))
            shot_meta = dict(meta) if meta else {}
            shot_meta['one_click'] = True
            shot_meta['spec_frame_index'] = seq_idx // n + 1
            shot_meta['spec_sub_shot_index'] = seq_idx % n + 1
            shot_meta['match_basis'] = 'sequence'
            shot_meta['seq_index'] = seq_idx
            if label is not None:
                shot_meta['spec_label'] = label
            elif meta is not None and meta.get('spec_label') is not None:
                shot_meta['spec_label'] = meta['spec_label']
            self._promote_deferred_shot(float(value), iso_ts, shot_meta)
            self._broadcast()

    def _promote_buffered_first_frame(self, trigger_mono, shot_meta, sync_window_s, lead_s=0.05):
        """首帧放行：把静默缓冲中属于首帧的脉冲按时间顺序提升为可见历史点。
        静默期只有真实首帧脉冲（可能略微早于首帧触发点）会进入缓冲；按时间顺序
        取最近 averages_target 条提升，更早的陈旧静默脉冲直接丢弃，避免误归属。"""
        trigger_mono = time.monotonic() if trigger_mono is None else float(trigger_mono)
        del sync_window_s, lead_s
        with self._lock:
            buf = sorted(self._deferred_buffer, key=lambda x: x[0])
            self._deferred_buffer = []
            for (mono_ts, value, iso_ts) in buf[-max(1, int(self._averages_target)):]:
                self._promote_sequential_shot(value, iso_ts, shot_meta)

    def _backfill_seq_labels(self):
        """把已到达但尚未回填到历史点的子发标签补上（不丢弃、不延迟脉冲记录）。"""
        changed = False
        for point in self.history:
            if point.get('match_basis') == 'sequence' and 'seq_index' in point:
                label = self._seq_labels.get(point['seq_index'])
                if label is not None and not point.get('spec_label'):
                    point['spec_label'] = label
                    changed = True
        return changed

    def _ensure_tolerance_map(self):
        """确保容差映射已缓存：每次新子发进来按原邻居更新容差（同键只收紧不能放宽）。"""
        if self._tolerance_map_cache is not None:
            return self._tolerance_map_cache
        all_sorted = sorted(self._pending_sub_shots, key=lambda x: x[0])
        self._tolerance_map_cache = {}
        for i, (ts, label, frame_idx, sub_idx) in enumerate(all_sorted):
            if i > 0:
                left_diff = ts - all_sorted[i-1][0]
            elif self._last_sub_shot_ts is not None and ts > self._last_sub_shot_ts:
                left_diff = ts - self._last_sub_shot_ts
            else:
                left_diff = float('inf')
            right_diff = all_sorted[i+1][0] - ts if i < len(all_sorted)-1 else float('inf')
            half_spacing = min(left_diff, right_diff) / 2.0
            self._tolerance_map_cache[(frame_idx, sub_idx)] = half_spacing
        return self._tolerance_map_cache

    def _update_tolerance_map(self):
        """新子发到达后更新容差映射：同键只收紧不能放宽，新键按邻居计算。"""
        # 新子发已 append 到 _pending_sub_shots，直接用当前列表
        all_shots = list(self._pending_sub_shots)
        all_sorted = sorted(all_shots, key=lambda x: x[0])
        new_map = {}
        for i, (ts, label, frame_idx, sub_idx) in enumerate(all_sorted):
            if i > 0:
                left_diff = ts - all_sorted[i-1][0]
            elif self._last_sub_shot_ts is not None and ts > self._last_sub_shot_ts:
                left_diff = ts - self._last_sub_shot_ts
            else:
                left_diff = float('inf')
            right_diff = all_sorted[i+1][0] - ts if i < len(all_sorted)-1 else float('inf')
            half_spacing = min(left_diff, right_diff) / 2.0
            new_map[(frame_idx, sub_idx)] = half_spacing
        # 同键只收紧不能放宽
        if self._tolerance_map_cache is not None:
            for key, val in self._tolerance_map_cache.items():
                if key in new_map:
                    new_map[key] = min(new_map[key], val)
        self._tolerance_map_cache = new_map

    def _find_unique_match(self, energy_ts, tolerance_map=None):
        """共享匹配算法：在未匹配子发中找容差内唯一匹配。
        容差 = min(250ms, 半间距)，严格小于半间距。双向歧义拒配。
        返回 (ts, label, frame_idx, sub_idx, diff) 或 None。"""
        candidates = []
        for ts, label, frame_idx, sub_idx in self._pending_sub_shots:
            key = (frame_idx, sub_idx)
            if key in self._matched_sub_shot_keys:
                continue
            candidates.append((ts, label, frame_idx, sub_idx))
        if not candidates:
            return None
        if tolerance_map is None:
            tolerance_map = self._ensure_tolerance_map()
        within = []
        for ts, label, frame_idx, sub_idx in candidates:
            diff = abs(energy_ts - ts)
            half_spacing = tolerance_map.get((frame_idx, sub_idx), float('inf'))
            if diff <= _PER_SHOT_MAX_TOLERANCE_S and diff < half_spacing:
                within.append((ts, label, frame_idx, sub_idx, diff))
        if len(within) == 1:
            return within[0]
        return None

    def _match_and_promote(self, value, now_mono, meta=None):
        """逐发匹配：将能量读数匹配到唯一未匹配的光谱子发。
        容差上限45ms且小于相邻触发间距的一半。双向歧义拒配。
        未匹配则缓冲等待。由测量线程调用，不调 provider。"""
        iso_ts = datetime.now().isoformat()
        promoted = False
        with self._lock:
            # 用共享算法找唯一匹配（使用缓存容差映射）
            tolerance_map = self._ensure_tolerance_map()
            match = self._find_unique_match(now_mono, tolerance_map)
            if match is not None:
                ts, label, frame_idx, sub_idx, diff = match
                self._pending_sub_shots.remove((ts, label, frame_idx, sub_idx))
                self._matched_sub_shot_keys.add((frame_idx, sub_idx))
                if self._last_sub_shot_ts is None or ts > self._last_sub_shot_ts:
                    self._last_sub_shot_ts = ts
                shot_meta = dict(meta) if meta else {}
                shot_meta.update({'one_click': True, 'spec_frame_index': frame_idx,
                                 'spec_sub_shot_index': sub_idx,
                                 'spec_label': label,
                                 'match_basis': 'time_estimate', 'match_diff_s': diff})
                if meta and meta.get('spec_run_id') is not None:
                    shot_meta['spec_run_id'] = meta['spec_run_id']
                self._promote_deferred_shot(value, iso_ts, shot_meta)
                promoted = True
            else:
                # 无匹配或多于一个候选（歧义）：缓冲读数
                self._deferred_buffer.append((now_mono, float(value), iso_ts))
                max_buf = max(128, self._averages_target * 8)
                if len(self._deferred_buffer) > max_buf:
                    self._deferred_buffer.pop(0)
        return promoted

    def _match_buffered_to_sub_shots(self, meta=None):
        """用新到达的子发匹配缓冲中的未匹配能量读数（唯一匹配）。"""
        any_promoted = False
        # 使用缓存的容差映射（基于原始子发列表，移除前计算，固定不变）
        tolerance_map = self._ensure_tolerance_map()
        remaining = []
        # 双向统计：每个子发有多少能量读数在容差内
        sub_shot_energies = {}  # (frame_idx, sub_idx) -> list of (buffer_idx, diff)
        for item_idx, (item_ts, item_value, item_iso) in enumerate(self._deferred_buffer):
            for ts, label, frame_idx, sub_idx in self._pending_sub_shots:
                key = (frame_idx, sub_idx)
                if key in self._matched_sub_shot_keys:
                    continue
                half_spacing = tolerance_map.get(key, float('inf'))
                diff = abs(item_ts - ts)
                if diff <= _PER_SHOT_MAX_TOLERANCE_S and diff < half_spacing:
                    if key not in sub_shot_energies:
                        sub_shot_energies[key] = []
                    sub_shot_energies[key].append((item_idx, diff))
        for item_idx, (mono_ts, value, iso_ts) in enumerate(self._deferred_buffer):
            match = self._find_unique_match(mono_ts, tolerance_map)
            if match is not None:
                ts, label, frame_idx, sub_idx, diff = match
                # 双向歧义：子发有多个能量读数在容差内，一律拒绝，禁止用两倍时差猜
                if len(sub_shot_energies.get((frame_idx, sub_idx), [])) > 1:
                    match = None  # 双向歧义拒绝
            if match is not None:
                ts, label, frame_idx, sub_idx, diff = match
                self._pending_sub_shots.remove((ts, label, frame_idx, sub_idx))
                self._matched_sub_shot_keys.add((frame_idx, sub_idx))
                if self._last_sub_shot_ts is None or ts > self._last_sub_shot_ts:
                    self._last_sub_shot_ts = ts
                shot_meta = dict(meta) if meta else {}
                shot_meta.update({'one_click': True, 'spec_frame_index': frame_idx,
                                 'spec_sub_shot_index': sub_idx,
                                 'spec_label': label,
                                 'match_basis': 'time_estimate', 'match_diff_s': diff})
                if meta and meta.get('spec_run_id') is not None:
                    shot_meta['spec_run_id'] = meta['spec_run_id']
                self._promote_deferred_shot(value, iso_ts, shot_meta)
                any_promoted = True
            else:
                remaining.append((mono_ts, value, iso_ts))
        self._deferred_buffer = remaining
        return any_promoted

    def sync_sub_shots(self, shot_meta=None):
        """主动撮合：锁内抓 stop_event/provider，回调返回后锁内再查 identity 和非停止才接纳。"""
        # 非静默顺序关联：补标 waiting_spectrum 期间遗留的未归属 pre_roll 真实脉冲
        if self._per_shot_matching and not self._deferred_display:
            self._backfill_pre_roll_sequential(time.monotonic(), shot_meta, 0.5)
        with self._lock:
            stop_event = self._stop_event
            provider = self._sub_shot_provider
        if provider is None or stop_event.is_set():
            return False
        try:
            new_shots = provider()
        except Exception:
            new_shots = []
        if not isinstance(new_shots, list):
            new_shots = []
        promoted = False
        with self._lock:
            # 回调返回后核对：stop_event 未被更换且未停止，provider 仍是同一个
            if self._stop_event is not stop_event or self._stop_event.is_set() or self._sub_shot_provider is not provider:
                return False
            if self._per_shot_matching:
                # 一键按顺序关联：记录新子发标签并回填已提升的历史点
                n = max(1, int(self._averages_target))
                for shot in new_shots:
                    if isinstance(shot, (list, tuple)) and len(shot) >= 4:
                        _ts, label, frame_idx, sub_idx = shot[:4]
                        try:
                            g = (int(frame_idx) - 1) * n + (int(sub_idx) - 1)
                        except (TypeError, ValueError):
                            continue
                        if isinstance(label, str):
                            self._seq_labels[g] = label
                if self._backfill_seq_labels():
                    promoted = True
            else:
                for shot in new_shots:
                    if isinstance(shot, (list, tuple)) and len(shot) >= 4:
                        self._pending_sub_shots.append(tuple(shot[:4]))
                self._update_tolerance_map()
                if self._match_buffered_to_sub_shots(shot_meta):
                    promoted = True
        if promoted:
            self._broadcast()
        return promoted

    def start_deferred(self, wavelength_nm=None, range_value=None, trigger_threshold=None,
                       mode=None, avg_time_ms=None, avg_count=None, duration_s=None,
                       clear_history=True):
        """一键联合采集：连接并发参数、清空历史，立即开启静默监控（不显示数据）。"""
        if duration_s is not None:
            try:
                if isinstance(duration_s, bool) or not isinstance(duration_s, (int, float)):
                    raise ValueError
                duration_s = float(duration_s)
                if not math.isfinite(duration_s) or duration_s <= 0:
                    raise ValueError
            except (ValueError, OverflowError):
                raise EnergyMeterError('duration_s must be a finite positive number (seconds)') from None
        return self.start(wavelength_nm=wavelength_nm, range_value=range_value,
                          trigger_threshold=trigger_threshold, mode=mode,
                          avg_time_ms=avg_time_ms, avg_count=avg_count,
                          duration_s=duration_s, defer_display=True, clear_history=clear_history)

    def _backfill_pre_roll_sequential(self, trigger_mono, shot_meta, sync_window_s):
        """非静默启动：waiting_spectrum(pre_roll) 期间已实时写入 history 的真实脉冲，
        在首帧到达时原地补标 one_click / spec_frame_index / spec_sub_shot_index /
        match_basis='sequence' / seq_index，并补齐缺失的子发元数据。绝不删除或隐藏
        更早的 pre_roll 脉冲或 no_pulse 点。"""
        trigger_mono = time.monotonic() if trigger_mono is None else float(trigger_mono)
        window = max(0.0, float(sync_window_s))
        n = max(1, int(self._averages_target))
        with self._lock:
            candidates = []
            for point in reversed(self.history):
                if point.get('match_basis') == 'sequence':
                    continue
                if point.get('no_pulse'):
                    continue
                # 只补标 pre_roll 阶段的真实脉冲（等待首帧期间实时写入的点）
                if point.get('phase') != 'pre_roll':
                    continue
                candidates.append(point)
                if len(candidates) >= n:
                    break
            candidates.reverse()  # 时间顺序
            if not candidates:
                return
            meta = dict(shot_meta) if shot_meta else {}
            for point in candidates:
                seq_idx = self._seq_idx
                self._seq_idx += 1
                point['one_click'] = True
                point['spec_frame_index'] = seq_idx // n + 1
                point['spec_sub_shot_index'] = seq_idx % n + 1
                point['match_basis'] = 'sequence'
                point['seq_index'] = seq_idx
                for key in ('spec_run_id', 'stage_x', 'stage_y',
                            'displacement_mm', 'displacement_ch2_mm'):
                    if point.get(key) is None and meta.get(key) is not None:
                        point[key] = meta[key]
            self._broadcast()

    def release_deferred_gate(self, trigger_mono=None, shot_meta=None, sync_window_s=0.5,
                              duration_s=None, phase='stage_moving', shot_meta_provider=None):
        """首帧光谱到达时放行静默缓冲，切换为逐发匹配模式。"""
        with self._lifecycle_lock, self._lock:
            was_deferred = self._deferred_display
            self._deferred_display = False
            # 仅在光谱仪子发提供者已注册时启用逐发匹配，
            # 否则保持原有静默缓冲提升语义。
            self._per_shot_matching = self._sub_shot_provider is not None
            self._collection_phase = phase
            if shot_meta_provider is not None:
                self._shot_meta_provider = shot_meta_provider
            if duration_s is not None:
                try:
                    if isinstance(duration_s, bool) or not isinstance(duration_s, (int, float)):
                        raise ValueError
                    duration_s = float(duration_s)
                    if not math.isfinite(duration_s) or duration_s <= 0:
                        raise ValueError
                except (ValueError, OverflowError):
                    self.last_error = 'duration_s must be a finite positive number (seconds)'
                    self._broadcast()
                    raise EnergyMeterError(self.last_error) from None
                if self.monitoring and not self._stop_event.is_set():
                    self._deadline = time.monotonic() + duration_s
                    stop_event = self._stop_event
                    threading.Thread(target=self._wait_for_deadline,
                                     args=(stop_event, self._deadline), daemon=True).start()
            self._broadcast()
        # 主动撮合：锁外调 sync_sub_shots
        if self._per_shot_matching or not was_deferred:
            if was_deferred:
                # 静默门控：先提升静默缓冲中属于首帧的脉冲，再同步子发标签
                self._promote_buffered_first_frame(trigger_mono, shot_meta, sync_window_s)
            else:
                # 非静默启动：启用顺序关联并原地补标 waiting_spectrum 期间已写入的真实脉冲
                self._per_shot_matching = True
                self._backfill_pre_roll_sequential(trigger_mono, shot_meta, sync_window_s)
            self.sync_sub_shots(shot_meta)
        else:
            # 无子发提供者：仅提升窗口内最新的一条
            now_mono = time.monotonic() if trigger_mono is None else float(trigger_mono)
            window = max(0.0, float(sync_window_s))
            with self._lock:
                candidates = [item for item in self._deferred_buffer
                             if now_mono - item[0] <= window]
                self._deferred_buffer.clear()
                if candidates:
                    mono_ts, value, iso_ts = candidates[-1]
                    self._promote_deferred_shot(value, iso_ts, shot_meta)
                    self._broadcast()
        return self.status()

    def cancel_deferred_gate(self):
        """中途取消静默门控：丢弃缓冲，不向 UI 泄漏任何数据。"""
        with self._lock:
            self._deferred_display = False
            self._per_shot_matching = False
            self._pending_sub_shots = []
            self._matched_sub_shot_keys = set()
            self._tolerance_map_cache = None
            self._last_sub_shot_ts = None
            self._deferred_buffer.clear()
            self._seq_idx = 0
            self._seq_labels = {}
            self._broadcast()

        return self.status()

    def _wait_for_deadline(self, stop_event, deadline):
        # 会话读取可能正在等待脉冲，到时仍应更新监控状态。
        remaining = deadline - time.monotonic()
        while remaining > 0:
            if stop_event.wait(min(remaining, threading.TIMEOUT_MAX)):
                return
            remaining = deadline - time.monotonic()
        with self._lock:
            if not stop_event.is_set():
                self.pause()

    def _run(self, client, mode, stop_event, deadline):
        while not stop_event.is_set():
            try:
                with self._measure_lock:
                    if stop_event.is_set() or (deadline is not None and time.monotonic() >= deadline):
                        return
                    data = client.request('measure', {'mode': mode})
                    now = time.monotonic()
                    real_pulse = not bool(data.get('timeout'))
            except _EnergyMeterSessionLost as error:
                # 等待生命周期操作结束后，核对拥有的会话。旧监控可以在暂停后报告会话丢失。
                with self._lifecycle_lock, self._lock:
                    if client is self._client:
                        self._disconnect_lost_session(str(error))
                        self._broadcast()
                return
            except Exception as error:
                with self._lock:
                    if not stop_event.is_set() and (deadline is None or time.monotonic() < deadline):
                        stop_event.set()
                        self.last_error = str(error)
                        self.monitoring = False
                        self._broadcast()
                return
            # 锁外先读元数据，避免持 EnergyMeterManager._lock 回调协调器再拿光谱仪锁
            meta = None if self._deferred_display else self._read_shot_meta()
            with self._lock:
                effective_deadline = self._deadline if self._deadline is not None else deadline
                if stop_event.is_set() or (effective_deadline is not None and now >= effective_deadline):
                    return
                if data.get('timeout'):
                    if self._deferred_display:
                        # 静默门控：超时占位不得进入历史或广播
                        continue
                    waiting_changed = not self.waiting_pulse
                    self.waiting_pulse = True
                    last_no_pulse = self._last_no_pulse_time
                    added_zero = mode == 'energy' and (last_no_pulse is None or now - last_no_pulse >= 1.0)
                    if added_zero:
                        point = self._history_point(0.0, datetime.now().isoformat())
                        point['no_pulse'] = True
                        self._trend_history.append(point)
                        self._export_trend_history.append(point)
                        self._last_no_pulse_time = now
                    if waiting_changed or added_zero:
                        self._broadcast()
                else:
                    value = data.get('value')
                    if value is not None and isinstance(value, (int, float)) and math.isfinite(value):
                        if self._deferred_display or self._per_shot_matching:
                            if self._per_shot_matching:
                                # 一键按顺序关联：真实脉冲立即提升，永不缓冲/丢弃
                                self._promote_sequential_shot(
                                    float(value), datetime.now().isoformat(), meta)
                            else:
                                # 静默门控：真实脉冲只进缓冲，不写历史、不广播
                                max_buf = max(128, self._averages_target * 8)
                                if len(self._deferred_buffer) >= max_buf:
                                    del self._deferred_buffer[0]
                                self._deferred_buffer.append(
                                    (now, float(value), datetime.now().isoformat()))
                            continue
                        self.waiting_pulse = False
                        self._values.append(float(value))
                        self.shot_count = len(self._values)
                        self.last_value = float(value)
                        self.last_timestamp = datetime.now().isoformat()
                        self.min_value = min(self._values)
                        self.max_value = max(self._values)
                        if self._values:
                            self.mean = sum(self._values) / len(self._values)
                            if self.shot_count >= 2 and self.mean != 0:
                                var = sum((v - self.mean) ** 2 for v in self._values) / (len(self._values) - 1)
                                std = math.sqrt(var)
                                self.rsd_percent = abs(std / self.mean) * 100.0
                        point = self._history_point(self.last_value, self.last_timestamp)
                        if meta:
                            for key, item in meta.items():
                                if item is not None:
                                    point[key] = item
                        self.history.append(point)
                        self._trend_history.append(point)
                        self._export_trend_history.append(point)
                        if len(self.history) > 500:
                            self.history = self.history[-500:]
                        self._broadcast()
            # 仅在超时（无真实脉冲）时短暂等待，避免能量模式忙转；
            # 真实脉冲读取后 measure 已阻塞等待下一发，无需再 sleep。
            if not real_pulse:
                stop_event.wait(0.005 if mode == 'energy' else self._interval)

    def set_collection_phase(self, phase):
        """联合采集阶段标记：pre_roll / stage_moving；None 释放。
        已存历史点不被重染；新点按当前阶段标记。"""
        with self._lock:
            self._collection_phase = phase

    def pause(self):
        with self._lock:
            self._stop_event.set()
            self._deadline = None
            self.paused = True
            self.monitoring = False
            self.waiting_pulse = False
            self._broadcast()

        return self.status()

    def _detach_client(self):
        self._collection_phase = None
        self._stop_event.set()
        self._deadline = None
        self.monitoring = False
        self.paused = False
        self.waiting_pulse = False
        self.connected = False
        client, self._client = self._client, None
        self._thread = None
        return client

    def _disconnect_lost_session(self, error):
        # request 已回收桥接进程，不能再发送 close 或任何待定写入。
        self._detach_client()
        self.last_error = f'{error}；设备会话已断开'

    def stop(self):
        with self._lifecycle_lock:
            with self._lock:
                client = self._detach_client()
            if client is not None:
                try:
                    client.request('close')
                except Exception:
                    pass
                try:
                    client.close()
                except Exception:
                    pass
            with self._lock:
                self._broadcast()

        return self.status()

    def clear(self):
        with self._lock:
            self._reset_stats()
            self.waiting_pulse = False
            self._broadcast()

        return self.status()

    def update_params(self, wavelength_nm=None, range_value=None, trigger_threshold=None,
                      avg_time_ms=None, avg_count=None):
        if wavelength_nm is not None:
            try:
                w = float(wavelength_nm)
            except (TypeError, ValueError):
                raise EnergyMeterError('波长必须为数字')
            if w <= 0:
                raise EnergyMeterError('波长必须 > 0')
            wl_min = getattr(self, 'wavelength_min_nm', None)
            wl_max = getattr(self, 'wavelength_max_nm', None)
            if wl_min is not None and wl_max is not None and not (wl_min <= w <= wl_max):
                raise EnergyMeterError(
                    f'波长 {w:.1f} nm 超出探头范围 {wl_min:.0f}~{wl_max:.0f} nm，请调整波长或更换探头')
            wavelength_nm = w
        if range_value is not None:
            if isinstance(range_value, str):
                if range_value != 'auto':
                    raise EnergyMeterError('量程必须为 "auto" 或正数')
            else:
                try:
                    r = float(range_value)
                except (TypeError, ValueError):
                    raise EnergyMeterError('量程必须为 "auto" 或正数')
                if r <= 0:
                    raise EnergyMeterError('量程必须 > 0')
                range_value = r
        if trigger_threshold is not None:
            try:
                t = float(trigger_threshold)
            except (TypeError, ValueError):
                raise EnergyMeterError('阈值必须为数字')
            if not (0 < t <= 100):
                raise EnergyMeterError('阈值必须 0 < v <= 100')
            trigger_threshold = t
        if avg_time_ms is not None:
            try:
                a = float(avg_time_ms)
            except (TypeError, ValueError):
                raise EnergyMeterError('平均时间必须为数字')
            if a <= 0:
                raise EnergyMeterError('平均时间必须 > 0 ms')
            avg_time_ms = a
        if avg_count is not None:
            try:
                c = int(avg_count)
            except (TypeError, ValueError):
                raise EnergyMeterError('平均次数必须为整数')
            if not (1 <= c <= 10000):
                raise EnergyMeterError('平均次数必须 1 <= n <= 10000')
            avg_count = c
        with self._lifecycle_lock:
            with self._measure_lock:
                with self._lock:
                    params = {}
                    if wavelength_nm is not None:
                        params['wavelength_nm'] = wavelength_nm
                    if range_value is not None:
                        params['range_value'] = range_value
                    if trigger_threshold is not None:
                        params['trigger_threshold'] = trigger_threshold
                    if avg_time_ms is not None:
                        params['avg_time_ms'] = avg_time_ms
                    if avg_count is not None:
                        params['avg_count'] = avg_count
                    if self.connected and self._client is not None:
                        self._set_params(params, self.mode, _allow_recover=False)
                    else:
                        self._apply_readback(params, params)
                    self._broadcast()

        return self.status()

    @staticmethod
    def _is_visa_timeout_error(text):
        if not isinstance(text, str):
            return False
        lowered = text.lower()
        return '0xbfff0015' in lowered or 'visa 操作超时' in lowered

    def _reopen_session_locked(self):
        # Caller must hold self._lifecycle_lock.
        client = self._client
        if client is not None:
            try:
                client.request('close')
            except Exception:
                pass
            try:
                client.close()
            except Exception:
                pass
        self._client = None
        self.connected = False
        try:
            new_client, info = self._open_client()
        except Exception as error:
            self.last_error = '设备会话重连失败：%s' % error
            self._broadcast()
            raise EnergyMeterError(self.last_error) from error
        self._client = new_client
        self.connected = True
        self.last_error = None
        self.driver = info.get('resource_name') or 'thorlabs'
        self.model_name = info.get('model_name')
        self.serial_number = info.get('serial_number')
        self.sensor_name = info.get('sensor_name')
        if info.get('is_energy_sensor'):
            self.mode = 'energy'
            self.unit = 'J'
            self.display_unit = 'mJ'
        else:
            self.mode = 'power'
            self.unit = 'W'
            self.display_unit = 'mW'
        hw = info.get('hardware') or {}
        self._hardware = dict(hw)
        if hw.get('wavelength_nm') is not None:
            self.wavelength_nm = hw['wavelength_nm']
        self.wavelength_min_nm = hw.get('wavelength_min_nm')
        self.wavelength_max_nm = hw.get('wavelength_max_nm')
        if hw.get('range_current') is not None:
            self.range_value = hw['range_current']
        if hw.get('trigger_threshold') is not None:
            self.trigger_threshold = hw['trigger_threshold']
        if hw.get('avg_time_ms') is not None:
            self.avg_time_ms = hw.get('avg_time_ms')
        if hw.get('avg_count') is not None:
            self.avg_count = hw.get('avg_count')

    def _set_params(self, params, mode, _allow_recover=True):
        errors = []
        for key, value in params.items():
            args = {key: value}
            if key == 'range_value':
                args['mode'] = mode
            try:
                raw = self._client.request('set_params', args)
            except _EnergyMeterSessionLost as error:
                errors.append(f'{key}；{error}')
                self._disconnect_lost_session('；'.join(errors))
                self._broadcast()
                raise EnergyMeterError(self.last_error) from error
            except Exception as error:
                if _allow_recover and self._is_visa_timeout_error(error) and                         (self._client_factory is None or hasattr(self, '_open_client')):
                    self._reopen_session_locked()
                    return self._set_params(params, mode, _allow_recover=False)
                errors.append(f'{key} 设备读写失败：{error}')
                continue
            self._apply_readback(raw, {key: value})
            if isinstance(raw, dict) and raw.get('ok') is False:
                raw_error = raw.get('error') or '驱动返回失败'
                if _allow_recover and self._is_visa_timeout_error(raw_error) and                         (self._client_factory is None or hasattr(self, '_open_client')):
                    self._reopen_session_locked()
                    return self._set_params(params, mode, _allow_recover=False)
                errors.append(f'{key} 设备读写失败：{raw_error}')
        if errors:
            self.last_error = '；'.join(errors)
            self._broadcast()
            raise EnergyMeterError(self.last_error)


    def _apply_readback(self, applied, params):
        # applied 里出现过的键是写入后回读的实际值；
        # 旧模拟客户端 {'applied': True} 无实际键，按请求全量生效
        applied = _unwrap_applied(applied)
        confirmed = self._confirmed_applied(applied, params)
        for key, value in confirmed.items():
            if key == 'wavelength_nm': self.wavelength_nm = value
            elif key == 'range_value': self.range_value = value
            elif key == 'trigger_threshold': self.trigger_threshold = value
            elif key == 'avg_time_ms': self.avg_time_ms = value
            elif key == 'avg_count': self.avg_count = value
        if isinstance(applied, dict) and applied.get('__hardware__'):
            self._hardware.update(applied['__hardware__'])


    @staticmethod
    def _confirmed_applied(raw, params):
        # 把 set_params 回执映射为驱动确认写入的键；旧模拟客户端 {'applied': True} 按请求全量生效
        if isinstance(raw, dict):
            if any(key in raw for key in params):
                return {key: raw[key] for key in params if key in raw}
            if 'applied' in raw:
                return dict(params)
        if raw is True:
            return dict(params)
        return {}


    def shutdown(self):
        self.stop()
        with self._lock:
            for q in list(self._subscribers):
                try:
                    q.put(ENERGYMETER_CLOSE_SENTINEL)
                except Exception:
                    pass
            self._subscribers.clear()


ENERGYMETER_MANAGER = EnergyMeterManager()


# ---------------- 64 位直连会话进程（--session-self） ----------------

def _session_resolve_funcs(lib, prefix):
    def g(name):
        return getattr(lib, prefix + name)
    find_rsrc = g('findRsrc'); get_rsrc_name = g('getRsrcName'); get_rsrc_info = g('getRsrcInfo')
    init = g('init'); get_sensor_info = _bind_sensor_getter(lib, prefix); close = g('close')
    find_rsrc.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]; find_rsrc.restype = ctypes.c_int32
    get_rsrc_name.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]; get_rsrc_name.restype = ctypes.c_int32
    get_rsrc_info.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                              ctypes.POINTER(ctypes.c_int16)]; get_rsrc_info.restype = ctypes.c_int32
    init.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16, ctypes.POINTER(ctypes.c_uint32)]; init.restype = ctypes.c_int32
    close.argtypes = [ctypes.c_uint32]; close.restype = ctypes.c_int32
    optional = {}
    for base, names in (('getWavelength', ('getWavelength',)), ('getEnergyRange', ('getEnergyRange',)),
                        ('getPowerRange', ('getPowerRange',)), ('getPowerAutorange', ('getPowerAutorange', 'getPowerAutoRange')),
                        ('getPeakThreshold', ('getPeakThreshold',)), ('setWavelength', ('setWavelength',)),
                        ('setEnergyRange', ('setEnergyRange',)), ('setPowerRange', ('setPowerRange',)),
                        ('setPowerAutoRange', ('setPowerAutoRange', 'setPowerAutorange')), ('setPeakThreshold', ('setPeakThreshold',)),
                        ('measEnergy', ('measEnergy',)), ('measPower', ('measPower',)), ('setTimeoutValue', ('setTimeoutValue',)), ('setAvgTime', ('setAvgTime',)), ('getAvgTime', ('getAvgTime',)), ('setAvgCnt', ('setAvgCnt',)), ('getAvgCnt', ('getAvgCnt',))):
        func = None
        for nm in names:
            try:
                f = getattr(lib, prefix + nm)
                f.restype = ctypes.c_int32
                if nm in ('setWavelength', 'setEnergyRange', 'setPowerRange', 'setPeakThreshold'):
                    # TLPMX_ 导出带 channel（与官方 TLPMX.py 一致：setWavelength(session, double, channel)）；
                    # TLPM_ 旧版无 channel
                    if prefix == 'TLPMX_':
                        f.argtypes = [ctypes.c_uint32, ctypes.c_double, ctypes.c_uint16]
                    else:
                        f.argtypes = [ctypes.c_uint32, ctypes.c_double]
                elif nm in ('setPowerAutoRange', 'setPowerAutorange'):
                    if prefix == 'TLPMX_':
                        f.argtypes = [ctypes.c_uint32, ctypes.c_int16, ctypes.c_uint16]
                    else:
                        f.argtypes = [ctypes.c_uint32, ctypes.c_int16]
                elif nm == 'setTimeoutValue':
                    f.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
                elif nm == 'setAvgTime':
                    # 官方 TLPMX.py：setAvgTime(session, avgTime, channel)；TLPM_ 无 channel
                    if prefix == 'TLPMX_':
                        f.argtypes = [ctypes.c_uint32, ctypes.c_double, ctypes.c_uint16]
                    else:
                        f.argtypes = [ctypes.c_uint32, ctypes.c_double]
                elif nm == 'setAvgCnt':
                    if prefix == 'TLPMX_':
                        f.argtypes = [ctypes.c_uint32, ctypes.c_int16, ctypes.c_uint16]
                    else:
                        f.argtypes = [ctypes.c_uint32, ctypes.c_int16]
                elif nm in ('measEnergy', 'measPower'):
                    # 官方 TLPMX.py：measEnergy(session, double*, channel)；TLPM_ 无 channel
                    if prefix == 'TLPMX_':
                        f.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_double), ctypes.c_uint16]
                    else:
                        f.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_double)]
                elif nm in ('getWavelength', 'getEnergyRange', 'getPowerRange', 'getPeakThreshold'):
                    # TLPMX_ 导出带 channel 参数；TLPM_ 旧版无 channel（与探测 _read_optional_hw 一致）
                    if prefix == 'TLPMX_':
                        # 官方顺序：get*(session, attribute, ref double, channel)——channel 在指针之后
                        f.argtypes = [ctypes.c_uint32, ctypes.c_uint16,
                                      ctypes.POINTER(ctypes.c_double), ctypes.c_uint16]
                    else:
                        f.argtypes = [ctypes.c_uint32, ctypes.c_uint16, ctypes.POINTER(ctypes.c_double)]
                elif nm == 'getAvgTime':
                    if prefix == 'TLPMX_':
                        f.argtypes = [ctypes.c_uint32, ctypes.c_uint16,
                                      ctypes.POINTER(ctypes.c_double), ctypes.c_uint16]
                    else:
                        f.argtypes = [ctypes.c_uint32, ctypes.c_uint16, ctypes.POINTER(ctypes.c_double)]
                elif nm == 'getAvgCnt':
                    if prefix == 'TLPMX_':
                        f.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_int16), ctypes.c_uint16]
                    else:
                        f.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_int16)]
                elif nm == 'getPowerAutorange':
                    # TLPMX_ 导出带 channel 参数；TLPM_ 旧版无 channel（与探测 _read_optional_hw 一致）
                    if prefix == 'TLPMX_':
                        # 官方顺序：getPowerAutorange(session, output, channel)——channel 在指针之后
                        f.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_int16), ctypes.c_uint16]
                    else:
                        f.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_int16)]
                func = f
                break
            except AttributeError:
                continue
        optional[base] = func
    return dict(find_rsrc=find_rsrc, get_rsrc_name=get_rsrc_name, get_rsrc_info=get_rsrc_info, init=init,
                get_sensor_info=get_sensor_info, close=close, **optional)


def run_session_self(dll_path):
    """64 位直连会话进程：stdin JSON-Lines 驱动 ctypes 会话（与 C# --session 等价）。"""
    parent = Path(dll_path).parent
    added = None
    try:
        added = os.add_dll_directory(str(parent))
    except (AttributeError, OSError):
        added = None
    session = ctypes.c_uint32(0)
    open_info = None
    out = sys.stdout
    try:
        stage = 'LoadLibrary'
        try:
            lib = ctypes.WinDLL(str(dll_path)) if sys.platform == 'win32' else ctypes.CDLL(str(dll_path))
            prefix = 'TLPMX_' if hasattr(lib, 'TLPMX_findRsrc') else 'TLPM_'
            stage = prefix + ' 导出绑定'
            funcs = _session_resolve_funcs(lib, prefix)
        except Exception as error:
            out.write(json.dumps({'id': None, 'ok': False, 'error': f'{stage}：{error}'}, ensure_ascii=False) + '\n')
            out.flush()
            return
        for line in iter(sys.stdin.readline, ''):
            line = line.strip()
            if not line:
                continue
            rid = None
            cmd = None
            args = {}
            resp = None
            try:
                req = json.loads(line)
                if isinstance(req, dict):
                    rid = req.get('id')
                    cmd = req.get('cmd')
                    raw_args = req.get('args')
                    if isinstance(raw_args, dict):
                        args = raw_args
                if cmd == 'ping':
                    resp = {'id': rid, 'ok': True, 'data': {'pong': True, 'arch': 'x64'}}
                elif cmd == 'open':
                    if open_info is None:
                        resp, opened = _session_open(funcs, args, session, prefix)
                        if opened:
                            open_info = resp['data']
                    else:
                        resp = {'ok': True, 'data': open_info}
                elif cmd == 'status':
                    resp = {'ok': True, 'data': {**(open_info or {}), 'connected': open_info is not None}}
                elif cmd == 'set_params':
                    resp = (_session_set_params(funcs, session, args, prefix) if open_info is not None
                            else {'ok': False, 'error': '尚未打开设备，请先 open'})
                elif cmd == 'measure':
                    resp = (_session_measure(funcs, session, args) if open_info is not None
                            else {'ok': False, 'error': '尚未打开设备，请先 open'})
                elif cmd == 'close':
                    if open_info is not None:
                        try:
                            funcs['close'](session)
                        except Exception:
                            pass
                        open_info = None
                    resp = {'id': rid, 'ok': True, 'data': {'closed': True}}
                else:
                    resp = {'id': rid, 'ok': False, 'error': '未知命令：%s' % cmd}
            except Exception as error:
                resp = {'id': rid, 'ok': False, 'error': '%s: %s' % (type(error).__name__, error)}
            resp['id'] = rid
            out.write(json.dumps(resp, ensure_ascii=False) + '\n')
            out.flush()
    finally:
        if open_info is not None:
            try:
                funcs['close'](session)
            except Exception:
                pass
        if added is not None and hasattr(added, 'close'):
            try:
                added.close()
            except Exception:
                pass


def _session_open(funcs, args, session, prefix='TLPMX_'):
    count = ctypes.c_uint32(0)
    status = funcs['find_rsrc'](ctypes.c_uint32(0), ctypes.byref(count))
    if status < 0:
        return {'id': None, 'ok': False, 'error': _visa_error(prefix + 'findRsrc', status)}, False
    errors = []
    for index in range(count.value):
        resource_buf, device = _read_meter_resource(funcs['get_rsrc_name'], funcs['get_rsrc_info'], index, errors)
        if device is None:
            continue
        candidate_session = ctypes.c_uint32(0)
        init_status = funcs['init'](resource_buf, ctypes.c_uint16(0), ctypes.c_uint16(0),
                                    ctypes.byref(candidate_session))
        if init_status >= 0:
            session.value = candidate_session.value
            break
        errors.append(_visa_error(prefix + 'init', init_status, device['resource_name']))
    else:
        return {'id': None, 'ok': False, 'error': '；'.join(errors) or '未检测到已连接的 Thorlabs 能量计'}, False

    try:
        return {'id': None, 'ok': True, 'data': _opened_meter_info(funcs, session, prefix, device)}, True
    except Exception:
        try:
            funcs['close'](session)
        except Exception:
            pass
        raise


def _opened_meter_info(funcs, session, prefix, device):
    if funcs.get('setTimeoutValue') is not None:
        try:
            funcs['setTimeoutValue'](session, ctypes.c_uint32(500))
        except Exception:
            pass
    sensor_name_buf = ctypes.create_string_buffer(256)
    serial_buf = ctypes.create_string_buffer(256)
    msg_buf = ctypes.create_string_buffer(256)
    sensor_type = ctypes.c_int16(0); subtype = ctypes.c_int16(0); flags = ctypes.c_int16(0)
    sensor_error = None
    try:
        status = funcs['get_sensor_info'](session, sensor_name_buf, serial_buf, msg_buf, ctypes.byref(sensor_type),
                                          ctypes.byref(subtype), ctypes.byref(flags))
        if status < 0:
            sensor_error = _visa_error('getSensorInfo', status, device['resource_name'])
    except Exception as error:
        sensor_error = f'getSensorInfo {device["resource_name"]}：{error}'
    sensor_name = _text(sensor_name_buf.value) if sensor_error is None else ''
    sensor_serial = _text(serial_buf.value) if sensor_error is None else ''
    type_value, _, type_label, is_energy = _sensor_type_fields(
        sensor_type.value if sensor_error is None else 0,
        flags.value if sensor_error is None else 0, sensor_name)
    hw_lib = SimpleNamespace(**{prefix + k: v for k, v in funcs.items() if v is not None})
    try:
        hardware = _read_optional_hw(hw_lib, prefix, session) or {}
    except Exception:
        hardware = {}
    info = {
        'resource_name': device['resource_name'], 'model_name': device['model_name'],
        'serial_number': device['serial_number'] or sensor_serial,
        'sensor_name': sensor_name, 'sensor_type': type_value, 'sensor_type_label': type_label,
        'is_energy_sensor': is_energy, 'hardware': hardware, 'available': True, 'in_use_by_other': False,
    }
    if sensor_error is not None:
        info['sensor_error'] = sensor_error
    return info


def _session_set_params(funcs, session, args, prefix='TLPMX_'):
    applied = {}
    errors = []
    timeout_setter = funcs.get('setTimeoutValue')
    if timeout_setter is not None:
        try:
            timeout_setter(session, ctypes.c_uint32(2000))
        except Exception:
            timeout_setter = None
    try:
        def _confirm(key, getter_name, requested):
            getter = funcs.get(getter_name)
            if getter is None:
                applied[key] = requested
                return
            try:
                out = ctypes.c_double(0)
                ref = ctypes.cast(ctypes.byref(out), ctypes.c_void_p)
                if len(getter.argtypes) == 4:
                    status = getter(session, 0, ref, ctypes.c_uint16(1))
                else:
                    status = getter(session, 0, ref)
            except Exception as error:
                errors.append(f'{key} 设备读取失败（{getter_name}）：{error}')
                return
            if status < 0:
                errors.append(_visa_error(f'{key} 设备读取失败（{getter_name}）', status))
            else:
                applied[key] = out.value

        if 'wavelength_nm' in args and funcs.get('setWavelength') is not None:
            st = _invoke_set(funcs['setWavelength'], session, ctypes.c_double(float(args['wavelength_nm'])))
            if st < 0:
                errors.append(_visa_error('wavelength_nm：设置波长失败', st))
            else:
                _confirm('wavelength_nm', 'getWavelength', args['wavelength_nm'])
        if 'range_value' in args:
            rv = args['range_value']
            if rv == 'auto' and funcs.get('setPowerAutoRange') is not None:
                st = _invoke_set(funcs['setPowerAutoRange'], session, ctypes.c_int16(1))
                if st < 0:
                    errors.append(_visa_error('range_value：切换自动量程失败', st))
                else:
                    applied['range_value'] = 'auto'
            elif isinstance(rv, (int, float)) and rv > 0:
                energy = True
                if args.get('mode') == 'power':
                    energy = False
                readback_name = 'getEnergyRange' if energy else 'getPowerRange'
                if energy and funcs.get('setEnergyRange') is not None:
                    st = _invoke_set(funcs['setEnergyRange'], session, ctypes.c_double(float(rv)))
                    if st < 0:
                        errors.append(_visa_error('range_value：设置能量量程失败', st))
                    else:
                        _confirm('range_value', readback_name, rv)
                elif not energy and funcs.get('setPowerRange') is not None:
                    st = _invoke_set(funcs['setPowerRange'], session, ctypes.c_double(float(rv)))
                    if st < 0:
                        errors.append(_visa_error('range_value：设置功率量程失败', st))
                    else:
                        _confirm('range_value', readback_name, rv)
                else:
                    setter = 'setEnergyRange' if energy else 'setPowerRange'
                    errors.append(f'range_value：当前 DLL 未导出 {setter}，无法设置量程')
        if 'avg_time_ms' in args and funcs.get('setAvgTime') is not None:
            try:
                a = float(args['avg_time_ms'])
            except (TypeError, ValueError):
                a = None
            if a is not None and a > 0:
                st = _invoke_set(funcs['setAvgTime'], session, ctypes.c_double(a / 1000.0))
                if st < 0:
                    errors.append(_visa_error('avg_time_ms：设置平均时间失败', st))
                else:
                    applied['avg_time_ms'] = a
        if 'avg_count' in args and funcs.get('setAvgCnt') is not None:
            try:
                c = int(args['avg_count'])
            except (TypeError, ValueError):
                c = None
            if c is not None and 1 <= c <= 10000:
                st = _invoke_set(funcs['setAvgCnt'], session, ctypes.c_int16(c))
                if st < 0:
                    errors.append(_visa_error('avg_count：设置平均次数失败', st))
                else:
                    applied['avg_count'] = c
        if 'trigger_threshold' in args and funcs.get('setPeakThreshold') is not None:
            try:
                t = float(args['trigger_threshold'])
            except (TypeError, ValueError):
                t = None
            if t is not None and 0 < t <= 100:
                st = _invoke_set(funcs['setPeakThreshold'], session, ctypes.c_double(t))
                if st < 0:
                    errors.append(_visa_error('trigger_threshold：设置触发阈值失败', st))
                else:
                    _confirm('trigger_threshold', 'getPeakThreshold', t)
            elif t is not None:
                errors.append('trigger_threshold：阈值必须 0 < v <= 100')
        elif 'trigger_threshold' in args:
            errors.append('trigger_threshold：当前 DLL 未导出 setPeakThreshold，无法设置触发阈值')
        if errors:
            return {'id': None, 'ok': False, 'error': '；'.join(errors), 'data': applied}
        return {'id': None, 'ok': True, 'data': applied}
    finally:
        if timeout_setter is not None:
            try:
                timeout_setter(session, ctypes.c_uint32(500))
            except Exception:
                pass


def _invoke_set(func, session, value):
    """TLPMX_ 带 channel（3 个 argtypes），TLPM_ 无 channel（2 个）——按解析签名分发。"""
    if len(func.argtypes) == 3:
        return func(session, value, ctypes.c_uint16(1))
    return func(session, value)


def _invoke_meas(func, session, ref):
    """TLPMX_ meas*(session, double*, channel)；TLPM_ 无 channel——按解析签名分发。"""
    if len(func.argtypes) == 3:
        return func(session, ref, ctypes.c_uint16(1))
    return func(session, ref)


def _session_measure(funcs, session, args):
    energy = args.get('mode') != 'power'
    unit = 'J' if energy else 'W'
    value = ctypes.c_double(0)
    if energy:
        if funcs.get('measEnergy') is None:
            return {'id': None, 'ok': False, 'error': '未导出 measEnergy'}
        status = _invoke_meas(funcs['measEnergy'], session, ctypes.byref(value))
    else:
        if funcs.get('measPower') is None:
            return {'id': None, 'ok': False, 'error': '未导出 measPower'}
        status = _invoke_meas(funcs['measPower'], session, ctypes.byref(value))
    if status in (VI_ERROR_TMO, VI_INSTR_WARN_NAN):
        return {'id': None, 'ok': True, 'data': {'value': None, 'unit': unit, 'timeout': True}}
    if status < 0 or not math.isfinite(value.value):
        return {'id': None, 'ok': False, 'error': '测量失败（0x%08X）' % (status & 0xFFFFFFFF)}
    return {'id': None, 'ok': True, 'data': {'value': value.value, 'unit': unit, 'timeout': False}}


if __name__ == '__main__' and len(sys.argv) == 3 and sys.argv[1] == '--probe':
    sys.stdout.reconfigure(encoding='utf-8')
    dll = Path(sys.argv[2])
    try:
        payload = probe_thorlabs_dll_inprocess(dll)
    except Exception as error:
        print(json.dumps({'error': f'{type(error).__name__}: {error}', 'devices': []}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(payload, ensure_ascii=False))


if __name__ == '__main__' and len(sys.argv) == 3 and sys.argv[1] == '--session-self':
    sys.stdout.reconfigure(encoding='utf-8')
    run_session_self(sys.argv[2])
