"""Safe efficiency calibration parsing and wavelength-domain correction."""
from __future__ import annotations
import base64
import hashlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any
import numpy as np
from .spectrum_browser import parse

MAX_BYTES = 32_000_000
_WAVELENGTH_NAMES = ('wavelength', 'lambda', '波长', 'wave', 'wl', 'x')
_EFFICIENCY_NAMES = ('efficiency', 'eff', 'eta', '响应', '效率', 'response', 'y')

@dataclass(frozen=True)
class EfficiencyCurve:
    wavelength: np.ndarray
    efficiency: np.ndarray
    source_name: str
    source_format: str
    sheet: str
    wavelength_column: str
    efficiency_column: str
    sha256: str

    def diagnostics(self) -> dict[str, Any]:
        return dict(source=self.source_name, format=self.source_format, sheet=self.sheet,
                    wavelength_column=self.wavelength_column, efficiency_column=self.efficiency_column,
                    points=int(self.wavelength.size), wavelength_min=float(self.wavelength[0]),
                    wavelength_max=float(self.wavelength[-1]), efficiency_min=float(self.efficiency.min()),
                    efficiency_max=float(self.efficiency.max()), sha256=self.sha256,
                    extrapolation='endpoint extension', interpolation='linear')

def _number(value: Any) -> float | None:
    try:
        number = float(str(value).strip())
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None

def _column(header: list[str], names: tuple[str, ...], fallback: int) -> int:
    normalized = [str(value).strip().lower() for value in header]
    for index, value in enumerate(normalized):
        if any(name in value for name in names): return index
    return fallback

def parse_efficiency_bytes(data: bytes, name: str, sheet: str | int | None = None,
                           wavelength_column: int | str | None = None,
                           efficiency_column: int | str | None = None) -> EfficiencyCurve:
    if not isinstance(data, bytes) or not data or len(data) > MAX_BYTES: raise ValueError('效率文件为空或超过32MB')
    suffix = Path(name).suffix.lower()
    if suffix not in ('.csv', '.xlsx'): raise ValueError('效率文件仅支持 CSV 或 XLSX')
    document = parse(data, name)
    tables = document.get('tables') or []
    if not tables: raise ValueError('效率文件没有可用工作表')
    table = next((item for item in tables if sheet is not None and str(item.get('name')) == str(sheet)), None) if sheet is not None else tables[0]
    if table is None and isinstance(sheet, int) and 0 <= sheet < len(tables): table = tables[sheet]
    if table is None: raise ValueError('效率工作表不存在')
    rows = table.get('rows') or []
    header: list[str] = []
    header_line = 0
    for line, row in rows:
        if not row or str(row[0]).lstrip().startswith(('#', '//')): continue
        if sum(_number(value) is not None for value in row) < 2:
            header, header_line = [str(value).strip() for value in row], int(line); break
    if not header: raise ValueError('效率文件缺少表头')
    def resolve(value: int | str | None, names: tuple[str, ...], fallback: int) -> int:
        if isinstance(value, int): return value
        if isinstance(value, str) and value.strip():
            if value.strip().isdigit(): return int(value)
            if value.strip() in header: return header.index(value.strip())
        return _column(header, names, fallback)
    x_col = resolve(wavelength_column, _WAVELENGTH_NAMES, 0); eta_col = resolve(efficiency_column, _EFFICIENCY_NAMES, 1)
    values=[]
    for line, row in rows:
        if int(line) <= header_line or not row or str(row[0]).lstrip().startswith(('#','//')): continue
        if max(x_col, eta_col) >= len(row): continue
        wavelength, efficiency = _number(row[x_col]), _number(row[eta_col])
        if wavelength is None and efficiency is None: continue
        if wavelength is None or efficiency is None: raise ValueError(f'第{line}行效率标定值不是有限数字')
        if efficiency <= 0: raise ValueError('效率系数必须全部为大于 0 的有限正数，不能为 0 或负值')
        values.append((wavelength, efficiency))
    if len(values) < 2: raise ValueError('效率标定点至少需要2个')
    values.sort(key=lambda pair: pair[0])
    if any(not math.isfinite(x) for pair in values for x in pair): raise ValueError('效率标定值必须有限')
    if any(values[i][0] == values[i-1][0] for i in range(1, len(values))): raise ValueError('效率波长不能重复')
    wavelengths=np.asarray([x for x,_ in values], dtype=float); efficiencies=np.asarray([y for _,y in values], dtype=float)
    return EfficiencyCurve(wavelengths, efficiencies, name, str(document.get('format',suffix[1:].upper())), str(table.get('name','')), header[x_col], header[eta_col], hashlib.sha256(data).hexdigest())

def parse_efficiency_snapshot(snapshot: dict[str, Any]) -> EfficiencyCurve:
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('raw_base64'), str): raise ValueError('缺少受控效率文件快照')
    try: data=base64.b64decode(snapshot['raw_base64'], validate=True)
    except (ValueError, TypeError): raise ValueError('效率文件快照不是有效 base64') from None
    return parse_efficiency_bytes(data, str(snapshot.get('name','efficiency.csv')), snapshot.get('sheet'), snapshot.get('wavelength_column'), snapshot.get('efficiency_column'))

def correct_intensity(wavelength, intensity, curve: EfficiencyCurve):
    x=np.asarray(wavelength, dtype=float); y=np.asarray(intensity, dtype=float)
    if x.ndim != 1 or y.ndim != 1 or x.size != y.size or not np.isfinite(x).all() or not np.isfinite(y).all(): raise ValueError('效率校正输入必须是长度一致的有限数组')
    eta=np.interp(x, curve.wavelength, curve.efficiency, left=curve.efficiency[0], right=curve.efficiency[-1])
    if not np.isfinite(eta).all() or (eta <= 0).any(): raise ValueError('插值效率系数必须全部为大于0的有限正数')
    corrected=y/eta
    if not np.isfinite(corrected).all(): raise ValueError('效率校正结果非有限，保留上一成功结果')
    return corrected, curve.diagnostics()
