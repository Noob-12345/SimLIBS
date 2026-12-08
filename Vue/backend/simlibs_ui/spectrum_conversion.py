"""Lossless selected-spectrum conversion; AvaSoft 8 CSV/XLSX layout; instrument profiles are deliberately bounded."""
import base64
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re
import struct
import zipfile
from xml.sax.saxutils import escape

import numpy as np

TARGETS = ('raw8', 'csv', 'sif', 'xlsx')
SCHEMA = 'simlibs-selected-spectrum-v1'
MAX_FILES = 100
MAX_BYTES = 32_000_000
# AvaSoft 8 导出格式：固定 6 行表头，数值区从第 7 行开始。


def target_format(value):
    if not isinstance(value, str) or value not in TARGETS:
        raise ValueError('目标格式须为 raw8/csv/sif/xlsx')
    return value


def validate_measurement(measurement):
    xs = measurement.get('xs', []); curves = measurement.get('curves', [])
    if measurement.get('unit') not in ('nm', 'pixel') or not 2 <= len(xs) <= 1_000_000 or not 1 <= len(curves) <= 16:
        raise ValueError('转换需要有效单位、2–1M节点和1–16条曲线')
    if len(xs) * (len(curves) + 1) > 4_000_000:
        raise ValueError('转换超过4M数值')
    if len({c['id'] for c in curves}) != len(curves):
        raise ValueError('曲线ID重复')
    for values in [xs] + [c['ys'] for c in curves]:
        if len(values) != len(xs) or any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
            raise ValueError('节点长度不一致或含非有限数值')
    return measurement


def metadata(source):
    m = validate_measurement(source['measurement'])
    return dict(schema=SCHEMA, source_name=source['name'], input_sha256=source['sha256'],
                source_format=source['format'], unit=m['unit'], nodes=len(m['xs']),
                curves=[dict(id=c['id'], label=c['label']) for c in m['curves']],
                selection=source['selection'], provenance=m.get('provenance', {}),
                source_metadata=source.get('metadata', {}), processing='none; exact selected nodes; negative values retained')


def _selection_meta(source):
    provenance = source['measurement'].get('provenance') or {}
    selection = provenance.get('selection') or {}
    return selection.get('metadata') or {}


def _fmt_meta(value):
    if value is None: return ''
    if isinstance(value, str): return value
    return repr(value)


def _smoothing_text(value, integration_ms, averages):
    if value is None and (integration_ms is not None or averages is not None):
        return '0'
    return _fmt_meta(value)


def _ava_columns(sources):
    """One output column per selected curve; AvaSoft 8 column naming."""
    columns = []
    for source in sources:
        m = source['measurement']; meta = _selection_meta(source); curves = m['curves']
        for curve in curves:
            columns.append(dict(name=(source['name'] if len(curves) == 1 else f"{source['name']} ({curve['label']})"),
                               integration_ms=meta.get('integration_ms'), averages=meta.get('averages'),
                               smoothing=meta.get('smoothing'), ys=curve['ys']))
    return columns


def _merge_columns(sources):
    """Validate a merge: identical unit and identical wavelength/pixel axis (no truncation/interpolation)."""
    for source in sources: validate_measurement(source['measurement'])
    first = sources[0]['measurement']
    for source in sources[1:]:
        if source['measurement']['unit'] != first['unit']:
            raise ValueError(f"合并转化失败：单位不一致：{source['name']}（{source['measurement']['unit']}）与 {sources[0]['name']}（{first['unit']}）")
    xs0 = np.asarray(first['xs'], float)
    for source in sources[1:]:
        xs = np.asarray(source['measurement']['xs'], float)
        if len(xs) != len(xs0) or not np.allclose(xs, xs0, rtol=0, atol=1e-9):
            raise ValueError(f"合并转化失败：波长/像素轴不一致：{source['name']}（{len(xs)} 点）与 {sources[0]['name']}（{len(xs0)} 点），不会截断或插值")
    return _ava_columns(sources), first['xs'], first['unit']


