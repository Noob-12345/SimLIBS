"""Peak-position element analysis against the local line database and the
NIST ASD online line database.

Both sources answer one question: which library lines fall within a
wavelength tolerance of a measured peak? Candidates are returned strictly by
wavelength match; they never claim automatic elemental identification.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

from .spectrum_reference import markers

NIST_LINES_URL = 'https://physics.nist.gov/cgi-bin/ASD/lines1.pl'
MAX_RESPONSE = 4_000_000
CONNECT_TIMEOUT = 8
READ_TIMEOUT = 18
OVERALL_TIMEOUT = 30
MAX_CANDIDATES = 200
MAX_LIBRARY_LINES = 100_000
MAX_LOCAL_FILE_BYTES = 32_000_000

_ROMAN = {1: 'I', 2: 'II', 3: 'III', 4: 'IV', 5: 'V', 6: 'VI', 7: 'VII', 8: 'VIII', 9: 'IX', 10: 'X'}


def _roman(stage: int) -> str:
    return _ROMAN.get(int(stage), str(int(stage)))


def _finite(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float('inf'), float('-inf')):
        return None
    return number


def _numeric_prefix(value) -> float | None:
    """Extract the leading finite number from NIST values like '396.09089+' or '180w'."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    match = re.match(r'[+-]?(\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?', text)
    if not match:
        return None
    return _finite(match.group(0))


