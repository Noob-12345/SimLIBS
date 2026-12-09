"""Avantes 热目录联动监听器（方案 A：AvaSoft 8 热目录）。

用户选定本地目录并开启监听后，本模块在后台轮询该目录，检测新写入/更新的
Avantes 光谱文件；待写入稳定（连续 stable_ticks 次 (size, mtime_ns) 不变且可读）
后通过 BrowserStore.ingest_bytes() 解码并向所有 SSE 订阅者广播 spectrum 事件。

安全：仅读取用户显式选定的本地绝对目录，忽略 symlink 越界、临时/锁文件、
不支持扩展名与空/超大文件；不触碰任意路径 API。
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
from pathlib import Path

from .spectrum_browser import MAX_BYTES

WATCH_CLOSE_SENTINEL = object()   # SSE 关闭哨兵（server.py 复用同一对象）

ALLOWED_EXTENSIONS = {'.raw8', '.raw', '.roh', '.trm', '.abs', '.ref', '.drk',
                      '.csv', '.xlsx', '.sif'}
IGNORED_SUFFIXES = ('.tmp', '.part', '.crdownload')
STABLE_TICKS = 2
POLL_INTERVAL = 0.3


class WatchError(RuntimeError):
    """热目录操作失败（目录非法、目录内无可导入文件等）。"""


def default_data_dir() -> Path:
    """配置持久化目录：优先 SIMLIBS_STAGE_DATA_DIR / SIMLIBS_DATA_DIR，
    否则用户主目录 .simlibs（绝不回退到可能只读的 backend/data）。"""
    for env in ('SIMLIBS_STAGE_DATA_DIR', 'SIMLIBS_DATA_DIR'):
        value = os.environ.get(env)
        if value:
            return Path(value)
    return Path.home() / '.simlibs'


class _WatchQueue:
    """SSE 订阅队列：有界，满时丢弃最旧帧、保留最新（防背压泄漏）。"""

    def __init__(self, maxsize=8):
        self._q = queue.Queue(maxsize=maxsize)

    def put(self, item):
        try:
            self._q.put_nowait(item)
        except queue.Full:
            try:
                self._q.get_nowait()   # 丢弃最旧的一帧
            except queue.Empty:
                pass
            try:
                self._q.put_nowait(item)
            except queue.Full:
                pass

    def get(self, timeout=None):
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None

    def wake(self):
        """投递关闭哨兵（绕过丢弃策略，确保 SSE 循环退出）。"""
        try:
            self._q.put_nowait(WATCH_CLOSE_SENTINEL)
        except queue.Full:
            pass


class HotFolderWatcher:
    """热目录监听器：轮询 -> 写入稳定性门禁 -> ingest_bytes -> SSE 广播。"""

    def __init__(self, browser_store, poll_interval=POLL_INTERVAL,
                 stable_ticks=STABLE_TICKS, data_dir=None):
        self._browser = browser_store
        self._poll_interval = poll_interval
        self._stable_ticks = stable_ticks
        self._data_dir = Path(data_dir) if data_dir else default_data_dir()
        self._config_path = self._data_dir / 'watch_config.json'
        self._lock = threading.RLock()
        self._seen = {}          # filename -> (size, mtime_ns)
        self._pending = {}       # filename -> (sig, last_sig, stable_count)
        self._subscribers = []
        self._poll_stop = threading.Event()
        self._poll_thread = None
        self._watching = False
        self._directory = None
        # 启动时读取一次持久化目录（仅当该路径仍存在时赋值，否则 None），
        # 使重开软件后 GET /api/experiment/watch/status 立即回填上次选过的目录。
        directory = self._load_config()
        if directory:
            try:
                resolved = Path(directory).resolve()
                if resolved.is_dir():
                    self._directory = resolved
            except OSError:
                self._directory = None
        self.imported_count = 0
        self.last_file = None
        self.last_imported_at = None
        self.last_error = None

    # ---- 目录与文件校验 ----

    @staticmethod
    def _validate_directory(raw):
        if not isinstance(raw, str) or not raw.strip():
            raise WatchError('目录不能为空')
        if '://' in raw:
            raise WatchError('不支持目录 URL，请使用本地绝对路径')
        candidate = Path(raw)
        if not candidate.is_absolute():
            raise WatchError('目录必须是本地绝对路径')
        try:
            resolved = candidate.resolve()
        except OSError as exc:
            raise WatchError(f'目录无法解析：{exc}') from exc
        if not resolved.is_dir():
            raise WatchError(f'目录不存在或不是目录：{resolved}')
        return resolved

    @staticmethod
    def _valid_name(name):
        if name.startswith('.') or name.startswith('~$'):
            return False
        if Path(name).suffix.lower() in IGNORED_SUFFIXES:
            return False
        return Path(name).suffix.lower() in ALLOWED_EXTENSIONS

    def _scan_files(self):
        """扫描目录当前所有合法光谱文件，返回 {filename: (size, mtime_ns)}。"""
        out = {}
        if self._directory is None:
            return out
        try:
            entries = list(self._directory.iterdir())
        except OSError:
            return out
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if not entry.is_file():
                    continue
                resolved = entry.resolve()
                try:
                    resolved.relative_to(self._directory)
                except ValueError:
                    continue   # symlink/越界解析到目标目录之外
                if not self._valid_name(entry.name):
                    continue
                stat = entry.stat()
                if stat.st_size <= 0 or stat.st_size > MAX_BYTES:
                    continue
                out[entry.name] = (stat.st_size, stat.st_mtime_ns)
            except OSError:
                continue
        return out

    def _latest_file(self, directory):
        """返回目录内修改时间最新的 1 个合法光谱文件 (name, mtime_ns, size)。"""
        best = None
        for entry in directory.iterdir():
            try:
                if entry.is_symlink() or not entry.is_file():
                    continue
                resolved = entry.resolve()
                try:
                    resolved.relative_to(directory)
                except ValueError:
                    continue
                if not self._valid_name(entry.name):
                    continue
                stat = entry.stat()
                if stat.st_size <= 0 or stat.st_size > MAX_BYTES:
                    continue
                if best is None or stat.st_mtime_ns > best[1]:
                    best = (entry.name, stat.st_mtime_ns, stat.st_size)
            except OSError:
                continue
        return best

    # ---- 配置持久化 ----

    def _load_config(self):
        try:
            if self._config_path.is_file():
                data = json.loads(self._config_path.read_text(encoding='utf-8'))
                if isinstance(data, dict) and isinstance(data.get('directory'), str):
                    return data['directory']
        except (OSError, ValueError):
            pass
        return None

    def _save_config(self):
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            payload = {'directory': str(self._directory)}
            self._config_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError as exc:
            self.last_error = f'配置保存失败：{exc}'

    # ---- 生命周期 ----

    def start(self, directory=None):
        if directory is None:
            directory = self._load_config()
        if directory is None:
            raise WatchError('未配置监听目录，请通过 directory 参数指定')
        resolved = self._validate_directory(directory)
        with self._lock:
            if self._watching:
                self._stop_locked()
            self._directory = resolved
            self._seen = {}
            self._pending = {}
            self._watching = True
            self.last_error = None
        self._save_config()
        baseline = self._scan_files()
        with self._lock:
            self._seen = dict(baseline)   # 只记录基线，不倒灌历史旧文件
        self._poll_stop.clear()
        with self._lock:
            self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
            self._poll_thread.start()
        return self.status()

    def stop(self):
        with self._lock:
            was_watching = self._watching
            self._stop_locked()
            snapshot = self.status()
        if was_watching:
            self._broadcast({'type': 'status', 'status': snapshot})
        return snapshot

    def _stop_locked(self):
        self._poll_stop.set()
        thread = self._poll_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._poll_thread = None
        self._watching = False

    def shutdown(self):
        with self._lock:
            self._stop_locked()
            subscribers = list(self._subscribers)
            self._subscribers = []
        for q in subscribers:
            q.wake()

    # ---- 轮询 ----

    def _poll_loop(self):
        while not self._poll_stop.is_set():
            try:
                self._poll_once()
            except Exception as exc:   # 任何轮询异常都不中断监听
                with self._lock:
                    self.last_error = f'轮询失败：{exc}'
            self._poll_stop.wait(self._poll_interval)

    def _poll_once(self):
        with self._lock:
            directory = self._directory
            watching = self._watching
        if directory is None or not watching:
            return
        current = self._scan_files()
        with self._lock:
            for name, sig in current.items():
                if self._seen.get(name) == sig:
                    self._pending.pop(name, None)
                    continue
                prev = self._pending.get(name)
                if prev is not None and prev[0] == sig:
                    stable = prev[2] + 1
                else:
                    stable = 1
                if stable >= self._stable_ticks:
                    self._import_file(name, sig)
                else:
                    self._pending[name] = (sig, prev[0] if prev else None, stable)
            for name in list(self._pending):
                if name not in current:
                    self._pending.pop(name, None)

    def _import_file(self, name, sig):
        path = self._directory / name
        try:
            data = path.read_bytes()
        except (PermissionError, OSError):
            # 文件仍被占用（AvaSoft 8 正在写）：保留在 _pending 下一轮重试
            with self._lock:
                prev = self._pending.get(name)
                self._pending[name] = (sig, prev[0] if prev else None, 1)
            return
        with self._lock:
            self._pending.pop(name, None)
        try:
            ingested = self._browser.ingest_bytes(name, data)
        except Exception as exc:
            # 坏文件：记录 last_error 并标记已见，避免对同一坏文件死循环重试
            with self._lock:
                self._seen[name] = sig
                self.last_error = f'{name}：{exc}'
            self._broadcast({'type': 'status', 'status': self.status()})
            return
        with self._lock:
            self._seen[name] = sig
            self.imported_count += 1
            self.last_file = name
            self.last_imported_at = time.time()
            self.last_error = None
        self._broadcast({
            'type': 'spectrum', 'file': name, 'imported_at': self.last_imported_at,
            'status': self.status(), 'payload': ingested,
        })

    # ---- 一键导入最新 ----

    def import_latest(self, directory=None):
        if directory is None:
            with self._lock:
                directory = self._directory
        if directory is None:
            directory = self._load_config()
        if directory is None:
            raise WatchError('未配置监听目录，请通过 directory 参数指定')
        resolved = self._validate_directory(directory)
        best = self._latest_file(resolved)
        if best is None:
            raise WatchError('目录内未找到可导入的光谱文件')
        name, mtime, size = best
        try:
            data = (resolved / name).read_bytes()
        except OSError as exc:
            raise WatchError(f'读取失败：{exc}') from exc
        try:
            ingested = self._browser.ingest_bytes(name, data)
        except (ValueError, RuntimeError) as exc:
            raise WatchError(f'{name}：{exc}') from exc
        with self._lock:
            self._seen[name] = (size, mtime)
            self._pending.pop(name, None)
            self.imported_count += 1
            self.last_file = name
            self.last_imported_at = time.time()
            self.last_error = None
        payload = {
            'type': 'spectrum', 'file': name, 'imported_at': self.last_imported_at,
            'status': self.status(), 'payload': ingested,
        }
        self._broadcast(payload)
        return {'file': name, 'status': self.status(), 'payload': ingested}

    # ---- 状态与 SSE ----

    def status(self):
        with self._lock:
            return {
                'watching': self._watching,
                'directory': str(self._directory) if self._directory else None,
                'imported_count': self.imported_count,
                'last_file': self.last_file,
                'last_imported_at': self.last_imported_at,
                'last_error': self.last_error,
            }

    def _broadcast(self, item):
        with self._lock:
            subscribers = list(self._subscribers)
        for q in subscribers:
            q.put(item)

    def subscribe(self):
        q = _WatchQueue()
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            try:
                self._subscribers.remove(q)
            except ValueError:
                pass