def _col_letter(index):
    letters = ''
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _ava_csv(columns, xs, unit):
    out = io.StringIO(newline='')
    writer = csv.writer(out, lineterminator=chr(10))
    writer.writerow(['Filename-->'] + [c['name'] for c in columns])
    writer.writerow(['Mode/Unit-->'])
    writer.writerow(['Int.time[ms]-->'] + [_fmt_meta(c['integration_ms']) for c in columns])
    writer.writerow(['NrOfAverages-->'] + [_fmt_meta(c['averages']) for c in columns])
    writer.writerow(['Smoothing-->'] + [_smoothing_text(c['smoothing'], c['integration_ms'], c['averages']) for c in columns])
    writer.writerow(['Pixel' if unit == 'pixel' else 'Wavelength [nm]'])
    for i, x in enumerate(xs):
        writer.writerow([repr(x)] + [repr(c['ys'][i]) for c in columns])
    return out.getvalue().encode('utf-8-sig'), 'csv-avasoft8-float64-selected-v1'


def _ava_xlsx(columns, xs, unit):
    out = io.BytesIO()
    def cell(col, row, value, numeric=False):
        name = _col_letter(col) + str(row)
        return '<c r="' + name + '"><v>' + repr(value) + '</v></c>' if numeric else '<c r="' + name + '" t="inlineStr"><is><t xml:space="preserve">' + escape(str(value)) + '</t></is></c>'
    header = [
        ['Filename-->'] + [c['name'] for c in columns],
        ['Mode/Unit-->'],
        ['Int.time[ms]-->'] + [_fmt_meta(c['integration_ms']) for c in columns],
        ['NrOfAverages-->'] + [_fmt_meta(c['averages']) for c in columns],
        ['Smoothing-->'] + [_smoothing_text(c['smoothing'], c['integration_ms'], c['averages']) for c in columns],
        ['Pixel' if unit == 'pixel' else 'Wavelength [nm]'],
    ]
    rows = []
    for r, values in enumerate(header, 1):
        rows.append('<row r="' + str(r) + '">' + ''.join(cell(i, r, value) for i, value in enumerate(values)) + '</row>')
    for i, x in enumerate(xs, len(header) + 1):
        values = [x] + [c['ys'][i - len(header) - 1] for c in columns]
        rows.append('<row r="' + str(i) + '">' + ''.join(cell(j, i, value, True) for j, value in enumerate(values)) + '</row>')
    sheet = lambda body: '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + body + '</sheetData></worksheet>'
    # Fixed timestamps and ordering make the ZIP deterministic. No metadata sheet: user output stays clean.
    entries = {
        '[Content_Types].xml': '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        '_rels/.rels': '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        'xl/workbook.xml': '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Spectrum" sheetId="1" r:id="r1"/></sheets></workbook>',
        'xl/_rels/workbook.xml.rels': '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        'xl/worksheets/sheet1.xml': sheet(''.join(rows)),
    }
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, content in entries.items():
            info = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0)); info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, content.encode('utf-8'))
    return out.getvalue(), 'xlsx-avasoft8-float64-selected-v1'


def _instrument(source, target):
    """Retain actual proven instrument headers, never invent detector calibration."""
    from .spectrum_avantes import decode as ava
    from .spectrum_sif import decode as sif, MAGIC
    raw = base64.b64decode(source['raw_base64'], validate=True)
    if hashlib.sha256(raw).hexdigest() != source['sha256']: raise ValueError('原始输入SHA256不匹配')
    m = source['measurement']; selection = source['selection']
    if target == 'raw8' and raw[:5] in (b'AVS82', b'AVS84'):
        index = int(selection.get('frame', '0')); decoded = ava(raw)
        if not 0 <= index < len(decoded['frames']): raise ValueError('RAW8所选通道不存在')
        offset = 6
        for _ in range(index): offset += struct.unpack_from('<I', raw, offset)[0] + 10
        length = struct.unpack_from('<I', raw, offset)[0] + 10
        data = raw[:5] + bytes([1]) + raw[offset:offset + length]
        profile = 'avs82-84-original-channel-header-v1'
        check = ava(data)['frames'][0]
    elif target == 'sif' and raw.startswith(MAGIC):
        decoded = sif(raw)
        if len(decoded['frames']) != 1 or str(selection.get('frame')) != decoded['frames'][0]['id']:
            raise ValueError('SIF writer profile仅支持原文件单帧/单ROI/单轨道；多帧选择不能携带未选数据')
        data = raw; profile = 'sif-original-single-stream-v1'; check = decoded['frames'][0]
    else:
        raise ValueError(target.upper() + '缺少已验证的原始仪器writer profile，不能合成仪器头；请选择CSV/XLSX')
    if check['unit'] != m['unit'] or not np.array_equal(check['x'], m['xs']):
        raise ValueError('仪器writer profile不能精确保留当前轴/单位')
    selected = {c['id']: c['ys'] for c in m['curves']}
    if set(check['curves']) != set(selected) or any(not np.array_equal(check['curves'][key], selected[key]) for key in selected):
        raise ValueError('仪器writer profile需要选择原始完整通道向量，不能携带未选曲线或量化数值')
    return data, profile


