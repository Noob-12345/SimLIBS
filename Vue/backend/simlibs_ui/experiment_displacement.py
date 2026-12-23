# -*- coding: utf-8 -*-
"""松下位移传感器（HG-C1100 + USB DAQ-280G）接入 SimLIBS 的后端模块。

职责：
  - 协议与换算层：命令帧构建、流式 3/6 字节解析、电压/距离换算、安全公式求值；
  - 双模式串口传输层：优先 pyserial，缺失时 Windows 回退内置 Win32 ctypes 串口实现；
  - DisplacementConfig 配置持久化、CSVRecorder 原始记录；
  - DisplacementManager 线程安全采集管理器与 SSE 广播；
  - probe_daq280_displacement 只读运行诊断（绝不打开串口）。
"""
from __future__ import annotations

import ast
import ctypes
import csv
import io
import json
import math
import operator
import os
import queue
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from simlibs_ui.experiment_stage import default_data_dir


# ---------------------------------------------------------------------------
# 协议与换算层（移植自 daq280/protocol.py）
# ---------------------------------------------------------------------------

BAUD_RATE = 1228800
AD_RESOLUTION = 16777215
AD_MIDPOINT = 8388607

FRAME_HEAD = 0xAA
FRAME_TAIL = 0xBB

MODE_SINGLE_POLL = 0x00
MODE_CONTINUOUS = 0x02

CHANNEL_AI1 = 0x01
CHANNEL_AI2 = 0x02
CHANNEL_AI1_AI2 = 0x11

# 单通道问答模式：byte3 -> 滤波样本数
FILTER_SAMPLES = {
    0xF0: 1,
    0xE0: 2,
    0xD0: 4,
    0xC0: 8,
    0xB0: 15,
    0xA1: 30,
    0x92: 60,
    0x82: 300,
    0x72: 500,
    0x63: 600,
    0x53: 1000,
    0x43: 1200,
    0x33: 2000,
    0x23: 3000,
    0x13: 6000,
    0x03: 12000,
}

# 单通道连续模式：byte3 -> 采样率(Hz)
SINGLE_CONT_RATES = {
    0xF0: 4498.61,
    0xE0: 3911.34,
    0xC0: 2194.74,
    0xB0: 1451.38,
    0xA1: 841.163,
    0x92: 456.861,
    0x82: 98.1543,
    0x72: 59.3317,
    0x63: 49.5363,
}

# 双通道连续模式（AI1+AI2）：byte3 -> 采样率(Hz)
DUAL_CONT_RATES = {
    0xF0: 1849.35,
    0xE0: 1646.09,
    0xD0: 1349.89,
    0xC0: 992.457,
    0xB0: 678.38,
    0xA1: 404.204,
    0x92: 223.514,
    0x82: 48.8448,
    0x72: 29.5814,
}

# 增益：byte4 -> 量程系数
GAIN_CODES = {
    1: 0x00,
    2: 0x01,
    4: 0x02,
    8: 0x03,
    16: 0x04,
    32: 0x05,
    64: 0x06,
}


class DisplacementError(RuntimeError):
    """位移传感器操作失败（参数非法、串口打开失败等）。"""


class ProtocolError(DisplacementError):
    """协议参数非法（如未知采样率/滤波/增益）。"""


class FormulaError(DisplacementError):
    """公式非法或包含不允许的语法。"""


def build_command(channel, mode, byte3, gain):
    """构建 7 字节命令帧。"""
    if mode not in (MODE_SINGLE_POLL, MODE_CONTINUOUS):
        raise ProtocolError("未知模式 0x%02X" % mode)
    if gain not in GAIN_CODES:
        raise ProtocolError("未知增益 %s" % gain)
    gain_byte = GAIN_CODES[gain]
    return bytes((FRAME_HEAD, channel & 0xFF, mode & 0xFF, byte3 & 0xFF,
                  gain_byte, 0x00, FRAME_TAIL))


def build_interrupt():
    """中断连续采集指令 AA 00 00 00 00 00 BB。"""
    return bytes((FRAME_HEAD, 0x00, 0x00, 0x00, 0x00, 0x00, FRAME_TAIL))


def channel_byte(channel, dual):
    """通道号 -> 帧内通道字节。"""
    if dual:
        return CHANNEL_AI1_AI2
    if channel == 2:
        return CHANNEL_AI2
    return CHANNEL_AI1


def filter_byte(samples):
    """滤波样本数 -> byte3；未知值抛 ProtocolError。"""
    for code, count in FILTER_SAMPLES.items():
        if count == samples:
            return code
    raise ProtocolError("未知滤波样本数 %s" % samples)


def filter_samples_of(byte3):
    """byte3 -> 滤波样本数。"""
    if byte3 in FILTER_SAMPLES:
        return FILTER_SAMPLES[byte3]
    raise ProtocolError("未知滤波字节 0x%02X" % byte3)


def rate_byte(rate, dual):
    """采样率 -> byte3；未知值抛 ProtocolError。"""
    table = DUAL_CONT_RATES if dual else SINGLE_CONT_RATES
    for code, value in table.items():
        if abs(value - float(rate)) < 1e-6:
            return code
    raise ProtocolError("未知采样率 %s" % rate)


def rate_of(byte3, dual):
    """byte3 -> 采样率。"""
    table = DUAL_CONT_RATES if dual else SINGLE_CONT_RATES
    if byte3 in table:
        return table[byte3]
    raise ProtocolError("未知速率字节 0x%02X" % byte3)


def ad_to_voltage(ad_value, gain=1):
    """24 位 AD 值 -> 电压(V)。gain 为量程系数（1 = 0-5V）。"""
    if ad_value >= AD_MIDPOINT:
        voltage = -((AD_RESOLUTION - ad_value) / float(AD_RESOLUTION)) / gain * 10.0
    else:
        voltage = (ad_value / float(AD_RESOLUTION)) / gain * 10.0
    return voltage


def voltage_to_ad(voltage, gain=1):
    """电压 -> 24 位 AD 值，负电压映射到高段。"""
    scaled = voltage / 10.0 * AD_RESOLUTION * gain
    ad = int(round(scaled))
    if ad < 0:
        ad = AD_RESOLUTION + ad
    if ad > AD_RESOLUTION:
        ad = AD_RESOLUTION
    if ad < 0:
        ad = 0
    return ad


def voltage_to_distance(voltage, vout_min, vout_max, distance_min,
                       distance_max, zero_offset=0.0):
    """线性换算：电压 -> 距离(mm)。"""
    span_v = float(vout_max) - float(vout_min)
    if span_v == 0:
        raw = float(distance_min)
    else:
        raw = float(distance_min) + (float(voltage) - float(vout_min)) / span_v * (float(distance_max) - float(distance_min))
    return raw - float(zero_offset)


def distance_in_range(distance, upper_limit, lower_limit):
    """超限判断：距离超出 [lower, upper] 返回 False。"""
    return float(lower_limit) <= float(distance) <= float(upper_limit)


def moving_average(values, window=1):
    """显示用移动平均：取最近 window 个值的均值；window<=1 时返回末值。"""
    if not values:
        return None
    window = max(1, int(window))
    if window <= 1:
        return values[-1]
    tail = values[-window:]
    return sum(tail) / float(len(tail))


def _bucket_extrema(bucket):
    # 返回一个时间桶内按 d1 的最小/最大点（按时间顺序），保留尖峰与谷值。
    by_time = sorted(bucket, key=lambda p: float(p.get("t", 0.0)))
    if not by_time:
        return []
    low = min(by_time, key=lambda p: (float(p.get("d1", 0.0)), float(p.get("t", 0.0))))
    high = max(by_time, key=lambda p: (float(p.get("d1", 0.0)), float(p.get("t", 0.0))))
    if low is high:
        return [low]
    if float(low.get("t", 0.0)) <= float(high.get("t", 0.0)):
        return [low, high]
    return [high, low]




