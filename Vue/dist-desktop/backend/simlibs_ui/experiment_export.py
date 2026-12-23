# -*- coding: utf-8 -*-
"""一键联合采集实验数据导出：纯标准库生成 3 表 .xlsx 工作簿。

职责：
  - build_xlsx(sheets)：纯 zipfile + XML 写出合法 OOXML 工作簿（无第三方依赖）。
  - build_one_click_export_xlsx(...)：汇总光谱仪 / 能量计 / 位移台与位移传感器数据，
    生成 Spectrometer / EnergyMeter / StageAndDisplacement 三张工作表。
"""
from __future__ import annotations

import io
import math
import re
import time
import zipfile
from datetime import datetime
from xml.sax.saxutils import escape

XLSX_MEDIA_TYPE = (
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
_SHEET_NAME_RE = re.compile(r'^[^\[\]:*?/\\]{1,31}$')


# ---------------------------------------------------------------------------
# 低层 OOXML 写出
# ---------------------------------------------------------------------------

def _col_letter(index):
    """1-based 列号 -> 列字母（A, B, ... AA）。"""
    letters = ''
    while index > 0:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _num_text(value):
    """数值单元格的 <v> 文本：最短往返表示，非法浮点回退字符串。"""
    if isinstance(value, int):
        return str(value)
    number = float(value)
    if math.isnan(number) or math.isinf(number):
        return str(value)
    return repr(number)


def _cell_xml(value, row, col):
    """单个单元格的 XML；空值返回 None。"""
    ref = '%s%d' % (_col_letter(col), row)
    if value is None:
        return None
    if isinstance(value, bool):
        return '<c r="%s" t="b"><v>%d</v></c>' % (ref, 1 if value else 0)
    if isinstance(value, (int, float)):
        return '<c r="%s"><v>%s</v></c>' % (ref, _num_text(value))
    text = escape(str(value))
    return ('<c r="%s" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>'
            % (ref, text))


def _sheet_xml(rows, col_widths=None):
    parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
    ]
    if col_widths:
        cols = ''.join('<col min="%d" max="%d" width="%s" customWidth="1"/>'
                       % (i, i, width)
                       for i, width in enumerate(col_widths, start=1))
        parts.append('<cols>%s</cols>' % cols)
    parts.append('<sheetData>')
    for row_index, row in enumerate(rows, start=1):
        cells = []
        for col_index, value in enumerate(row, start=1):
            xml = _cell_xml(value, row_index, col_index)
            if xml is not None:
                cells.append(xml)
        if cells:
            parts.append('<row r="%d">%s</row>' % (row_index, ''.join(cells)))
    parts.append('</sheetData></worksheet>')
    return ''.join(parts)


_STYLES_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
    '<borders count="1"><border/></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
    '</styleSheet>')