def _safe_url(url: str) -> None:
    parsed = urlparse(url)
    if (
        parsed.scheme != 'https'
        or parsed.netloc != 'physics.nist.gov'
        or parsed.path != '/cgi-bin/ASD/lines1.pl'
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError('NIST 查询 URL 不符合固定域名路径白名单')


def _fetch_nist(params: dict[str, str]) -> bytes:
    _safe_url(NIST_LINES_URL)
    expected_url = requests.Request('GET', NIST_LINES_URL, params=params).prepare().url
    deadline = time.monotonic() + OVERALL_TIMEOUT
    try:
        with requests.get(
            NIST_LINES_URL,
            params=params,
            timeout=(min(CONNECT_TIMEOUT, OVERALL_TIMEOUT), min(READ_TIMEOUT, OVERALL_TIMEOUT)),
            verify=True,
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code != 200:
                raise ValueError(f'NIST HTTP {response.status_code}')
            resp = urlparse(response.url)
            if (
                resp.scheme != 'https'
                or resp.netloc != 'physics.nist.gov'
                or resp.path != '/cgi-bin/ASD/lines1.pl'
                or resp.fragment
                or response.url != expected_url
            ):
                raise ValueError('NIST 响应 URL 校验失败')
            chunks: list[bytes] = []; size = 0
            for chunk in response.iter_content(65536):
                size += len(chunk)
                if size > MAX_RESPONSE:
                    raise ValueError('NIST 响应超过 4MB 限制')
                if time.monotonic() >= deadline:
                    raise ValueError('NIST 请求超过整体超时')
                chunks.append(chunk)
            if time.monotonic() >= deadline:
                raise ValueError('NIST 请求超过整体超时')
            return b''.join(chunks)
    except requests.RequestException as error:
        raise ValueError('NIST 网络/TLS/超时错误：' + str(error)) from error


def _normalize_header(name) -> str:
    return re.sub(r'[^a-z0-9]+', '', str(name or '').lower())


def _split_row(line: str) -> list[str]:
    try:
        import csv
        parsed = next(csv.reader([line], delimiter='\t'))
        return parsed
    except Exception:
        parts = line.split('\t')
        if len(parts) < 3:
            parts = line.split()
        return parts


def _find_columns(header: list[str]) -> dict[str, int | None]:
    names = [_normalize_header(value) for value in header]

    def index_for(*keys: str) -> int | None:
        for key in keys:
            if key in names:
                return names.index(key)
        return None

    return {
        'element': index_for('element'),
        'sp_num': index_for('spnum'),
        'obs_wl': index_for('obswlairnm', 'obswlvacnm'),
        'ritz_wl': index_for('ritzwlairnm', 'ritzwlvacnm'),
        'intens': index_for('intens'),
        'aki': index_for('akis1'),
        'acc': index_for('acc'),
        'ei': index_for('eiev'),
        'ek': index_for('ekev'),
        'conf_i': index_for('confi'),
        'term_i': index_for('termi'),
        'j_i': index_for('ji'),
        'conf_k': index_for('confk'),
        'term_k': index_for('termk'),
        'j_k': index_for('jk'),
        'g_i': index_for('gi'),
        'g_k': index_for('gk'),
        'type': index_for('type'),
        'tp_ref': index_for('tpref'),
        'line_ref': index_for('lineref'),
    }


def _cell(cells: list[str], columns: dict[str, int | None], key: str) -> str:
    index = columns.get(key)
    if index is None or index >= len(cells):
        return ''
    return str(cells[index]).strip()


def _pair(left: str, right: str, joiner: str) -> str:
    if not left and not right:
        return ''
    return f'{left}{joiner}{right}'


def parse_nist_tsv(text: str, wavelength_nm: float) -> list[dict]:
    """Parse one NIST ASD TSV page into wavelength-matched candidate rows."""
    lines = text.splitlines()
    header: list[str] | None = None
    columns: dict[str, int | None] | None = None
    medium: str | None = None
    header_index = None
    for index, raw in enumerate(lines):
        cells = _split_row(raw)
        if not cells:
            continue
        normalized = [_normalize_header(value) for value in cells]
        if 'element' in normalized and any('obswl' in name for name in normalized):
            header = cells
            columns = _find_columns(cells)
            if columns.get('obs_wl') is not None:
                obs_name = _normalize_header(cells[columns['obs_wl']])
                medium = 'vac' if 'vac' in obs_name else 'air'
            header_index = index
            break
    if header is None or columns is None:
        return []

    out: list[dict] = []
    for raw in lines[header_index + 1:]:
        cells = _split_row(raw)
        if len(cells) < 4:
            continue
        if not any(str(value).strip() for value in cells):
            continue

        element = _cell(cells, columns, 'element')
        stage = _numeric_prefix(_cell(cells, columns, 'sp_num'))
        if stage is None or not element:
            continue

        observed = _numeric_prefix(_cell(cells, columns, 'obs_wl'))
        ritz = _numeric_prefix(_cell(cells, columns, 'ritz_wl'))
        wavelength = observed
        kind = 'obs' if observed is not None else None
        if wavelength is None:
            wavelength = ritz
            kind = 'ritz' if ritz is not None else None
        if wavelength is None or not 0 < wavelength < 1_000_000:
            continue

        aki_raw = _cell(cells, columns, 'aki')
        aki = _numeric_prefix(aki_raw)
        out.append({
            'element': element,
            'species': _roman(stage),
            'label': f'{element} {_roman(stage)}',
            'wavelength_nm': wavelength,
            'delta_nm': wavelength - wavelength_nm,
            'abs_delta_nm': abs(wavelength - wavelength_nm),
            'aki': aki_raw,
            'aki_unit': 's^-1',
            'intensity': _cell(cells, columns, 'intens'),
            'energy': _pair(_cell(cells, columns, 'ei'), _cell(cells, columns, 'ek'), ' - '),
            'energy_unit': 'eV',
            'configuration': _pair(_cell(cells, columns, 'conf_i'), _cell(cells, columns, 'conf_k'), ' -> '),
            'term': _pair(_cell(cells, columns, 'term_i'), _cell(cells, columns, 'term_k'), ' -> '),
            'j': _pair(_cell(cells, columns, 'j_i'), _cell(cells, columns, 'j_k'), ' -> '),
            'g': _pair(_cell(cells, columns, 'g_i'), _cell(cells, columns, 'g_k'), ' / '),
            'acc': _cell(cells, columns, 'acc'),
            'line_ref': _cell(cells, columns, 'line_ref'),
            'tp_ref': _cell(cells, columns, 'tp_ref'),
            'source': 'NIST ASD',
            'wavelength_medium': medium or 'air',
            'wavelength_kind': kind or '',
        })
    return out



def _nist_params(wavelength_nm: float, tolerance_nm: float) -> dict[str, str]:
    low = max(1e-6, wavelength_nm - tolerance_nm)
    high = wavelength_nm + tolerance_nm
    return {
        'spectra': '',
        'output_type': '0',
        'low_w': f'{low:.6f}',
        'upp_w': f'{high:.6f}',
        'unit': '1',
        'de': '0',
        'plot_out': '0',
        'format': '3',
        'line_out': '0',
        'remove_js': 'on',
        'no_spaces': 'on',
        'en_unit': '1',
        'output': '0',
        'bibrefs': '1',
        'page_size': '100',
        'show_obs_wl': '1',
        'show_calc_wl': '1',
        'unc_out': '1',
        'order_out': '0',
        'show_av': '2',
        'A_out': '0',
        'intens_out': 'on',
        'allowed_out': '1',
        'forbid_out': '1',
        'conf_out': 'on',
        'term_out': 'on',
        'enrg_out': 'on',
        'J_out': 'on',
        'g_out': 'on',
    }


def identify_nist(wavelength_nm: float, tolerance_nm: float, max_stage: int | None = 2) -> dict:
    params = _nist_params(wavelength_nm, tolerance_nm)
    text = _fetch_nist(params).decode('utf-8', 'replace')
    if 'No lines are available' in text:
        return {
            'candidates': [], 'total_matched': 0, 'truncated': False, 'query_url': NIST_LINES_URL,
            'source_label': 'NIST ASD Lines (online)',
            'wavelength_medium': 'air', 'fetched_at': datetime.now(timezone.utc).isoformat(),
            'note': 'NIST ASD 在该波长范围内没有可用谱线。',
        }
    candidates = parse_nist_tsv(text, wavelength_nm)
    if max_stage is not None:
        stage = {1: 'I', 2: 'II', 3: 'III', 4: 'IV', 5: 'V', 6: 'VI', 7: 'VII', 8: 'VIII', 9: 'IX', 10: 'X'}
        allowed = {_roman(number) for number in range(1, (max_stage or 0) + 1)}
        candidates = [row for row in candidates if row['species'] in allowed]
    candidates.sort(key=lambda row: (row['abs_delta_nm'], -(_numeric_prefix(row['aki']) if _numeric_prefix(row['aki']) is not None else float('-inf'))))
    matched = len(candidates)
    truncated = len(candidates) > MAX_CANDIDATES
    candidates = candidates[:MAX_CANDIDATES]
    medium = candidates[0]['wavelength_medium'] if candidates else 'air'
    return {
        'candidates': candidates,
        'total_matched': matched,
        'truncated': truncated,
        'query_url': NIST_LINES_URL,
        'source_label': 'NIST ASD Lines (online)',
        'wavelength_medium': medium,
        'fetched_at': datetime.now(timezone.utc).isoformat(),
        'note': '候选谱线仅基于波长容差匹配，不构成自动元素定性。',
    }


_LOCAL_CACHE: dict[tuple, tuple[list, list]] = {}
_LOCAL_LOCK = threading.Lock()


def _local_signature(directory: str) -> tuple:
    root = Path(directory)
    if not root.is_dir():
        raise ValueError('当前谱线库目录不存在或不可读')
    items = []
    for file in sorted(root.glob('*.csv')):
        if not re.fullmatch(r'[A-Z][a-z]?(I|II|III|IV|V|VI)', file.stem):
            continue
        stat = file.stat()
        items.append((file.name, stat.st_size, stat.st_mtime_ns))
    return (str(root.resolve()), tuple(items))


def _local_groups(directory: str) -> tuple[list, list]:
    signature = _local_signature(directory)
    with _LOCAL_LOCK:
        cached = _LOCAL_CACHE.get(signature)
        if cached is not None:
            return cached
    groups: list = []; issues: list = []; total = 0
    root = Path(directory)
    for file in sorted(root.glob('*.csv')):
        if not re.fullmatch(r'[A-Z][a-z]?(I|II|III|IV|V|VI)', file.stem):
            continue
        try:
            if file.stat().st_size > MAX_LOCAL_FILE_BYTES:
                raise ValueError('文件超过32MB')
            for group in markers(file.read_bytes(), file.name, {'unit': 'angstrom', 'fallback_column': 1}):
                groups.append(group)
                total += group['count']
        except (OSError, ValueError) as error:
            issues.append({'file': file.name, 'error': str(error)})
    if total > MAX_LIBRARY_LINES:
        raise ValueError('当前库参考线总数超过100000')
    if not groups:
        raise ValueError('当前谱线库没有可读取的谱线位置')
    with _LOCAL_LOCK:
        _LOCAL_CACHE[signature] = (groups, issues)
    return groups, issues


def identify_local(wavelength_nm: float, tolerance_nm: float, directory: str) -> dict:
    groups, issues = _local_groups(directory)
    candidates: list[dict] = []; total = 0
    for group in groups:
        for position in group['positions']:
            wl = position['wavelength_nm']
            delta = abs(wl - wavelength_nm)
            if delta > tolerance_nm:
                continue
            total += 1
            element = group.get('element', '')
            species = group.get('species', '')
            label = f'{element} {species}'.strip()
            for record in position['records']:
                for state in record['states']:
                    aki = _numeric_prefix(state.get('aki', ''))
                    candidates.append({
                        'element': element,
                        'species': species,
                        'label': label,
                        'wavelength_nm': wl,
                        'delta_nm': wl - wavelength_nm,
                        'abs_delta_nm': delta,
                        'aki': state.get('aki', ''),
                        'aki_unit': state.get('aki_unit', ''),
                        'intensity': '',
                        'energy': state.get('energy', ''),
                        'energy_unit': state.get('energy_unit', ''),
                        'configuration': state.get('configuration', ''),
                        'term': state.get('term', ''),
                        'j': state.get('j', ''),
                        'g': state.get('g', ''),
                        'source': group.get('source', ''),
                        'wavelength_medium': 'library',
                        'wavelength_kind': 'library',
                    })
    candidates.sort(key=lambda row: (row['abs_delta_nm'], -(_numeric_prefix(row['aki']) if _numeric_prefix(row['aki']) is not None else float('-inf'))))
    matched = len(candidates)
    truncated = len(candidates) > MAX_CANDIDATES
    candidates = candidates[:MAX_CANDIDATES]
    elements = {row['element'] for row in candidates}
    return {
        'candidates': candidates,
        'total_matched': matched,
        'truncated': truncated,
        'library_elements_count': len(elements),
        'source_label': 'Current Settings.line_database (read only)',
        'note': '候选谱线仅基于波长容差匹配，不构成自动元素定性。',
        'issues': issues,
    }