class StreamParser(object):
    """流式解析器：维护残余字节缓冲，保证 3/6 字节对齐。"""

    def __init__(self, dual=False):
        self.dual = bool(dual)
        self.unit = 6 if self.dual else 3
        self._buffer = bytearray()

    def feed(self, data):
        if not data:
            return []
        self._buffer.extend(data)
        samples = []
        while len(self._buffer) >= self.unit:
            chunk = bytes(self._buffer[:self.unit])
            del self._buffer[:self.unit]
            ad1 = (chunk[0] << 16) | (chunk[1] << 8) | chunk[2]
            if self.dual:
                ad2 = (chunk[3] << 16) | (chunk[4] << 8) | chunk[5]
                samples.append((ad1, ad2))
            else:
                samples.append((ad1, None))
        return samples

    def pending(self):
        return len(self._buffer)

    def reset(self):
        self._buffer = bytearray()


_ALLOWED_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
_ALLOWED_UNARYOPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_ALLOWED_FUNCS = {"abs": abs}
_ALLOWED_NAMES = ("ch1", "ch2", "v1", "v2")


def evaluate_formula(expr, ch1, ch2, v1, v2):
    """安全求值双通道公式；仅允许 + - * / ()、数字、ch1/ch2/v1/v2、abs。"""
    if not isinstance(expr, str) or not expr.strip():
        raise FormulaError("公式为空")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise FormulaError("公式语法错误: %s" % exc)
    context = {"ch1": ch1, "ch2": ch2, "v1": v1, "v2": v2}

    def _eval(node):
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BINOPS:
            return _ALLOWED_BINOPS[type(node.op)](_eval(node.left), _eval(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_UNARYOPS:
            return _ALLOWED_UNARYOPS[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.Num):
            return node.n
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in _ALLOWED_NAMES:
                return context[node.id]
            raise FormulaError("不允许的变量 %s" % node.id)
        if isinstance(node, ast.Call):
            if (isinstance(node.func, ast.Name) and node.func.id in _ALLOWED_FUNCS
                    and len(node.args) == 1 and not node.keywords):
                return _ALLOWED_FUNCS[node.func.id](_eval(node.args[0]))
            raise FormulaError("不允许的函数调用")
        raise FormulaError("不允许的表达式: %s" % type(node).__name__)

    try:
        return _eval(tree)
    except FormulaError:
        raise
    except ZeroDivisionError:
        raise FormulaError("公式除以零")


SMOOTH_WINDOWS = (1, 5, 10, 20, 50)
# 可选时间窗口（秒）：下拉菜单固定档位，与前端 TIME_WINDOWS 保持一致。
TIME_WINDOWS = [5, 10, 30, 60, 120, 300]
TIME_WINDOW_MIN = 1.0
TIME_WINDOW_MAX = 300.0
TIME_WINDOW_DEFAULT = 30.0


def _sorted_rates(table):
    return sorted(table.values())


def _sorted_filters():
    return sorted(set(FILTER_SAMPLES.values()))


# ---------------------------------------------------------------------------
# 双模式串口传输层
# ---------------------------------------------------------------------------

try:
    import serial as _serial_module
    from serial.tools import list_ports as _serial_list_ports
    PYSSERIAL_AVAILABLE = True
except ImportError:
    _serial_module = None
    _serial_list_ports = None
    PYSSERIAL_AVAILABLE = False


def _win32_serial_ports():
    """通过注册表枚举 Windows 串口（只读）。"""
    import winreg
    ports = []
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM")
    except OSError:
        return ports
    index = 0
    while True:
        try:
            name, value, _ = winreg.EnumValue(key, index)
        except OSError:
            break
        index += 1
        if not isinstance(value, str):
            continue
        ports.append({"device": value, "description": name, "hwid": name})
    try:
        winreg.CloseKey(key)
    except OSError:
        pass
    ports.sort(key=lambda item: item["device"])
    return ports


_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x00000080
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_PURGE_RXCLEAR = 0x00000002
_MAX_DWORD = 0xFFFFFFFF


_kernel32 = None


def _kernel32_handle():
    global _kernel32
    if _kernel32 is None:
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _kernel32.CreateFileW.restype = ctypes.c_void_p
        _kernel32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32,
                                          ctypes.c_uint32, ctypes.c_void_p,
                                          ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        _kernel32.CloseHandle.restype = ctypes.c_int
        _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        _kernel32.GetCommState.restype = ctypes.c_int
        _kernel32.GetCommState.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        _kernel32.SetCommState.restype = ctypes.c_int
        _kernel32.SetCommState.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        _kernel32.SetCommTimeouts.restype = ctypes.c_int
        _kernel32.SetCommTimeouts.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        _kernel32.ClearCommError.restype = ctypes.c_int
        _kernel32.ClearCommError.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        _kernel32.PurgeComm.restype = ctypes.c_int
        _kernel32.PurgeComm.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        _kernel32.ReadFile.restype = ctypes.c_int
        _kernel32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                                       ctypes.c_void_p, ctypes.c_void_p]
        _kernel32.WriteFile.restype = ctypes.c_int
        _kernel32.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                                        ctypes.c_void_p, ctypes.c_void_p]
    return _kernel32


class _DCB(ctypes.Structure):
    _fields_ = [
        ("DCBlength", ctypes.c_uint32),
        ("BaudRate", ctypes.c_uint32),
        ("fBinary", ctypes.c_uint32, 1),
        ("fParity", ctypes.c_uint32, 1),
        ("fOutxCtsFlow", ctypes.c_uint32, 1),
        ("fOutxDsrFlow", ctypes.c_uint32, 1),
        ("fDtrControl", ctypes.c_uint32, 2),
        ("fDsrSensitivity", ctypes.c_uint32, 1),
        ("fTXContinueOnXoff", ctypes.c_uint32, 1),
        ("fOutX", ctypes.c_uint32, 1),
        ("fInX", ctypes.c_uint32, 1),
        ("fErrorChar", ctypes.c_uint32, 1),
        ("fNull", ctypes.c_uint32, 1),
        ("fRtsControl", ctypes.c_uint32, 2),
        ("fAbortOnError", ctypes.c_uint32, 1),
        ("fDummy2", ctypes.c_uint32, 17),
        ("wReserved", ctypes.c_uint16),
        ("XonLim", ctypes.c_uint16),
        ("XoffLim", ctypes.c_uint16),
        ("ByteSize", ctypes.c_uint8),
        ("Parity", ctypes.c_uint8),
        ("StopBits", ctypes.c_uint8),
        ("XonChar", ctypes.c_int8),
        ("XoffChar", ctypes.c_int8),
        ("ErrorChar", ctypes.c_int8),
        ("EofChar", ctypes.c_int8),
        ("EvtChar", ctypes.c_int8),
        ("wReserved1", ctypes.c_uint16),
    ]


class _COMMSTAT(ctypes.Structure):
    _fields_ = [
        ("flags", ctypes.c_uint32),
        ("cbInQue", ctypes.c_uint32),
        ("cbOutQue", ctypes.c_uint32),
    ]