def encode(source, target):
    target_format(target); validate_measurement(source['measurement'])
    if target in ('csv', 'xlsx'):
        columns = _ava_columns([source]); m = source['measurement']
        data, profile = _ava_csv(columns, m['xs'], m['unit']) if target == 'csv' else _ava_xlsx(columns, m['xs'], m['unit'])
    else:
        data, profile = _instrument(source, target)
    if len(data) > MAX_BYTES: raise ValueError('转换输出超过32MB，不能安全重新导入')
    return data, profile


def _merged_stem(sources):
    stems = []
    for source in sources:
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', Path(source['name']).stem).strip(' .')[:80] or 'spectrum'
        stems.append(stem)
    prefix = stems[0]
    for stem in stems[1:]:
        while not stem.startswith(prefix): prefix = prefix[:-1] or ''
        if not prefix: break
    return (prefix or stems[0])[:80]


def convert_one(source, target, output, index=1):
    data, profile = encode(source, target)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', Path(source['name']).stem).strip(' .')[:80] or 'spectrum'
    output = Path(output)
    name = f'{index:02d}-{stem}.{target}'
    path = output / name
    suffix = 2
    while path.exists():
        name = f'{index:02d}-{stem}-{suffix}.{target}'
        path = output / name
        suffix += 1
    path.write_bytes(data)
    details = metadata(source)
    details.update(output_sha256=hashlib.sha256(data).hexdigest(), output_bytes=len(data), writer_profile=profile)
    return dict(input_name=source['name'],input_sha256=source['sha256'],input_format=source['format'],
                output_name=name,output_path=str(path),output_sha256=details['output_sha256'],bytes=len(data),
                nodes=details['nodes'],curves=len(details['curves']),unit=details['unit'],writer_profile=profile,status='completed')


def convert_merge(sources, target, output):
    """Merge every selected spectrum into one target file, one spectrum per column (AvaSoft 8 layout)."""
    columns, xs, unit = _merge_columns(sources)
    data, profile = _ava_csv(columns, xs, unit) if target == 'csv' else _ava_xlsx(columns, xs, unit)
    if len(data) > MAX_BYTES: raise ValueError('合并转换输出超过32MB，不能安全重新导入')
    stem = _merged_stem(sources)
    output = Path(output)
    name = f'{stem}-merged.{target}'
    path = output / name
    suffix = 2
    while path.exists():
        name = f'{stem}-merged-{suffix}.{target}'
        path = output / name
        suffix += 1
    path.write_bytes(data)
    details = metadata(sources[0])
    details.update(output_sha256=hashlib.sha256(data).hexdigest(), output_bytes=len(data), writer_profile=profile)
    return dict(input_name=','.join(source['name'] for source in sources),input_sha256=sources[0]['sha256'],input_format=sources[0]['format'],
                output_name=name,output_path=str(path),output_sha256=details['output_sha256'],bytes=len(data),
                nodes=details['nodes'],curves=len(columns),unit=unit,writer_profile=profile,status='completed')


def _validate_output_dir(value, name='输出目录'):
    if not isinstance(value, str) or not value.strip(): raise ValueError(f'{name}须为非空字符串')
    if any(ord(ch) < 32 for ch in value): raise ValueError(f'{name}不得包含控制字符或 NUL')
    if not Path(value).is_absolute(): raise ValueError(f'{name}须为绝对路径')
    return value


