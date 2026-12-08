"""实验设备连接、驱动与 INI 管理模块。

提供：
  - DeviceSettingsStore / DEVICE_SETTINGS：设备配置持久化（avantes_ini_dir / thorlabs_config_dir）
  - scan_device_configs()：受控扫描 Avantes / Thorlabs / SimLIBS 本机配置目录
  - read_device_config_file()：安全只读预览（仅接受 scan 返回的 file_id）
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from simlibs_ui.experiment_stage import default_data_dir


class DeviceSettingsStore:
    """设备配置持久化存储（JSON），复用 default_data_dir()。"""

    def __init__(self, data_dir: Path | None = None):
        self._data_dir = data_dir or default_data_dir()
        self._file = self._data_dir / 'device_settings.json'
        self._cache: dict | None = None

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    def _load(self) -> dict:
        if self._cache is not None:
            return self._cache
        try:
            text = self._file.read_text(encoding='utf-8')
            self._cache = json.loads(text)
        except (OSError, json.JSONDecodeError):
            self._cache = {}
        return self._cache

    def _save(self) -> dict:
        self._data_dir.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self._cache, ensure_ascii=False, indent=2)
        self._file.write_text(text, encoding='utf-8')
        return self._cache

    def get(self) -> dict:
        return dict(self._load())

    def set_avantes_ini_dir(self, path: str | None) -> dict:
        data = self._load()
        data['avantes_ini_dir'] = path
        return self._save()

    def set_thorlabs_config_dir(self, path: str | None) -> dict:
        data = self._load()
        data['thorlabs_config_dir'] = path
        return self._save()


DEVICE_SETTINGS = DeviceSettingsStore()


def _scan_dir(directory: Path, max_depth: int = 2, max_files: int = 50) -> list[dict]:
    """扫描单个目录（最多 2 层深度，单目录最多 50 条），收集 .ini/.cfg/.json 文件。"""
    results: list[dict] = []
    _walk(directory, max_depth, max_files, results)
    return results


def _walk(directory: Path, depth: int, max_files: int, results: list[dict]) -> None:
    if depth < 0 or len(results) >= max_files:
        return
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return
    for entry in entries:
        if len(results) >= max_files:
            return
        try:
            if entry.is_dir():
                _walk(entry, depth - 1, max_files, results)
            elif entry.is_file() and entry.suffix.lower() in ('.ini', '.cfg', '.json'):
                stat = entry.stat()
                results.append({
                    'name': entry.name,
                    'path': str(entry),
                    'ext': entry.suffix.lower(),
                    'size': int(stat.st_size),
                    'mtime': datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                })
        except OSError:
            continue


def _file_id(file: dict, category: str, index: int) -> str:
    raw = f'{category}:{file["path"]}'
    digest = hashlib.sha1(raw.encode('utf-8')).hexdigest()[:12]
    return f'{category}-{index:03d}-{digest}'


def scan_device_configs(store: DeviceSettingsStore | None = None) -> dict:
    """受控扫描 Avantes / Thorlabs / SimLIBS 本机配置目录。"""
    store = store or DEVICE_SETTINGS
    settings = store.get()

    avantes_dirs: list[Path] = []
    thorlabs_dirs: list[Path] = []

    user_avantes = settings.get('avantes_ini_dir')
    if user_avantes:
        avantes_dirs.append(Path(user_avantes))

    avantes_dirs.extend([
        Path.home() / 'Avantes',
        Path(r'C:\Users\Public\Documents\Avantes'),
    ])
    appdata = os.environ.get('APPDATA')
    if appdata:
        avantes_dirs.append(Path(appdata) / 'Avantes')
    avantes_dirs.extend([
        Path(r'C:\Program Files (x86)\Avantes\AvaSoft8'),
        Path(r'C:\Program Files\Avantes\AvaSoft8'),
        Path(r'C:\Avantes'),
        Path(r'C:\User\Avantes'),
    ])

    user_thorlabs = settings.get('thorlabs_config_dir')
    if user_thorlabs:
        thorlabs_dirs.append(Path(user_thorlabs))
    if appdata:
        thorlabs_dirs.append(Path(appdata) / 'Thorlabs')
    thorlabs_dirs.append(Path(r'C:\ProgramData\Thorlabs'))

    files: list[dict] = []
    seen_paths: set[str] = set()

    searched_avantes: list[str] = []
    searched_thorlabs: list[str] = []
    for category, dirs, searched_list in (('avantes', avantes_dirs, searched_avantes),
                                          ('thorlabs', thorlabs_dirs, searched_thorlabs)):
        for d in dirs:
            searched_list.append(str(d))
            if not d.exists() or not d.is_dir():
                continue
            for entry in _scan_dir(d):
                key = entry['path']
                if key in seen_paths:
                    continue
                seen_paths.add(key)
                idx = len([f for f in files if f['category'] == category])
                entry['id'] = _file_id(entry, category, idx)
                entry['category'] = category
                files.append(entry)

    simlibs_dir = default_data_dir()
    simlibs_files: list[dict] = []
    for name in ('stage_params.json', 'spectrometer_config.json',
                 'energymeter_config.json', 'device_settings.json'):
        p = simlibs_dir / name
        if p.exists() and p.is_file():
            stat = p.stat()
            idx = len(simlibs_files)
            simlibs_files.append({
                'id': _file_id({'name': name, 'path': str(p)},
                               'simlibs', idx),
                'category': 'simlibs',
                'name': name,
                'path': str(p),
                'ext': p.suffix.lower(),
                'size': int(stat.st_size),
                'mtime': datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            })
    files.extend(simlibs_files)

    return {
        'settings': settings,
        'simlibs_data_dir': str(simlibs_dir),
        'searched_dirs': {'avantes': searched_avantes, 'thorlabs': searched_thorlabs},
        'files': files,
    }


def read_device_config_file(file_id: str, store: DeviceSettingsStore | None = None,
                           max_bytes: int = 65536) -> dict:
    """安全只读预览：仅接受 scan_device_configs() 返回的 file_id。"""
    store = store or DEVICE_SETTINGS
    scan = scan_device_configs(store)
    file_map = {f['id']: f for f in scan['files']}
    entry = file_map.get(file_id)
    if entry is None:
        raise KeyError(file_id)
    path = Path(entry['path'])
    raw = path.read_bytes()
    truncated = len(raw) > max_bytes
    if truncated:
        raw = raw[:max_bytes]
    for encoding in ('utf-8', 'gbk', 'latin-1'):
        try:
            content = raw.decode(encoding)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    else:
        content = raw.decode('utf-8', errors='replace')
    return {
        'id': entry['id'],
        'name': entry['name'],
        'path': entry['path'],
        'content': content,
        'truncated': truncated,
    }