class _COMMTIMEOUTS(ctypes.Structure):
    _fields_ = [
        ("ReadIntervalTimeout", ctypes.c_uint32),
        ("ReadTotalTimeoutMultiplier", ctypes.c_uint32),
        ("ReadTotalTimeoutConstant", ctypes.c_uint32),
        ("WriteTotalTimeoutMultiplier", ctypes.c_uint32),
        ("WriteTotalTimeoutConstant", ctypes.c_uint32),
    ]


class _Win32SerialPort(object):
    """零依赖 Win32 ctypes 串口实现（pyserial 缺失时的回退）。"""

    def __init__(self, port, baudrate=BAUD_RATE, timeout=0.05, write_timeout=1.0):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.write_timeout = write_timeout
        self._handle = None
        self.open()

    def open(self):
        kernel = _kernel32_handle()
        path = "\\\\.\\" + self.port
        handle = kernel.CreateFileW(path, _GENERIC_READ | _GENERIC_WRITE,
                                    _FILE_SHARE_READ | _FILE_SHARE_WRITE,
                                    None, _OPEN_EXISTING, _FILE_ATTRIBUTE_NORMAL, None)
        if not handle or handle == _INVALID_HANDLE_VALUE:
            raise DisplacementError("无法打开串口 %s（Win32 CreateFile 失败）" % self.port)
        self._handle = handle
        dcb = _DCB()
        dcb.DCBlength = ctypes.sizeof(_DCB)
        kernel.GetCommState(handle, ctypes.byref(dcb))
        dcb.BaudRate = self.baudrate
        dcb.fBinary = 1
        dcb.fParity = 0
        dcb.fOutxCtsFlow = 0
        dcb.fOutxDsrFlow = 0
        dcb.fOutX = 0
        dcb.fInX = 0
        dcb.ByteSize = 8
        dcb.Parity = 0
        dcb.StopBits = 0
        if not kernel.SetCommState(handle, ctypes.byref(dcb)):
            self.close()
            raise DisplacementError("SetCommState 失败（串口 %s）" % self.port)
        timeouts = _COMMTIMEOUTS()
        timeouts.ReadIntervalTimeout = _MAX_DWORD
        timeouts.ReadTotalTimeoutMultiplier = 0
        timeouts.ReadTotalTimeoutConstant = max(1, int(self.timeout * 1000))
        timeouts.WriteTotalTimeoutMultiplier = 0
        timeouts.WriteTotalTimeoutConstant = max(1, int(self.write_timeout * 1000))
        if not kernel.SetCommTimeouts(handle, ctypes.byref(timeouts)):
            self.close()
            raise DisplacementError("SetCommTimeouts 失败（串口 %s）" % self.port)

    @property
    def in_waiting(self):
        if self._handle is None:
            return 0
        kernel = _kernel32_handle()
        stat = _COMMSTAT()
        error = ctypes.c_uint32(0)
        if not kernel.ClearCommError(self._handle, ctypes.byref(error), ctypes.byref(stat)):
            return 0
        return stat.cbInQue

    def read(self, size=1):
        if self._handle is None:
            return b""
        size = max(1, int(size))
        buf = (ctypes.c_ubyte * size)()
        read = ctypes.c_uint32(0)
        kernel = _kernel32_handle()
        if not kernel.ReadFile(self._handle, buf, size, ctypes.byref(read), None):
            return b""
        return bytes(buf[:read.value])

    def write(self, data):
        if self._handle is None or not data:
            return 0
        buf = (ctypes.c_ubyte * len(data))(*data)
        written = ctypes.c_uint32(0)
        kernel = _kernel32_handle()
        if not kernel.WriteFile(self._handle, buf, len(data), ctypes.byref(written), None):
            return 0
        return written.value

    def reset_input_buffer(self):
        if self._handle is None:
            return
        kernel = _kernel32_handle()
        kernel.PurgeComm(self._handle, _PURGE_RXCLEAR)

    def close(self):
        if self._handle is not None:
            kernel = _kernel32_handle()
            try:
                kernel.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None


def _open_serial_backend(port, timeout=0.05, write_timeout=1.0):
    """按优先级打开串口：pyserial -> Windows Win32 ctypes。"""
    if PYSSERIAL_AVAILABLE:
        return _serial_module.Serial(port=port, baudrate=BAUD_RATE, bytesize=8,
                                    parity="N", stopbits=1, timeout=timeout,
                                    write_timeout=write_timeout)
    if sys.platform == "win32":
        return _Win32SerialPort(port, baudrate=BAUD_RATE, timeout=timeout,
                                write_timeout=write_timeout)
    raise DisplacementError("未安装 pyserial 且非 Windows 平台，无法打开串口")


_FTDI_KEYWORDS = ("ftdibus", "vid_0403", "0403:", "\\device\\vcp", "ftdi")
_USB_SERIAL_KEYWORDS = ("usb serial", "ch340", "ch341", "cp210", "silabser", "prolific", "\\device\\usbser")
_NON_USB_KEYWORDS = ("bthmodem", "bthenum", "bluetooth", "蓝牙", "\\device\\serial", "com0com", "vspd", "virtual", "active management")


def _classify_serial_port(device, description, hwid):
    """区分真实 USB DAQ-280G（FTDI / USB 转串口）与蓝牙/主板等虚拟串口。"""
    desc = str(description or "")
    hw = str(hwid or "")
    hay = (desc + " " + hw).lower()
    is_bluetooth = any(k in hay for k in ("bthmodem", "bthenum", "bluetooth", "蓝牙"))
    is_non_usb = is_bluetooth or any(k in hay for k in _NON_USB_KEYWORDS)
    is_ftdi = (not is_non_usb) and any(k in hay for k in _FTDI_KEYWORDS)
    is_usb_serial = (not is_non_usb) and (is_ftdi or any(k in hay for k in _USB_SERIAL_KEYWORDS))
    if is_ftdi:
        port_kind = "ftdi"
        friendly = desc if desc and not desc.startswith("\\Device\\") else ("USB DAQ-280G / FTDI (%s)" % desc)
    elif is_usb_serial:
        port_kind = "usb_serial"
        friendly = desc if desc and not desc.startswith("\\Device\\") else ("USB 串口 (%s)" % desc)
    elif is_bluetooth:
        port_kind = "bluetooth"
        friendly = desc if ("蓝牙" in desc or "bluetooth" in desc.lower()) else ("蓝牙虚拟串口 (%s)" % (desc or device))
    else:
        port_kind = "other"
        friendly = desc or device
    return {
        "device": device,
        "description": friendly,
        "hwid": hw,
        "port_kind": port_kind,
        "is_ftdi": is_ftdi,
        "is_usb_serial": is_usb_serial,
        "is_daq280": is_usb_serial,
    }


def _port_sort_key(item):
    priority = 0 if item.get("is_ftdi") else (1 if item.get("is_usb_serial") else 2)
    dev = str(item.get("device") or "")
    num = int(dev[3:]) if dev.upper().startswith("COM") and dev[3:].isdigit() else 9999
    return (priority, num, dev)


def list_serial_ports():
    """枚举串口并返回 {transport, ports, recommended_port, warning}。

    仅将真实 FTDI / USB 转串口识别为推荐采集器端口；蓝牙与主板虚拟串口绝不自动推荐。
    """
    if PYSSERIAL_AVAILABLE:
        transport = "pyserial"
        try:
            raw = _serial_list_ports.comports()
        except Exception:
            raw = []
        ports = [_classify_serial_port(info.device, info.description or "", info.hwid or "") for info in raw]
    elif sys.platform == "win32":
        transport = "win32"
        ports = [_classify_serial_port(p["device"], p.get("description", ""), p.get("hwid", "")) for p in _win32_serial_ports()]
    else:
        transport = "none"
        ports = []

    ports.sort(key=_port_sort_key)
    recommended = None
    for item in ports:
        if item.get("is_ftdi"):
            recommended = item["device"]
            break
    if recommended is None:
        for item in ports:
            if item.get("is_daq280"):
                recommended = item["device"]
                break
    for item in ports:
        item["recommended"] = bool(recommended and item["device"] == recommended)

    warning = None
    if transport == "none":
        warning = "未检测到可用的串口传输能力（需要 pyserial 或 Windows 平台）。"
    return {
        "transport": transport,
        "ports": ports,
        "recommended_port": recommended,
        "warning": warning,
    }