def execute_conversion(sources, target, output, emit, cancelled, manifest_output=None, merge=False, per_source_outputs=None):
    """One immutable manifest per job; publish each file and partial state. User output never receives JSON sidecars."""
    from .storage import write_json
    target_format(target)
    if not isinstance(sources, list) or not 1 <= len(sources) <= MAX_FILES: raise ValueError('转换需选择1 到 100 个文件')
    if merge and per_source_outputs is not None: raise ValueError('merge 模式不能使用 per_source_outputs')
    output = Path(output).resolve(); output.mkdir(parents=True, exist_ok=True)
    manifest_root = Path(manifest_output).resolve() if manifest_output is not None else output
    manifest_root.mkdir(parents=True, exist_ok=True)
    if merge:
        output_dirs = [str(output)]
    elif per_source_outputs is not None:
        if not isinstance(per_source_outputs, list) or len(per_source_outputs) != len(sources):
            raise ValueError('逐文件输出目录须与 sources 等长')
        output_dirs = []
        for item in per_source_outputs:
            _validate_output_dir(item)
            directory = Path(item).resolve(); directory.mkdir(parents=True, exist_ok=True)
            output_dirs.append(str(directory))
    else:
        output_dirs = [str(output)] * len(sources)
    manifest = dict(kind='conversion',target=target,requested=1 if merge else len(sources),merge=bool(merge),files=[],status='running')
    manifest['output_dirs'] = list(dict.fromkeys(output_dirs))
    manifest['output_dir'] = manifest['output_dirs'][0] if len(manifest['output_dirs']) == 1 else f"{manifest['output_dirs'][0]} 等 {len(manifest['output_dirs'])} 个目录"
    path = manifest_root / 'manifest.json'; write_json(path, manifest)
    if merge:
        emit('progress',current=0,total=1,current_file=f'合并 {len(sources)} 个文件',completed=0,failed=0,message=f'合并转化 1/1 · {len(sources)} 个文件 → {target.upper()}')
        if cancelled():
            result = dict(input_name=','.join(s['name'] for s in sources),status='cancelled',error='用户取消，未执行',target=target,merge=True)
        else:
            try: result = convert_merge(sources, target, output)
            except Exception as error: result = dict(input_name=','.join(s['name'] for s in sources),status='failed',error=str(error),target=target,merge=True)
        result['output_dir'] = output_dirs[0]
        manifest['files'].append(result); write_json(path, manifest)
        emit('progress',current=1,total=1,current_file=result.get('input_name',''),completed=sum(f.get('status') == 'completed' for f in manifest['files']),failed=sum(f.get('status') == 'failed' for f in manifest['files']),message=f"{result.get('input_name','')}：{result['status']}")
    else:
        for index, source in enumerate(sources, 1):
            if cancelled(): break
            emit('progress',current=index-1,total=len(sources),current_file=source['name'],completed=sum(f.get('status') == 'completed' for f in manifest['files']),failed=sum(f.get('status') == 'failed' for f in manifest['files']),message=f'文件转化 {index}/{len(sources)} · {source["name"]} → {target.upper()}')
            try: result = convert_one(source, target, output_dirs[index-1], index)
            except Exception as error: result = dict(input_name=source['name'],input_sha256=source['sha256'],status='failed',error=str(error),target=target)
            result['output_dir'] = output_dirs[index-1]
            manifest['files'].append(result); write_json(path, manifest)
            emit('progress',current=index,total=len(sources),current_file=source['name'],completed=sum(f.get('status') == 'completed' for f in manifest['files']),failed=sum(f.get('status') == 'failed' for f in manifest['files']),message=f'{source["name"]}：{result["status"]}')
    if not merge and len(manifest['files']) < len(sources):
        for source in sources[len(manifest['files']):]: manifest['files'].append(dict(input_name=source['name'],input_sha256=source['sha256'],status='cancelled',error='用户取消，未执行'))
    done = sum(f['status']=='completed' for f in manifest['files'])
    expected = 1 if merge else len(sources)
    if cancelled(): status = 'cancelled'
    elif done == expected: status = 'completed'
    elif done: status = 'partial'
    else: status = 'failed'
    manifest.update(completed=done,failed=sum(f['status']=='failed' for f in manifest['files']),status=status)
    write_json(path, manifest)
    return str(path)
