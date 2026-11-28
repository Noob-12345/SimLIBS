"""Lossless selected-spectrum conversion; instrument profiles are deliberately bounded."""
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


def _csv(source):
    m = source['measurement']; out = io.StringIO(newline='')
    out.write('# SimLIBS-Metadata ' + json.dumps(metadata(source), ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n')
    writer = csv.writer(out, lineterminator='\n')
    writer.writerow(['wavelength_nm' if m['unit'] == 'nm' else 'pixel'] + [c['label'] for c in m['curves']])
    for i, x in enumerate(m['xs']): writer.writerow([repr(x)] + [repr(c['ys'][i]) for c in m['curves']])
    return out.getvalue().encode('utf-8-sig'), 'csv-float64-selected-v1'


def _xlsx(source):
    m = source['measurement']; out = io.BytesIO()
    def cell(col, row, value, numeric=False):
        name = chr(65 + col) + str(row)
        return '<c r="' + name + '"><v>' + repr(value) + '</v></c>' if numeric else '<c r="' + name + '" t="inlineStr"><is><t xml:space="preserve">' + escape(str(value)) + '</t></is></c>'
    rows = ['<row r="1">' + ''.join(cell(i, 1, value) for i, value in enumerate(['wavelength_nm' if m['unit'] == 'nm' else 'pixel'] + [c['label'] for c in m['curves']])) + '</row>']
    for i, x in enumerate(m['xs'], 2):
        rows.append('<row r="' + str(i) + '">' + ''.join(cell(j, i, value, True) for j, value in enumerate([x] + [c['ys'][i - 2] for c in m['curves']])) + '</row>')
    sheet = lambda body: '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + body + '</sheetData></worksheet>'
    meta = json.dumps(metadata(source), ensure_ascii=False, allow_nan=False)
    # Fixed timestamps and ordering make the ZIP deterministic.
    entries = {
        '[Content_Types].xml': '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        '_rels/.rels': '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        'xl/workbook.xml': '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Spectrum" sheetId="1" r:id="r1"/><sheet name="__SimLIBS_Metadata" sheetId="2" r:id="r2"/></sheets></workbook>',
        'xl/_rels/workbook.xml.rels': '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="r2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/></Relationships>',
        'xl/worksheets/sheet1.xml': sheet(''.join(rows)),
        'xl/worksheets/sheet2.xml': sheet('<row r="1">' + cell(0, 1, meta) + '</row>'),
    }
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, content in entries.items():
            info = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0)); info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, content.encode('utf-8'))
    return out.getvalue(), 'xlsx-float64-selected-v1'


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
    data, profile = _csv(source) if target == 'csv' else _xlsx(source) if target == 'xlsx' else _instrument(source, target)
    if len(data) > MAX_BYTES: raise ValueError('转换输出超过32MB，不能安全重新导入')
    return data, profile


def convert_one(source, target, output, index=1):
    data, profile = encode(source, target)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', Path(source['name']).stem).strip(' .')[:80] or 'spectrum'
    output = Path(output)
    name = f'{index:02d}-{stem}.{target}'
    path = output / name
    suffix = 2
    while path.exists() or path.with_suffix(path.suffix + '.metadata.json').exists():
        name = f'{index:02d}-{stem}-{suffix}.{target}'
        path = output / name
        suffix += 1
    path.write_bytes(data)
    details = metadata(source)
    details.update(output_sha256=hashlib.sha256(data).hexdigest(), output_bytes=len(data), writer_profile=profile)
    path.with_suffix(path.suffix + '.metadata.json').write_text(json.dumps(details, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    return dict(input_name=source['name'],input_sha256=source['sha256'],input_format=source['format'],
                output_name=name,output_path=str(path),output_sha256=details['output_sha256'],bytes=len(data),
                nodes=details['nodes'],curves=len(details['curves']),unit=details['unit'],writer_profile=profile,status='completed')


def execute_conversion(sources, target, output, emit, cancelled, manifest_output=None):
    """One immutable manifest per job; publish each file and partial state."""
    from .storage import write_json
    target_format(target)
    if not isinstance(sources, list) or not 1 <= len(sources) <= MAX_FILES: raise ValueError('转换需选择1 到 100 个文件')
    output = Path(output).resolve(); output.mkdir(parents=True, exist_ok=True)
    manifest_root = Path(manifest_output).resolve() if manifest_output is not None else output
    manifest_root.mkdir(parents=True, exist_ok=True)
    manifest = dict(kind='conversion',target=target,output_dir=str(output),requested=len(sources),files=[],status='running')
    path = manifest_root / 'manifest.json'; write_json(path, manifest)
    for index, source in enumerate(sources, 1):
        if cancelled(): break
        emit('progress',current=index-1,total=len(sources),current_file=source['name'],completed=sum(f.get('status') == 'completed' for f in manifest['files']),failed=sum(f.get('status') == 'failed' for f in manifest['files']),message=f'文件转化 {index}/{len(sources)} · {source["name"]} → {target.upper()}')
        try: result = convert_one(source, target, output, index)
        except Exception as error: result = dict(input_name=source['name'],input_sha256=source['sha256'],status='failed',error=str(error),target=target)
        manifest['files'].append(result); write_json(path, manifest)
        emit('progress',current=index,total=len(sources),current_file=source['name'],completed=sum(f.get('status') == 'completed' for f in manifest['files']),failed=sum(f.get('status') == 'failed' for f in manifest['files']),message=f'{source["name"]}：{result["status"]}')
    if len(manifest['files']) < len(sources):
        for source in sources[len(manifest['files']):]: manifest['files'].append(dict(input_name=source['name'],input_sha256=source['sha256'],status='cancelled',error='用户取消，未执行'))
    done = sum(f['status']=='completed' for f in manifest['files'])
    manifest.update(completed=done,failed=sum(f['status']=='failed' for f in manifest['files']),status='cancelled' if cancelled() else 'completed' if done==len(sources) else 'partial' if done else 'failed')
    write_json(path, manifest)
    return str(path)