INTERRUPT_GAP = 0.03


class Sample(object):
    """解析后的单帧采样结果。"""

    def __init__(self, t, ad1, v1, d1, ad2=None, v2=None, d2=None, formula=None):
        self.t = t
        self.ad1 = ad1
        self.v1 = v1
        self.d1 = d1
        self.ad2 = ad2
        self.v2 = v2
        self.d2 = d2
        self.formula = formula

    @property
    def dual(self):
        return self.ad2 is not None


class _BaseDAQ(object):
    """两种驱动共用的采集会话逻辑。"""

    def __init__(self, port="", config=None):
        self.port = port
        self._queue = queue.Queue()
        self._cfg = config if config is not None else {}
        self._parser = None
        self._gain = 1
        self._stop = threading.Event()
        self._thread = None
        self._t0 = 0.0

    def open(self):
        raise NotImplementedError

    def close(self):
        raise NotImplementedError

    def poll_once(self, channel, filter_samples, gain):
        raise NotImplementedError

    def start_continuous(self, dual, channel, rate_or_filter, gain):
        raise NotImplementedError

    def stop(self):
        if self._thread is not None and self._thread.is_alive():
            self._stop.set()
            self._send_interrupt()
            self._join()
        self._thread = None

    def _join(self):
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _send_interrupt(self):
        raise NotImplementedError

    def _deliver(self, ad1, ad2):
        sample = self._make_sample(ad1, ad2)
        self._queue.put(sample)
        return sample

    def _make_sample(self, ad1, ad2):
        t = time.time() - self._t0
        gain = self._gain
        v1 = ad_to_voltage(ad1, gain)
        cal = sensor_of(self._cfg, 1)
        d1 = voltage_to_distance(v1, cal["vout_min"], cal["vout_max"],
                                 cal["distance_min"], cal["distance_max"],
                                 cal["zero_offset"])
        if ad2 is None:
            return Sample(t, ad1, v1, d1)
        v2 = ad_to_voltage(ad2, gain)
        cal2 = sensor_of(self._cfg, 2)
        d2 = voltage_to_distance(v2, cal2["vout_min"], cal2["vout_max"],
                                 cal2["distance_min"], cal2["distance_max"],
                                 cal2["zero_offset"])
        formula = None
        expr = (self._cfg.get("sensor") or {}).get("dual_formula", "ch1 + ch2")
        try:
            formula = evaluate_formula(expr, d1, d2, v1, v2)
        except FormulaError:
            formula = None
        return Sample(t, ad1, v1, d1, ad2, v2, d2, formula)

    def drain(self, timeout=0.0):
        items = []
        while True:
            try:
                items.append(self._queue.get(block=False))
            except queue.Empty:
                break
        return items


class SerialDAQ280(_BaseDAQ):
    """真实硬件驱动：1228800, 8N1；连接/停止时发送两次中断指令。"""

    def __init__(self, port, config=None):
        _BaseDAQ.__init__(self, port, config)
        self._ser = None

    def open(self):
        self._ser = _open_serial_backend(self.port)
        self._t0 = time.time()
        self._send_interrupt()

    def close(self):
        self.stop()
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None

    def _send_interrupt(self):
        if self._ser is None:
            return
        try:
            self._ser.write(build_interrupt())
            time.sleep(INTERRUPT_GAP)
            self._ser.write(build_interrupt())
            time.sleep(INTERRUPT_GAP)
            self._ser.reset_input_buffer()
        except Exception:
            pass

    def _send_command(self, channel, mode, byte3, gain):
        self._ser.write(build_command(channel, mode, byte3, gain))

    def poll_once(self, channel, filter_samples, gain):
        if self._ser is None:
            raise DisplacementError("串口未打开")
        self._send_command(channel, MODE_SINGLE_POLL, filter_byte(filter_samples), gain)
        data = self._ser.read(3)
        if len(data) < 3:
            raise DisplacementError("问答模式读取超时或数据不足")
        ad = (data[0] << 16) | (data[1] << 8) | data[2]
        return ad_to_voltage(ad, gain)

    def start_continuous(self, dual, channel, rate_or_filter, gain):
        if self._ser is None:
            raise DisplacementError("串口未打开")
        self._gain = gain
        self._send_interrupt()
        byte3 = rate_byte(rate_or_filter, dual)
        if dual:
            channel = CHANNEL_AI1_AI2
        self._send_command(channel, MODE_CONTINUOUS, byte3, gain)
        self._parser = StreamParser(dual=dual)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._thread.start()

    def _read_loop(self):
        while not self._stop.is_set():
            try:
                if self._ser is None:
                    break
                waiting = self._ser.in_waiting
                if waiting > 0:
                    data = self._ser.read(min(waiting, 4096))
                else:
                    data = self._ser.read(64)
            except Exception:
                break
            if not data:
                continue
            for ad1, ad2 in self._parser.feed(data):
                self._deliver(ad1, ad2)


# ---------------------------------------------------------------------------
# 配置与 CSV 记录
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "port": "",
    "mode": "single_cont",
    "channel": 1,
    "rate": 98.1543,
    "filter": 30,
    "gain": 1,
    "output_dir": "recordings",
    "smooth_window": 1,
    "time_window_s": 30,
    "sensor": {
        "ch1": {
            "vout_min": 0.0,
            "vout_max": 5.0,
            "distance_min": -35.0,
            "distance_max": 35.0,
            "upper_limit": 35.0,
            "lower_limit": -35.0,
            "zero_offset": 0.0,
        },
        "ch2": {
            "vout_min": 0.0,
            "vout_max": 5.0,
            "distance_min": -35.0,
            "distance_max": 35.0,
            "upper_limit": 35.0,
            "lower_limit": -35.0,
            "zero_offset": 0.0,
        },
        "dual_formula": "ch1 + ch2",
    },
}

DEFAULT_COLUMNS = [
    "time_s",
    "ch1_voltage_v",
    "ch1_distance_mm",
    "ch2_voltage_v",
    "ch2_distance_mm",
    "formula",
]


def _merge(default, override):
    merged = json.loads(json.dumps(default))
    if not isinstance(override, dict):
        return merged
    for key, value in override.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = json.loads(json.dumps(value))
    return merged


def sensor_of(cfg, channel):
    sensor = (cfg or {}).get("sensor") or {}
    key = "ch%d" % (channel or 1)
    if key not in sensor:
        key = "ch1"
    return sensor.get(key, DEFAULT_CONFIG["sensor"]["ch1"])