def _content_types(sheet_count):
    overrides = [
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
    ]
    for i in range(1, sheet_count + 1):
        overrides.append(
            '<Override PartName="/xl/worksheets/sheet%d.xml" ContentType='
            '"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % i)
    overrides.append(
        '<Override PartName="/xl/styles.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '%s</Types>' % ''.join(overrides))


def _root_rels():
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>')


def _workbook_xml(sheet_names):
    sheets = ''.join('<sheet name="%s" sheetId="%d" r:id="rId%d"/>'
                     % (escape(name), i, i)
                     for i, name in enumerate(sheet_names, start=1))
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets>%s</sheets></workbook>' % sheets)


def _workbook_rels(sheet_count):
    rels = [
        '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet%d.xml"/>'
        % (i, i)
        for i in range(1, sheet_count + 1)]
    rels.append(
        '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        % (sheet_count + 1))
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '%s</Relationships>' % ''.join(rels))


def build_xlsx(sheets):
    """把 [{name, rows, col_widths?}] 写成合法 .xlsx 字节。

    纯标准库实现：zipfile 打包 + 手写 OOXML part；数值/字符串/布尔单元格，
    inline string 避免 sharedStrings，XML 全部转义，工作表名做合法性校验。
    """
    if not isinstance(sheets, (list, tuple)) or not sheets:
        raise ValueError('sheets 不能为空')
    names = []
    for sheet in sheets:
        if not isinstance(sheet, dict) or 'name' not in sheet or 'rows' not in sheet:
            raise ValueError('每个工作表需要 name 与 rows 字段')
        name = str(sheet['name'])
        if not _SHEET_NAME_RE.match(name):
            raise ValueError('工作表名非法：%r' % name)
        if name in names:
            raise ValueError('工作表名重复：%s' % name)
        names.append(name)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', _content_types(len(sheets)))
        archive.writestr('_rels/.rels', _root_rels())
        archive.writestr('xl/workbook.xml', _workbook_xml(names))
        archive.writestr('xl/_rels/workbook.xml.rels', _workbook_rels(len(sheets)))
        archive.writestr('xl/styles.xml', _STYLES_XML)
        for i, sheet in enumerate(sheets, start=1):
            archive.writestr(
                'xl/worksheets/sheet%d.xml' % i,
                _sheet_xml(sheet['rows'], sheet.get('col_widths')))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 一键采集数据汇总
# ---------------------------------------------------------------------------

_ENERGY_UNIT_TO_JOULES = {
    'j': 1.0, 'kj': 1e3, 'mj': 1e-3, 'uj': 1e-6, 'µj': 1e-6, 'nj': 1e-9,
}

_KV_HEADER = ['参数', '值']
_KV_WIDTHS = [34, 46]


def _safe_call(fn, default=None):
    try:
        result = fn()
    except Exception:
        return default
    return default if result is None else result


def _fmt_ts(ts):
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return None
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(ts):
        return None
    try:
        return datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S')
    except (OSError, ValueError, OverflowError):
        return None


def _elapsed_s(ts, base):
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return None
    if not isinstance(base, (int, float)) or isinstance(base, bool):
        return None
    try:
        value = float(ts) - float(base)
    except (TypeError, ValueError):
        return None
    return round(value, 6) if math.isfinite(value) else None


def _kv(items):
    rows = [_KV_HEADER]
    rows.extend([str(key), value] for key, value in items)
    return rows


def _peak_of(intensities, wavelengths):
    best = None
    for i, value in enumerate(intensities):
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        try:
            value = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        if best is None or value > best[0]:
            best = (value, wavelengths[i] if i < len(wavelengths) else None)
    if best is None:
        return None, None
    return best[0], best[1]


def _build_spectrometer_sheet(coordinator, spectrometer):
    status = _safe_call(lambda: spectrometer.status(), {}) or {}
    run_id = _safe_call(lambda: getattr(spectrometer, 'run_id', None))
    run = _safe_call(lambda: spectrometer.read_latest()) or {}
    frames = []
    preview_frames = getattr(spectrometer, 'preview_frames', None)
    if callable(preview_frames):
        frames = _safe_call(lambda: list(preview_frames(run_id, after=0, limit=100000)), []) or []
    if not frames and isinstance(run, dict):
        latest = run.get('latest_frame') if isinstance(run.get('latest_frame'), dict) else None
        if latest is not None:
            frames = [latest]

    applied = status.get('applied_settings') or run.get('applied_settings') or {}
    if not isinstance(applied, dict):
        applied = {}
    device = status.get('device') or {}
    if not isinstance(device, dict):
        device = {}

    wavelengths = run.get('wavelengths') or getattr(spectrometer, 'wavelengths', None) or []
    if not isinstance(wavelengths, list):
        wavelengths = []
    wavelengths = [float(w) for w in wavelengths
                   if isinstance(w, (int, float)) and not isinstance(w, bool)]

    matrix_frames = []
    dark_col = None
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        intensities = frame.get('intensities')
        if not isinstance(intensities, list):
            continue
        intensities = [float(v) if isinstance(v, (int, float)) and not isinstance(v, bool)
                       else None for v in intensities]
        matrix_frames.append(intensities)
        dark = frame.get('dark_intensities')
        if dark_col is None and isinstance(dark, list) and len(dark) == len(wavelengths):
            dark_col = [float(v) if isinstance(v, (int, float)) and not isinstance(v, bool)
                        else None for v in dark]
    if dark_col is None and isinstance(run.get('dark_intensities'), list):
        dark_run = run.get('dark_intensities')
        if len(dark_run) == len(wavelengths):
            dark_col = [float(v) if isinstance(v, (int, float)) and not isinstance(v, bool)
                        else None for v in dark_run]

    global_peak_intensity = None
    global_peak_wavelength = None
    saturated_any = False
    for intensities in matrix_frames:
        peak, peak_w = _peak_of(intensities, wavelengths)
        if peak is not None and (global_peak_intensity is None or peak > global_peak_intensity):
            global_peak_intensity = peak
            global_peak_wavelength = peak_w
    for frame in frames:
        if isinstance(frame, dict) and frame.get('saturated'):
            saturated_any = True

    coordinator_status = _safe_call(lambda: coordinator.status(), {}) or {}
    items = [
        ('导出时间', datetime.now().strftime('%Y-%m-%d %H:%M:%S')),
        ('spec_run_id', run_id or status.get('run_id')),
        ('采集开始时间', _fmt_ts(coordinator_status.get('started_at'))),
        ('位移台开始时间', _fmt_ts(coordinator_status.get('stage_started_at'))),
        ('结束时间', _fmt_ts(coordinator_status.get('ended_at'))),
        ('最终阶段', coordinator_status.get('phase')),
        ('最终消息', coordinator_status.get('message')),
        ('请求帧数', status.get('frame_count')),
        ('实际采集帧数', status.get('frames_acquired')),
        ('光谱仪驱动', status.get('driver') or device.get('driver')),
        ('光谱仪型号', status.get('model') or device.get('model')),
        ('序列号', status.get('serial_number') or device.get('serial_number')),
        ('像素数', status.get('pixel_count') or device.get('pixel_count')),
        ('波长范围 (nm)', status.get('wavelength_range_nm')
         or [status.get('wavelength_nm_min'), status.get('wavelength_nm_max')]),
        ('模式 (mode)', applied.get('mode') or status.get('mode')),
        ('触发模式', applied.get('trigger_mode') or status.get('trigger_mode')),
        ('触发边沿', applied.get('trigger_edge') or status.get('trigger_edge')),
        ('积分时间 (ms)', applied.get('integration_time_ms') or status.get('integration_time_ms')),
        ('延迟 (us)', applied.get('delay_us') or status.get('delay_us')),
        ('平均次数 (averages_target)', applied.get('averages') or status.get('averages')),
        ('帧间隔 (ms)', applied.get('frame_interval_ms') or status.get('frame_interval_ms')),
        ('扣除暗场 (subtract_dark)', applied.get('subtract_dark')
         if applied.get('subtract_dark') is not None else status.get('subtract_dark')),
        ('全局峰值强度 (counts)', global_peak_intensity),
        ('全局峰值波长 (nm)', global_peak_wavelength),
        ('是否存在饱和帧', saturated_any),
    ]
    rows = _kv(items)
    rows.append([])
    rows.append(['帧号', '时间戳', '饱和', '峰值强度 (counts)', '峰值波长 (nm)'])
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        intensities = frame.get('intensities')
        if not isinstance(intensities, list):
            continue
        peak, peak_w = _peak_of(
            [v for v in intensities if isinstance(v, (int, float)) and not isinstance(v, bool)],
            wavelengths)
        rows.append([
            frame.get('index'),
            frame.get('acquired_at') or frame.get('timestamp_label'),
            bool(frame.get('saturated')),
            peak,
            peak_w,
        ])
    rows.append([])
    header = ['波长 (nm)']
    for i in range(1, len(matrix_frames) + 1):
        header.append('Frame %d (counts)' % i)
    if dark_col is not None:
        header.append('Dark (counts)')
    rows.append(header)
    width = max(len(wavelengths), 1)
    for i in range(width):
        row = [wavelengths[i] if i < len(wavelengths) else None]
        for intensities in matrix_frames:
            row.append(intensities[i] if i < len(intensities) else None)
        if dark_col is not None:
            row.append(dark_col[i] if i < len(dark_col) else None)
        rows.append(row)
    col_widths = [14] + [16] * max(len(matrix_frames), 1) + ([16] if dark_col is not None else [])
    return {'name': 'Spectrometer', 'rows': rows, 'col_widths': col_widths}


def _energy_joules(value, unit):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    factor = _ENERGY_UNIT_TO_JOULES.get(str(unit or '').strip().lower())
    if factor is None:
        return None
    try:
        return round(float(value) * factor, 9)
    except (TypeError, ValueError):
        return None


def _build_energymeter_sheet(coordinator, energymeter):
    status = _safe_call(lambda: energymeter.status(), {}) or {}
    history = status.get('history')
    if not isinstance(history, list):
        history = []
    coordinator_status = _safe_call(lambda: coordinator.status(), {}) or {}
    stage_started_at = coordinator_status.get('stage_started_at')
    base_ts = stage_started_at if isinstance(stage_started_at, (int, float)) and not isinstance(stage_started_at, bool) else None

    items = [
        ('设备型号', status.get('model')),
        ('序列号', status.get('serial_number')),
        ('传感器名称', status.get('sensor_name')),
        ('模式', status.get('mode')),
        ('显示单位', status.get('unit')),
        ('波长 (nm)', status.get('wavelength_nm')),
        ('量程 (配置)', status.get('range_value')),
        ('量程 (实际)', status.get('range_current')),
        ('触发阈值 (%)', status.get('trigger_threshold')),
        ('avg_count', status.get('avg_count')),
        ('关联依据', status.get('association_basis')),
        ('脉冲数', status.get('shot_count')),
        ('预期脉冲数 (frames * averages)', status.get('expected_shots')),
        ('平均值', status.get('mean')),
        ('样本标准差', status.get('std')),
        ('RSD (%)', status.get('rsd')),
        ('最小值', status.get('min')),
        ('最大值', status.get('max')),
    ]
    rows = _kv(items)
    if not history:
        rows.append([])
        rows.append(['状态', '本轮未启用或无能量计数据'])
        return {'name': 'EnergyMeter', 'rows': rows, 'col_widths': _KV_WIDTHS}

    rows.append([])
    rows.append([
        'Shot #', 'Timestamp', 'Elapsed (s)', 'Energy (%s)' % (status.get('unit') or 'display'),
        'Energy (J)', 'Spec Frame #', 'Sub-Shot #',
        'Stage X (mm)', 'Stage Y (mm)',
        'Displacement CH1 (mm)', 'Displacement CH2 (mm)', 'Match Basis',
    ])
    for index, point in enumerate(history, start=1):
        if not isinstance(point, dict):
            continue
        timestamp = point.get('timestamp')
        energy = point.get('value')
        rows.append([
            index,
            _fmt_ts(timestamp),
            _elapsed_s(timestamp, base_ts),
            energy,
            _energy_joules(energy, status.get('unit')),
            point.get('spec_frame_index'),
            point.get('spec_sub_shot_index'),
            point.get('stage_x'),
            point.get('stage_y'),
            point.get('displacement_mm'),
            point.get('displacement_ch2_mm'),
            point.get('match_basis'),
        ])
    col_widths = [8, 20, 12, 16, 12, 13, 11, 12, 12, 17, 17, 14]
    return {'name': 'EnergyMeter', 'rows': rows, 'col_widths': col_widths}


def _motion_axis(x_moving, y_moving):
    if x_moving and y_moving:
        return 'XY'
    if x_moving:
        return 'X'
    if y_moving:
        return 'Y'
    return 'Idle'


def _stage_params(coordinator):
    params = {}
    try:
        params = dict(getattr(coordinator, '_last_stage_params', {}) or {})
    except Exception:
        params = {}
    status = _safe_call(lambda: coordinator.status(), {}) or {}
    stage_start = status.get('stage_start_x') if 'stage_start_x' in status else status.get('stage_start')
    script = getattr(coordinator, '_last_stage_script', None)
    items = [
        ('x_speed', params.get('x_speed')),
        ('y_speed', params.get('y_speed')),
        ('x_acc', params.get('x_acc')),
        ('y_acc', params.get('y_acc')),
        ('起始坐标 X (mm)', status.get('stage_start_x')),
        ('起始坐标 Y (mm)', status.get('stage_start_y')),
        ('执行的 stage_lines 脚本', script),
    ]
    return items


def _displacement_params(displacement):
    config = _safe_call(lambda: displacement.get_config(), {}) or {}
    status = _safe_call(lambda: displacement.status(), {}) or {}
    sensor = config.get('sensor') if isinstance(config.get('sensor'), dict) else {}
    ch1 = sensor.get('ch1') if isinstance(sensor.get('ch1'), dict) else {}
    ch2 = sensor.get('ch2') if isinstance(sensor.get('ch2'), dict) else {}
    status_ch1 = status.get('ch1') if isinstance(status.get('ch1'), dict) else {}
    status_ch2 = status.get('ch2') if isinstance(status.get('ch2'), dict) else {}
    items = [
        ('传感器型号', 'HG-C1100 · DAQ-280G'),
        ('端口', config.get('port') or status.get('port')),
        ('采集模式', config.get('mode') or status.get('mode')),
        ('采样率 (Hz)', config.get('rate') or status.get('rate')),
        ('滤波器', config.get('filter') or status.get('filter')),
        ('平滑窗口', config.get('smooth_window') or status.get('smooth_window')),
        ('归零偏移 CH1 (mm)', status_ch1.get('tare_mm', config.get('tare', {}).get('ch1')) if isinstance(status_ch1, dict) else None),
        ('归零偏移 CH2 (mm)', status_ch2.get('tare_mm') if isinstance(status_ch2, dict) else None),
        ('CH1 vout_min (V)', ch1.get('vout_min')),
        ('CH1 vout_max (V)', ch1.get('vout_max')),
        ('CH1 distance_min (mm)', ch1.get('distance_min')),
        ('CH1 distance_max (mm)', ch1.get('distance_max')),
        ('CH1 上限 (mm)', ch1.get('upper_limit')),
        ('CH1 下限 (mm)', ch1.get('lower_limit')),
        ('CH2 vout_min (V)', ch2.get('vout_min')),
        ('CH2 vout_max (V)', ch2.get('vout_max')),
        ('CH2 distance_min (mm)', ch2.get('distance_min')),
        ('CH2 distance_max (mm)', ch2.get('distance_max')),
        ('CH2 上限 (mm)', ch2.get('upper_limit')),
        ('CH2 下限 (mm)', ch2.get('lower_limit')),
        ('双通道公式', sensor.get('dual_formula')),
    ]
    return items


def _build_stage_displacement_sheet(coordinator, displacement):
    coordinator_status = _safe_call(lambda: coordinator.status(), {}) or {}
    stage_started_at = coordinator_status.get('stage_started_at')
    base_ts = stage_started_at if isinstance(stage_started_at, (int, float)) and not isinstance(stage_started_at, bool) else None
    rows = _kv(_stage_params(coordinator))
    rows.extend(_kv(_displacement_params(displacement)))

    stats = _safe_call(lambda: coordinator.get_displacement_stats(), None)
    if isinstance(stats, dict):
        for axis, label in (('overall', '总体'), ('x', 'X 轴运动'), ('y', 'Y 轴运动')):
            block = stats.get(axis)
            if not isinstance(block, dict):
                continue
            rows.append(['', ''])
            rows.append(['%s 标准差 (mm)' % label, block.get('std_mm')])
            rows.append(['%s 样本数' % label, block.get('count')])
            rows.append(['%s 平均值 (mm)' % label, block.get('mean_mm')])
            rows.append(['%s 最小-最大 (mm)' % label,
                         [block.get('min_mm'), block.get('max_mm')]])
    else:
        rows.append([])
        rows.append(['位移标准差', '本轮未启用或无位移传感器数据'])

    # 位移采样 + 位移台位置对齐
    samples = []
    getter = getattr(displacement, 'get_history_range_full', None)
    if callable(getter) and isinstance(base_ts, (int, float)) and not isinstance(base_ts, bool):
        samples = _safe_call(lambda: list(getter(base_ts, time.time())), []) or []
    if not samples:
        polled = []
        try:
            polled = list(getattr(coordinator, '_displacement_polled_samples', []) or [])
        except Exception:
            polled = []
        samples = [(t, d, None, None, None, None, None, None) for (t, d) in polled]

    timeline = _safe_call(lambda: coordinator.get_motion_timeline(), []) or []
    timeline = sorted(timeline, key=lambda item: item[0])
    last_x = None
    last_y = None
    try:
        last_x = getattr(coordinator, '_last_stage_x', None)
        last_y = getattr(coordinator, '_last_stage_y', None)
    except Exception:
        pass

    import bisect
    ts_list = [item[0] for item in timeline]

    rows.append([])
    rows.append([
        'Sample #', 'Timestamp', 'Elapsed (s)', 'Stage X (mm)', 'Stage Y (mm)', 'Motion Axis',
        'CH1 Distance (mm)', 'CH1 Raw Distance (mm)', 'CH1 Voltage (V)',
        'CH2 Distance (mm)', 'CH2 Voltage (V)', 'Formula (mm)',
    ])
    if not samples:
        rows.append(['状态', '本轮未启用或无位移传感器数据'])
        return {'name': 'StageAndDisplacement', 'rows': rows, 'col_widths': _KV_WIDTHS}

    for index, sample in enumerate(samples, start=1):
        t_abs = sample[0] if sample else None
        x_pos = y_pos = None
        x_moving = y_moving = False
        if isinstance(t_abs, (int, float)) and not isinstance(t_abs, bool):
            idx = bisect.bisect_right(ts_list, float(t_abs))
            if idx > 0:
                entry = timeline[idx - 1]
                if len(entry) >= 5:
                    x_pos = entry[1]
                    y_pos = entry[2]
                    x_moving = bool(entry[3])
                    y_moving = bool(entry[4])
        if x_pos is None:
            x_pos = last_x
        if y_pos is None:
            y_pos = last_y
        rows.append([
            index,
            _fmt_ts(t_abs),
            _elapsed_s(t_abs, base_ts),
            x_pos,
            y_pos,
            _motion_axis(x_moving, y_moving),
            sample[1] if len(sample) > 1 else None,
            sample[2] if len(sample) > 2 else None,
            sample[3] if len(sample) > 3 else None,
            sample[4] if len(sample) > 4 else None,
            sample[5] if len(sample) > 5 else None,
            sample[7] if len(sample) > 7 else None,
        ])
    col_widths = [9, 20, 12, 12, 12, 12, 15, 17, 13, 15, 13, 12]
    return {'name': 'StageAndDisplacement', 'rows': rows, 'col_widths': col_widths}


def _has_exportable_data(spectrometer, energymeter, displacement, coordinator):
    frames = 0
    preview_frames = getattr(spectrometer, 'preview_frames', None)
    if callable(preview_frames):
        run_id = _safe_call(lambda: getattr(spectrometer, 'run_id', None))
        try:
            frames = len(list(preview_frames(run_id, after=0, limit=100000)) or [])
        except Exception:
            frames = 0
    energy_status = _safe_call(lambda: energymeter.status(), {}) or {}
    shots = len(energy_status.get('history') or []) if isinstance(energy_status.get('history'), list) else 0
    displacement_status = _safe_call(lambda: displacement.status(), {}) or {}
    displacement_active = bool(displacement_status.get('running'))
    stats = _safe_call(lambda: coordinator.get_displacement_stats(), None)
    return frames > 0 or shots > 0 or displacement_active or stats is not None


def build_one_click_export_xlsx(coordinator, spectrometer, energymeter, stage, displacement):
    """汇总一键联合采集数据并生成 3 表 .xlsx，返回 (filename, xlsx_bytes)。

    无任何可导出数据（无光谱帧、无能量计脉冲、无位移采样且无统计）时抛 ValueError。
    stage 参数保留以与 server 调用签名一致（位移台参数取自 coordinator 记录）。
    """
    if not _has_exportable_data(spectrometer, energymeter, displacement, coordinator):
        raise ValueError('暂无可导出的一键采集数据：没有光谱帧、能量计脉冲或位移传感器采样')
    sheets = [
        _build_spectrometer_sheet(coordinator, spectrometer),
        _build_energymeter_sheet(coordinator, energymeter),
        _build_stage_displacement_sheet(coordinator, displacement),
    ]
    filename = 'SimLIBS-experiment-%s.xlsx' % datetime.now().strftime('%Y%m%d-%H%M%S')
    return filename, build_xlsx(sheets)