class DisplacementConfig(object):
    """线程安全配置，持久化到 default_data_dir() / 'displacement_config.json'。"""

    def __init__(self, data_dir=None):
        self._lock = threading.RLock()
        base = Path(data_dir) if data_dir is not None else default_data_dir()
        self._path = base / "displacement_config.json"
        self._cfg = {}
        self._load()

    def _load(self):
        data = {}
        try:
            if self._path.is_file():
                data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if isinstance(data, dict):
            data.pop("mock", None)
        self._cfg = _merge(DEFAULT_CONFIG, data if isinstance(data, dict) else {})

    def _save(self):
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(self._cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def get_config(self):
        with self._lock:
            return json.loads(json.dumps(self._cfg))

    def update_config(self, patch):
        if not isinstance(patch, dict):
            raise DisplacementError("配置补丁必须是对象")
        patch = {k: v for k, v in patch.items() if k != "mock"}
        with self._lock:
            merged = _merge(self._cfg, patch)
            # 若仅切换采集模式且未显式传入 rate，自动将不兼容的旧速率调整为新模式默认档
            if "mode" in patch and "rate" not in patch:
                new_mode = merged.get("mode")
                if new_mode in ("single_cont", "dual_cont"):
                    try:
                        rate_byte(float(merged.get("rate")), dual=(new_mode == "dual_cont"))
                    except (DisplacementError, TypeError, ValueError):
                        merged["rate"] = 48.8448 if new_mode == "dual_cont" else 98.1543
            self._cfg = self._validate(merged)
            self._save()
            return self.get_config()

    def _validate(self, cfg):
        mode = cfg.get("mode")
        if mode not in ("single_cont", "single_poll", "dual_cont"):
            raise DisplacementError("未知采集模式 %s" % mode)
        channel = cfg.get("channel")
        if channel not in (1, 2):
            raise DisplacementError("通道必须为 1 或 2")
        rate = cfg.get("rate")
        try:
            rate = float(rate)
        except (TypeError, ValueError):
            raise DisplacementError("采样率必须为数字")
        if mode == "single_poll":
            try:
                filter_byte(int(cfg.get("filter")))
            except (DisplacementError, TypeError, ValueError):
                raise DisplacementError("未知滤波样本数 %s" % cfg.get("filter"))
        else:
            try:
                rate_byte(rate, dual=(mode == "dual_cont"))
            except DisplacementError:
                raise DisplacementError("未知采样率 %s" % rate)
        gain = cfg.get("gain")
        if gain not in GAIN_CODES:
            raise DisplacementError("未知增益 %s" % gain)
        smooth = cfg.get("smooth_window")
        try:
            smooth = int(smooth)
        except (TypeError, ValueError):
            raise DisplacementError("平滑窗口必须为整数")
        if smooth not in SMOOTH_WINDOWS:
            raise DisplacementError("平滑窗口必须为 %s 之一" % (SMOOTH_WINDOWS,))
        time_window = cfg.get("time_window_s", TIME_WINDOW_DEFAULT)
        try:
            time_window = float(time_window)
        except (TypeError, ValueError):
            raise DisplacementError("时间窗口必须为数字")
        if not math.isfinite(time_window):
            raise DisplacementError("时间窗口必须为有限数字")
        time_window = min(TIME_WINDOW_MAX, max(TIME_WINDOW_MIN, time_window))
        cfg["time_window_s"] = time_window
        sensor = cfg.get("sensor")
        if not isinstance(sensor, dict):
            raise DisplacementError("sensor 配置缺失")
        for key in ("ch1", "ch2"):
            block = sensor.get(key)
            if not isinstance(block, dict):
                raise DisplacementError("sensor.%s 配置缺失" % key)
            for field in ("vout_min", "vout_max", "distance_min", "distance_max",
                          "upper_limit", "lower_limit"):
                try:
                    val = float(block.get(field))
                    if not math.isfinite(val):
                        raise ValueError("non-finite")
                except (TypeError, ValueError):
                    raise DisplacementError("sensor.%s.%s 必须为有限数字" % (key, field))
            if float(block.get("vout_max")) == float(block.get("vout_min")):
                raise DisplacementError("sensor.%s 电压上下限不能相等" % key)
        dual_formula = sensor.get("dual_formula", "ch1 + ch2")
        evaluate_formula(dual_formula, 0.0, 0.0, 0.0, 0.0)
        return cfg


class CSVRecorder(object):
    """UTF-8-SIG 编码的 CSV 流式记录器。"""

    def __init__(self, path=None, directory=None, columns=None, prefix="daq280"):
        self.columns = list(columns) if columns else list(DEFAULT_COLUMNS)
        self.path = self._resolve_path(path, directory, prefix)
        self._fh = None
        self._writer = None
        self.count = 0

    def _resolve_path(self, path, directory, prefix):
        if path:
            return os.path.abspath(path)
        if directory:
            if not os.path.isdir(directory):
                os.makedirs(directory, exist_ok=True)
            name = "%s_%s.csv" % (prefix, datetime.now().strftime("%Y%m%d_%H%M%S"))
            return os.path.join(directory, name)
        raise ValueError("CSVRecorder 需要 path 或 directory 参数")

    def open(self):
        parent = os.path.dirname(self.path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        self._fh = io.open(self.path, "w", encoding="utf-8-sig", newline="")
        self._writer = csv.DictWriter(self._fh, fieldnames=self.columns,
                                     extrasaction="ignore")
        self._writer.writeheader()
        self.count = 0

    def write(self, row):
        if self._writer is None:
            raise RuntimeError("CSVRecorder 尚未 open()")
        values = dict(row) if isinstance(row, dict) else dict(zip(self.columns, row))
        for key in self.columns:
            if key not in values:
                values[key] = ""
        self._writer.writerow(values)
        self.count += 1

    def close(self):
        if self._fh is not None:
            try:
                self._fh.flush()
            except Exception:
                pass
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None
            self._writer = None

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False


# ---------------------------------------------------------------------------
# 采集管理器
# ---------------------------------------------------------------------------

_DISPLACEMENT_QUEUE_MAX = 16
_PUMP_INTERVAL = 0.05
# 波形滚动缓冲保留上限：最长 300 s，避免较早数据被过早推出。
_MAX_WAVE_WINDOW_SECONDS = 300.0
_WAVE_POINTS_PER_PUMP = 6
# 内部历史缓冲：120 点/秒 × 300 s = 36000 点
_HISTORY_MAX = 36000
# 单次 status() 下发的 history 上限，保证 SSE 帧轻量。
_STATUS_HISTORY_MAX = 800
_RATE_WINDOW_SECONDS = 0.75


class _DisplacementQueue(object):
    """有界 SSE 广播队列（丢旧保新）。"""

    def __init__(self, maxsize=_DISPLACEMENT_QUEUE_MAX):
        self._q = queue.Queue(maxsize=maxsize)

    def put(self, item):
        try:
            self._q.put(item, block=False)
        except queue.Full:
            try:
                self._q.get(block=False)
            except queue.Empty:
                pass
            try:
                self._q.put(item, block=False)
            except queue.Full:
                pass

    def get(self, timeout=None):
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None


class DisplacementManager(object):
    """线程安全采集管理器：会话生命周期 + 统计 + SSE 广播。"""

    def __init__(self, config=None):
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.Lock()
        self._config = config if config is not None else DISPLACEMENT_CONFIG
        self._driver = None
        self._thread = None
        self._poll_thread = None
        self._stop_event = threading.Event()
        self._subscribers = set()
        self._tare = {1: 0.0, 2: 0.0}
        self._last_raw_d1 = None
        self._last_raw_d2 = None
        self._history = deque(maxlen=_HISTORY_MAX)
        self._rate_samples = 0
        self._rate_t0 = None
        self._last_measured_rate = None
        self.connected = False
        self.running = False
        self.port = ""
        self.transport = "none"
        self.mode = "single_cont"
        self.channel = 1
        self.rate = DEFAULT_CONFIG["rate"]
        self.filter = DEFAULT_CONFIG["filter"]
        self.gain = 1
        self.smooth_window = 1
        self.time_window_s = TIME_WINDOW_DEFAULT
        self.formula = None
        self.formula_error = None
        self.alarm = False
        self.recording = False
        self.recorder = None
        self.recording_path = None
        self.recording_dir = ""
        self.last_error = None

    # -- 公共接口 -----------------------------------------------------------

    def status(self):
        with self._lock:
            cfg = self._config.get_config()
            ch1 = self._channel_reading(1)
            ch2 = self._channel_reading(2)
            return {
                "connected": self.connected,
                "running": self.running,
                "port": self.port,
                "transport": self.transport,
                "mode": self.mode,
                "channel": self.channel,
                "rate": self.rate,
                "filter": self.filter,
                "gain": self.gain,
                "smooth_window": self.smooth_window,
                "measured_rate_hz": self._measured_rate(),
                "time_window_s": self.time_window_s,
                "sample_count": len(self._history),
                "ch1": ch1,
                "ch2": ch2,
                "formula": self.formula,
                "formula_error": self.formula_error,
                "alarm": self.alarm,
                "recording": {
                    "active": self.recording,
                    "path": self.recording_path,
                    "count": self.recorder.count if self.recorder is not None else 0,
                    "output_dir": self.recording_dir,
                },
                "history": self._visible_history_locked(),
                "last_error": self.last_error,
                "config": cfg,
                "options": {
                    "single_cont_rates": _sorted_rates(SINGLE_CONT_RATES),
                    "dual_cont_rates": _sorted_rates(DUAL_CONT_RATES),
                    "filter_samples": _sorted_filters(),
                    "smooth_windows": list(SMOOTH_WINDOWS),
                    "time_windows": list(TIME_WINDOWS),
                },
            }

    def get_history_range(self, start_ts, end_ts=None):
        """返回 [start_ts, end_ts] 内所有有限 CH1 采样 (t_abs, 已归零距离_mm)。

        线程安全；用于一键采集结束时按位移传感器整段历史计算标准差。
        d1 为传感器原始距离（电压换算），减去 self._tare[1] 得到相对零点距离。
        """
        with self._lock:
            try:
                start = float(start_ts)
            except (TypeError, ValueError):
                return []
            if end_ts is None:
                end = float("inf")
            else:
                try:
                    end = float(end_ts)
                except (TypeError, ValueError):
                    end = float("inf")
            tare = float(self._tare.get(1, 0.0) or 0.0)
            out = []
            for point in self._history:
                t_abs = point.get("t_abs")
                if t_abs is None:
                    continue
                try:
                    t_abs = float(t_abs)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(t_abs):
                    continue
                if t_abs < start - 1e-9 or t_abs > end + 1e-9:
                    continue
                d1 = point.get("d1")
                if d1 is None:
                    continue
                try:
                    d1 = float(d1)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(d1):
                    continue
                out.append((t_abs, d1 - tare))
            return out

    def get_history_range_full(self, start_ts, end_ts=None):
        """返回 [start_ts, end_ts] 内所有有限采样 (t_abs, d1_tared, d1_raw,
        v1, d2_tared, v2, formula)。

        线程安全；供一键采集导出 Sheet 3 使用：d1/d2 为电压换算的原始距离，
        d1_tared/d2_tared 减去各自归零量，v1/v2 为原始电压，formula 为双通道公式。"""
        with self._lock:
            try:
                start = float(start_ts)
            except (TypeError, ValueError):
                return []
            if end_ts is None:
                end = float("inf")
            else:
                try:
                    end = float(end_ts)
                except (TypeError, ValueError):
                    end = float("inf")
            tare1 = float(self._tare.get(1, 0.0) or 0.0)
            tare2 = float(self._tare.get(2, 0.0) or 0.0)
            out = []
            for point in self._history:
                t_abs = point.get("t_abs")
                if t_abs is None:
                    continue
                try:
                    t_abs = float(t_abs)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(t_abs):
                    continue
                if t_abs < start - 1e-9 or t_abs > end + 1e-9:
                    continue
                d1 = point.get("d1")
                v1 = point.get("v1")
                d2 = point.get("d2")
                v2 = point.get("v2")
                formula = point.get("formula")
                d1_raw = None
                d1_tared = None
                if d1 is not None:
                    try:
                        d1_raw = float(d1)
                        if math.isfinite(d1_raw):
                            d1_tared = d1_raw - tare1
                    except (TypeError, ValueError):
                        d1_raw = None
                        d1_tared = None
                d2_raw = None
                d2_tared = None
                if d2 is not None:
                    try:
                        d2_raw = float(d2)
                        if math.isfinite(d2_raw):
                            d2_tared = d2_raw - tare2
                    except (TypeError, ValueError):
                        d2_raw = None
                        d2_tared = None
                out.append((t_abs, d1_tared, d1_raw, v1, d2_tared, d2_raw, v2, formula))
            return out

    def _channel_reading(self, channel):
        voltage = None
        raw = None
        values = []
        key_d = "d1" if channel == 1 else "d2"
        key_v = "v1" if channel == 1 else "v2"
        for point in self._history:
            val = point.get(key_d)
            if val is not None:
                values.append(val)
        for point in reversed(self._history):
            raw = point.get(key_d)
            voltage = point.get(key_v)
            if raw is not None or voltage is not None:
                break
        tare = self._tare.get(channel, 0.0)
        smoothed = moving_average(values, self.smooth_window) if values else raw
        distance = (smoothed - tare) if smoothed is not None else None
        cal = sensor_of(self._config.get_config(), channel)
        alarm = False
        overvoltage = False
        if voltage is not None and voltage > 5.1:
            overvoltage = True
            alarm = True
        if distance is not None and not distance_in_range(
                distance, cal["upper_limit"], cal["lower_limit"]):
            alarm = True
        return {
            "distance_mm": distance,
            "raw_distance_mm": raw,
            "voltage_v": voltage,
            "tare_mm": tare,
            "alarm": alarm,
            "overvoltage": overvoltage,
        }

    def _visible_history_locked(self):
        # 按当前时间窗口截取可见历史，并做有界下采样。
        # 内部缓冲保留最长 300 s；status() 只下发最近 time_window_s 秒的
        # 波形，且点数不超过 _STATUS_HISTORY_MAX，保证 SSE 帧保持轻量。
        history = self._history
        if not history:
            return []
        newest_t = history[-1].get("t")
        if newest_t is None or not math.isfinite(float(newest_t)):
            newest_t = history[-1].get("t_abs", 0.0)
        window = max(1.0, float(self.time_window_s or TIME_WINDOW_DEFAULT))
        floor_t = float(newest_t) - window - 1e-6
        windowed = [p for p in history if float(p.get("t", 0.0)) >= floor_t]
        if len(windowed) <= _STATUS_HISTORY_MAX:
            return windowed
        # 每个桶最多输出 min/max 2 个点，预留首尾端点，保证总数 <= _STATUS_HISTORY_MAX 且覆盖完整 [t0, t1]。
        bucket_count = max(1, (_STATUS_HISTORY_MAX - 2) // 2)
        span = max(1e-9, float(windowed[-1].get("t", 0.0)) - float(windowed[0].get("t", 0.0)))
        bucket_span = span / bucket_count
        buckets = [[] for _ in range(bucket_count)]
        for point in windowed:
            idx = int((float(point.get("t", 0.0)) - float(windowed[0].get("t", 0.0))) / bucket_span)
            if idx < 0:
                idx = 0
            elif idx >= bucket_count:
                idx = bucket_count - 1
            buckets[idx].append(point)
        out = []
        for bucket in buckets:
            if bucket:
                out.extend(_bucket_extrema(bucket))
        if out and windowed:
            if float(out[0].get("t", 0.0)) - float(windowed[0].get("t", 0.0)) > 1e-9:
                out.insert(0, windowed[0])
            if float(out[-1].get("t", 0.0)) - float(windowed[-1].get("t", 0.0)) < -1e-9:
                out.append(windowed[-1])
        return out[:_STATUS_HISTORY_MAX]

    def list_ports(self):
        return list_serial_ports()

    def get_config(self):
        return self._config.get_config()

    def update_config(self, patch):
        self._config.update_config(patch)
        with self._lock:
            cfg = self._config.get_config()
            self.smooth_window = cfg.get("smooth_window", 1)
            self.time_window_s = cfg.get("time_window_s", TIME_WINDOW_DEFAULT)
            if self._driver is not None:
                self._driver._cfg = cfg
        self._broadcast()
        return self.status()

    def start(self, port=None, mode=None, channel=None, rate=None,
             filter=None, smooth_window=None, time_window_s=None):
        overrides = {}
        if time_window_s is not None:
            overrides["time_window_s"] = time_window_s
        if port is not None:
            overrides["port"] = str(port)
        if mode is not None:
            overrides["mode"] = mode
        if channel is not None:
            overrides["channel"] = channel
        if rate is not None:
            overrides["rate"] = rate
        if filter is not None:
            overrides["filter"] = filter
        if smooth_window is not None:
            overrides["smooth_window"] = smooth_window
        if overrides:
            self._config.update_config(overrides)
        cfg = self._config.get_config()
        mode = cfg["mode"]
        if mode not in ("single_cont", "single_poll", "dual_cont"):
            raise DisplacementError("未知采集模式 %s" % mode)
        channel = cfg["channel"]
        gain = cfg.get("gain", 1)
        dual = mode == "dual_cont"
        rate_or_filter = cfg["filter"] if mode == "single_poll" else cfg["rate"]
        port = (cfg.get("port") or "").strip()

        with self._lifecycle_lock:
            if self.running:
                raise DisplacementError("采集已在运行")
            if not port:
                raise DisplacementError("未配置串口端口")
            driver = SerialDAQ280(port=port, config=cfg)
            try:
                driver.open()
            except Exception as exc:
                self.last_error = str(exc)
                self._broadcast()
                raise DisplacementError(str(exc))
            self._driver = driver
            self._stop_event = threading.Event()
            self._history.clear()
            self._rate_samples = 0
            self._rate_t0 = None
            self._last_measured_rate = None
            ports_info = list_serial_ports()
            self.transport = ports_info["transport"]
            with self._lock:
                self.connected = True
                self.running = True
                self.port = port
                self.mode = mode
                self.channel = channel
                self.rate = cfg["rate"]
                self.filter = cfg["filter"]
                self.gain = gain
                self.smooth_window = cfg.get("smooth_window", 1)
                self.time_window_s = cfg.get("time_window_s", TIME_WINDOW_DEFAULT)
                self.last_error = None
            if mode == "single_poll":
                self._poll_thread = threading.Thread(
                    target=self._poll_loop, args=(channel, rate_or_filter, gain), daemon=True)
                self._poll_thread.start()
            else:
                driver.start_continuous(dual=dual, channel=channel,
                                        rate_or_filter=rate_or_filter, gain=gain)
            self._thread = threading.Thread(target=self._pump_loop, daemon=True)
            self._thread.start()
            self._broadcast()
            return self.status()

    def _poll_loop(self, channel, filter_samples, gain):
        try:
            while not self._stop_event.is_set():
                v = self._driver.poll_once(channel, filter_samples, gain)
                t = time.time() - self._driver._t0
                cal = sensor_of(self._driver._cfg, channel)
                d = voltage_to_distance(v, cal["vout_min"], cal["vout_max"],
                                        cal["distance_min"], cal["distance_max"],
                                        cal["zero_offset"])
                self._driver._queue.put(Sample(t, 0, v, d))
                time.sleep(0.01)
        except Exception:
            pass

    def stop(self):
        with self._lifecycle_lock:
            driver, self._driver = self._driver, None
            self._stop_event.set()
            if driver is not None:
                try:
                    driver.stop()
                except Exception:
                    pass
                try:
                    driver.close()
                except Exception:
                    pass
            with self._lock:
                self.connected = False
                self.running = False
                self.formula = None
            self._broadcast()
            return self.status()

    def tare(self, channel):
        with self._lock:
            if channel == "reset":
                self._tare = {1: 0.0, 2: 0.0}
            elif channel in (1, 2):
                raw = self._last_raw_d1 if channel == 1 else self._last_raw_d2
                if raw is None:
                    raise DisplacementError("尚无采样数据，无法归零")
                self._tare[channel] = raw
            else:
                raise DisplacementError("channel 必须为 1、2 或 'reset'")
            self._broadcast()
            return self.status()

    def reset_tare(self):
        return self.tare("reset")

    def start_recording(self, output_dir=None):
        with self._lifecycle_lock:
            cfg = self._config.get_config()
            raw_dir = (output_dir or "").strip() or (cfg.get("output_dir") or "").strip()
            if not raw_dir or raw_dir == "recordings":
                directory = str(default_data_dir() / "displacement_recordings")
            else:
                directory = raw_dir
            if self.recorder is not None:
                try:
                    self.recorder.close()
                except Exception:
                    pass
            recorder = CSVRecorder(directory=directory)
            recorder.open()
            with self._lock:
                self.recorder = recorder
                self.recording = True
                self.recording_path = recorder.path
                self.recording_dir = directory
            self._broadcast()
            return self.status()

    def stop_recording(self):
        with self._lifecycle_lock:
            recorder, self.recorder = self.recorder, None
            if recorder is not None:
                try:
                    recorder.close()
                except Exception:
                    pass
            with self._lock:
                self.recording = False
                self.recording_path = None
            self._broadcast()
            return self.status()

    def subscribe(self):
        q = _DisplacementQueue()
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subscribers.discard(q)

    def shutdown(self):
        try:
            self.stop()
        except Exception:
            pass
        try:
            self.stop_recording()
        except Exception:
            pass
        with self._lock:
            for q in list(self._subscribers):
                try:
                    q.put(DISPLACEMENT_CLOSE_SENTINEL)
                except Exception:
                    pass
            self._subscribers.clear()

    # -- 内部 ----------------------------------------------------------------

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

    def _pump_loop(self):
        while not self._stop_event.is_set():
            try:
                self._pump_once()
            except Exception as exc:
                with self._lock:
                    self.last_error = str(exc)
            time.sleep(_PUMP_INTERVAL)

    def _pump_once(self):
        samples = []
        if self._driver is not None:
            samples = self._driver.drain()
        if not samples:
            return
        now = time.time()
        if self.recorder is not None:
            for sample in samples:
                self.recorder.write({
                    "time_s": "%.6f" % sample.t,
                    "ch1_voltage_v": "%.6f" % sample.v1,
                    "ch1_distance_mm": "%.6f" % sample.d1,
                    "ch2_voltage_v": ("%.6f" % sample.v2) if sample.dual else "",
                    "ch2_distance_mm": ("%.6f" % sample.d2) if sample.dual else "",
                    "formula": ("%.6f" % sample.formula) if sample.formula is not None else "",
                })
        downsampled = self._downsample_samples(samples, _WAVE_POINTS_PER_PUMP)
        for sample in downsampled:
            self._history.append({
                "t": sample.t,
                "t_abs": now,
                "d1": sample.d1,
                "v1": sample.v1,
                "d2": sample.d2 if sample.dual else None,
                "v2": sample.v2 if sample.dual else None,
                "formula": sample.formula,
            })
        cutoff = time.time() - _MAX_WAVE_WINDOW_SECONDS
        while self._history and self._history[0].get("t_abs", 0.0) < cutoff:
            self._history.popleft()
        sample = samples[-1]
        window = self.smooth_window
        raw_values1 = [point["d1"] for point in self._history][-max(1, window):]
        disp1 = moving_average(raw_values1, window)
        if disp1 is not None:
            disp1 -= self._tare[1]
        else:
            disp1 = (sample.d1 - self._tare[1]) if sample.d1 is not None else None
        self._last_raw_d1 = sample.d1
        self.formula = sample.formula
        if sample.dual:
            self._last_raw_d2 = sample.d2
            raw_values2 = [point["d2"] for point in self._history if point["d2"] is not None][-max(1, window):]
            disp2 = moving_average(raw_values2, window)
            if disp2 is not None:
                disp2 -= self._tare[2]
            else:
                disp2 = (sample.d2 - self._tare[2]) if sample.d2 is not None else None
        else:
            disp2 = None
        self.alarm = self._compute_alarm(sample, disp1, disp2)
        self._record_rate(len(samples))
        self._broadcast()

    def _compute_alarm(self, sample, disp1, disp2):
        cal = sensor_of(self._config.get_config(), 1)
        d1_alarm = (sample.d1 - self._tare[1]) if sample.d1 is not None else None
        if d1_alarm is not None and not distance_in_range(
                d1_alarm, cal["upper_limit"], cal["lower_limit"]):
            return True
        if sample.v1 is not None and sample.v1 > 5.1:
            return True
        if sample.dual:
            cal2 = sensor_of(self._config.get_config(), 2)
            d2_alarm = (sample.d2 - self._tare[2]) if sample.d2 is not None else None
            if d2_alarm is not None and not distance_in_range(
                    d2_alarm, cal2["upper_limit"], cal2["lower_limit"]):
                return True
            if sample.v2 is not None and sample.v2 > 5.1:
                return True
        return False

    def _record_rate(self, count):
        now = time.time()
        if self._rate_t0 is None:
            self._rate_t0 = now
            self._rate_samples = 0
        self._rate_samples += count
        elapsed = now - self._rate_t0
        if elapsed >= _RATE_WINDOW_SECONDS:
            self._last_measured_rate = self._rate_samples / elapsed
            self._rate_samples = 0
            self._rate_t0 = now

    def _measured_rate(self):
        if not self.running:
            return None
        if self._last_measured_rate is not None:
            return self._last_measured_rate
        if self._rate_t0 is None or self._rate_samples <= 0:
            return None
        elapsed = time.time() - self._rate_t0
        if elapsed <= 0.05:
            return None
        return self._rate_samples / elapsed

    @staticmethod
    def _downsample_samples(samples, max_points):
        n = len(samples)
        if n <= max_points or n == 0:
            return list(samples)
        step = float(n - 1) / float(max_points - 1) if max_points > 1 else 0.0
        out = []
        for i in range(max_points):
            if i == max_points - 1:
                idx = n - 1
            else:
                idx = int(i * step)
                if idx >= n:
                    idx = n - 1
            out.append(samples[idx])
        return out


DISPLACEMENT_CONFIG = DisplacementConfig()
DISPLACEMENT_MANAGER = DisplacementManager()
DISPLACEMENT_CLOSE_SENTINEL = object()


# ---------------------------------------------------------------------------
# 只读诊断探针
# ---------------------------------------------------------------------------

def probe_daq280_displacement(manager=None, config=None):
    """只读诊断：绝不打开串口；严格区分 USB DAQ-280G（FTDI / USB 串口）与蓝牙虚拟串口。"""
    cfg = config if config is not None else DISPLACEMENT_CONFIG.get_config()
    port = (cfg.get("port") or "").strip()
    evidence = []

    mgr = manager if manager is not None else (DISPLACEMENT_MANAGER if config is None else None)
    if mgr is not None:
        try:
            state = mgr.status()
            if state.get("connected") or state.get("running"):
                return {
                    "id": "displacement",
                    "name": "位移传感器（松下 HG-C1100 / DAQ-280G）",
                    "state": "ok",
                    "ready": True,
                    "configured": True,
                    "driver": state.get("transport") or "serial",
                    "devices": [],
                    "summary": "位移传感器已连接并采集（%s，%s）" % (
                        state.get("mode", ""), state.get("port", "")),
                    "guidance": "位移传感器会话已建立；实时采集由 DisplacementManager 维护。",
                    "evidence": ["DisplacementManager 正在运行（%s）" % state.get("port", "")],
                    "last_error": state.get("last_error"),
                }
        except Exception as exc:
            evidence.append("读取 DisplacementManager 状态失败：%s" % exc)

    info = list_serial_ports()
    transport = info["transport"]
    all_ports = info["ports"]
    daq_devices = [item for item in all_ports if item.get("is_daq280")]
    ignored_ports = [item for item in all_ports if not item.get("is_daq280")]
    configured = bool(port)
    recommended = info.get("recommended_port")
    reported_devices = list(daq_devices)

    if configured:
        matched = next((item for item in all_ports if item["device"].upper() == port.upper()), None)
        if matched is None:
            state, ready = "error", False
            summary = "已配置串口 %s 未检测到" % port
            guidance = "请检查 USB DAQ-280G 接线与 FTDI 驱动，或在实验页刷新并重新选择端口。"
        elif matched.get("port_kind") == "bluetooth":
            state, ready = "error", False
            summary = "已配置端口 %s 为蓝牙虚拟串口，非 USB DAQ-280G 采集器" % port
            guidance = "请清空错误串口或接入 USB DAQ-280G 后选择其 FTDI USB 串口。"
        else:
            state, ready = "ok", True
            reported_devices = [matched]
            summary = "已配置串口 %s 已检测到" % matched["device"]
            guidance = "已配置端口可用；请在实验页启动采集。"
    elif daq_devices:
        state, ready = "ok", True
        summary = "检测到 USB DAQ-280G 串口 %s" % (recommended or daq_devices[0]["device"])
        guidance = "采集器串口就绪；请在实验页启动采集。"
    elif transport == "none":
        state, ready = "error", False
        summary = "无可用串口传输能力"
        guidance = "请安装 pyserial 或在 Windows 平台运行后重试。"
    else:
        state, ready = "error", False
        summary = "未检测到已连接的 USB DAQ-280G 位移采集器"
        guidance = "请通过 USB 连接松下位移传感器采集器（安装 FTDI CDM 驱动）后重新检测。"

    if daq_devices:
        evidence.append("检测到 %d 个 USB 串口：%s" % (
            len(daq_devices), "、".join("%s (%s)" % (d["device"], d.get("description", "")) for d in daq_devices)))
    else:
        evidence.append("未检测到 USB DAQ-280G / FTDI 串口")
    if ignored_ports:
        evidence.append("已忽略 %d 个非 USB 虚拟/系统串口：%s" % (
            len(ignored_ports), "、".join("%s (%s)" % (d["device"], d.get("description", "")) for d in ignored_ports)))
    evidence.append("串口传输：%s" % transport)

    return {
        "id": "displacement",
        "name": "位移传感器（松下 HG-C1100 / DAQ-280G）",
        "state": state, "ready": ready, "configured": configured,
        "driver": transport, "devices": reported_devices,
        "summary": summary, "guidance": guidance, "evidence": evidence,
        "last_error": None,
    }

