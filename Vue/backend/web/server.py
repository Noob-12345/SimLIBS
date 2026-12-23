"""simLIBS Web UI 服务器 —— 纯标准库（http.server）：静态前端 + REST + SSE。

启动：
    python server.py [--port 8517] [--no-browser]

接入真实程序：只需实现 backend_api.SimlibsBackend 协议并替换 create_backend()，
不修改任何现有程序文件，前端与路由零改动。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
import queue
import hmac
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

import backend_api
from backend_api import (
    TERMINAL_STATUSES, ApiError, BatchRequest, CommonParams, ScanRequest, SingleRequest,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_PORT = 8517

os.environ.setdefault("MPLBACKEND", "Agg")  # 导出 PNG/GIF 在无界面环境渲染


def create_backend() -> backend_api.SimlibsBackend:
    """后端选择：默认接入真实引擎（包装 simlibs_ui 包）。

    设置环境变量 SIMLIBS_WEB_BACKEND=mock 可切换回 MOCK 演示引擎。
    """
    from real_backend import RealBackend
    return RealBackend()


TOKEN = os.environ.get('SIMLIBS_SESSION_TOKEN', '')
if not TOKEN: raise RuntimeError('必须配置 SIMLIBS_SESSION_TOKEN，禁止无鉴权设置写入')
TRUSTED = {'http://tauri.localhost', 'https://tauri.localhost', 'tauri://localhost',
           'http://localhost:1420', 'http://127.0.0.1:1420'}
BACKEND = create_backend()
from simlibs_ui.spectrum_browser import BrowserStore
SPECTRUM_BROWSER = BrowserStore()
from simlibs_ui.experiment_stage import CLOSE_SENTINEL, STAGE_MANAGER, StageError
from simlibs_ui.experiment_watch import HotFolderWatcher, WatchError, WATCH_CLOSE_SENTINEL
HOT_FOLDER_WATCHER = HotFolderWatcher(SPECTRUM_BROWSER)
from simlibs_ui.experiment_spectrometer import (
    SPECTROMETER_CONFIG, SPECTROMETER_MANAGER, SPECTROMETER_CLOSE_SENTINEL, SpectrometerError,
    enumerate_avantes_devices,
)
from simlibs_ui.experiment_andor import (
    ANDOR_CONFIG, ANDOR_MANAGER, AndorError, probe_andor_sdk,
)
from simlibs_ui.experiment_energymeter import (
    ENERGYMETER_CONFIG, ENERGYMETER_MANAGER, ENERGYMETER_CLOSE_SENTINEL, EnergyMeterError,
)
from simlibs_ui.experiment_displacement import (
    DISPLACEMENT_CONFIG, DISPLACEMENT_MANAGER, DISPLACEMENT_CLOSE_SENTINEL, DisplacementError,
)
from simlibs_ui.experiment_device_configs import DEVICE_SETTINGS, scan_device_configs, read_device_config_file
from simlibs_ui.experiment_coordinator import (
    COORDINATOR_CLOSE_SENTINEL, CoordinatorError, ExperimentCoordinator,
)
from simlibs_ui.experiment_export import XLSX_MEDIA_TYPE, build_one_click_export_xlsx

EXPERIMENT_COORDINATOR = ExperimentCoordinator(
    stage_manager=STAGE_MANAGER,
    spectrometer_manager=SPECTROMETER_MANAGER,
    energymeter_manager=ENERGYMETER_MANAGER,
    watch_manager=HOT_FOLDER_WATCHER,
    displacement_manager=DISPLACEMENT_MANAGER,
)

def _andor_device_entries():
    """把 Andor probe cameras 映射成前端设备列表项；无相机或探测失败时抛异常。"""
    probe = probe_andor_sdk()
    if not probe.get('ok'):
        raise RuntimeError(probe.get('error') or 'Andor SDK 探测失败')
    cameras = probe.get('cameras') or []
    try:
        active_serial = str(ANDOR_MANAGER.status().get('serial_number') or '')
    except Exception:
        active_serial = ''
    entries = []
    for camera in cameras:
        serial = str(camera.get('serial_number') or '').strip()
        if not serial and camera.get('id') is not None:
            serial = 'ANDOR-%s' % camera.get('id')
        if not serial:
            continue
        entries.append({
            'id': 'andor-' + serial,
            'driver': 'andor',
            'model': str(camera.get('model') or camera.get('name') or 'Andor'),
            'serial_number': serial,
            'available': bool(camera.get('available', True)),
            'in_use_by_session': bool(active_serial and serial == active_serial),
        })
    return entries


def _experiment_spectrometer_devices():
    """GET /api/experiment/spectrometers：聚合 Avantes 与 Andor 设备列表。"""
    devices = []
    errors = {}
    try:
        devices.extend(enumerate_avantes_devices())
    except Exception as exc:
        errors['avantes'] = str(exc)
    try:
        devices.extend(_andor_device_entries())
    except Exception as exc:
        errors['andor'] = str(exc)
    return {'devices': devices, 'errors': errors}


CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "simlibs-web/1.0"
    protocol_version = "HTTP/1.1"

    def _authorized(self):
        origin = self.headers.get('Origin')
        if origin and origin not in TRUSTED:
            self._json({'error': {'message': '不可信 origin'}}, 403); return False
        if not hmac.compare_digest(self.headers.get('X-SimLIBS-Token', ''), TOKEN):
            self._json({'error': {'message': '无效 session token'}}, 401); return False
        return True

    def end_headers(self):
        origin = self.headers.get('Origin')
        if origin in TRUSTED:
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Vary', 'Origin')
            self.send_header('Access-Control-Expose-Headers', 'Content-Disposition')
        super().end_headers()

    def do_OPTIONS(self):
        if self.headers.get('Origin') not in TRUSTED:
            self._json({'error': {'message': '不可信 origin'}}, 403); return
        self._send(204, b'', 'text/plain', {'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
                   'Access-Control-Allow-Headers': 'Content-Type, X-SimLIBS-Token'})

    # ---- 基础工具 ----
    def log_message(self, fmt: str, *args: Any) -> None:  # 精简访问日志
        pass

    def handle_one_request(self):
        # 浏览器关闭 keep-alive 连接属正常现象，不打印回溯
        try:
            super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError):
            self.close_connection = True

    def _send(self, status: int, body: bytes, content_type: str,
              extra: Optional[dict] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _json(self, obj: Any, status: int = 200) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _fail(self, exc: Exception) -> None:
        if isinstance(exc, ApiError):
            self._json(exc.to_dict(), exc.status)
            return
        if isinstance(exc, StageError):
            self._json({'error': {'code': 'stage', 'message': str(exc)}}, 400)
            return
        import traceback
        traceback.print_exc()
        self._json({"error": {"code": "internal", "message": f"{type(exc).__name__}: {exc}"}}, 500)

    def _body(self) -> Any:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ApiError(400, f"请求体不是合法 JSON：{exc}", "validation")

    def _serve_one_click_export(self) -> None:
        """POST/GET /api/experiment/one-click/export：导出 3 表 .xlsx 工作簿。

        采集进行中或无数据可导出时返回 JSON 400；成功返回二进制附件流。"""
        status = EXPERIMENT_COORDINATOR.status()
        active_phases = ('pre_roll', 'waiting_spectrum', 'running', 'waiting_home')
        if status.get('active') or status.get('busy') or status.get('phase') in active_phases:
            raise ApiError(400, '采集进行中，暂时无法导出实验数据', 'export_busy')
        try:
            filename, raw = build_one_click_export_xlsx(
                EXPERIMENT_COORDINATOR, SPECTROMETER_MANAGER, ENERGYMETER_MANAGER,
                STAGE_MANAGER, DISPLACEMENT_MANAGER)
        except ValueError as exc:
            raise ApiError(400, str(exc), 'export_empty')
        self._send(200, raw, XLSX_MEDIA_TYPE,
                  {'Content-Disposition': f'attachment; filename="{filename}"'})

    # ---- 路由 ----
    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized(): return
        try:
            url = urlparse(self.path)
            parts = [p for p in url.path.split("/") if p]
            if not parts or parts[0] != "api":
                self._static(url.path)
                return
            q = parse_qs(url.query)
            if parts == ["api", "status"]:
                self._json(BACKEND.engine_status(q.get('mode',['local'])[0]))
            elif parts == ['api', 'experiment', 'status']:
                self._json(STAGE_MANAGER.read_status())
            elif parts == ['api', 'experiment', 'spectrometer', 'config']:
                self._json(SPECTROMETER_CONFIG.get_config())
            elif parts == ['api', 'experiment', 'spectrometer', 'status']:
                self._json(SPECTROMETER_MANAGER.status())
            elif parts == ['api', 'experiment', 'spectrometers']:
                self._json(_experiment_spectrometer_devices())
            elif parts == ['api', 'experiment', 'spectrometer', 'latest']:
                latest = SPECTROMETER_MANAGER.read_latest()
                self._json(latest if latest is not None else {'ready': False})
            elif parts == ['api', 'experiment', 'spectrometer', 'preview-frames']:
                self._spectrometer_preview_frames(q)
            elif parts == ['api', 'experiment', 'spectrometer', 'stream']:
                self._spectrometer_stream()
            elif parts == ['api', 'experiment', 'andor', 'config']:
                self._json(ANDOR_CONFIG.get_config())
            elif parts == ['api', 'experiment', 'andor', 'status']:
                self._json(ANDOR_MANAGER.status())
            elif parts == ['api', 'experiment', 'andor', 'probe']:
                self._json(probe_andor_sdk())
            elif parts == ['api', 'experiment', 'andor', 'detect']:
                self._json(probe_andor_sdk())
            elif parts == ['api', 'experiment', 'andor', 'latest']:
                latest = ANDOR_MANAGER.read_latest()
                self._json(latest if latest is not None else {'ready': False})
            elif parts == ['api', 'experiment', 'andor', 'preview-frames']:
                self._spectrometer_preview_frames(q, manager=ANDOR_MANAGER)
            elif parts == ['api', 'experiment', 'andor', 'stream']:
                self._andor_stream()
            elif parts == ['api', 'experiment', 'energymeter', 'config']:
                self._json(ENERGYMETER_CONFIG.get_config())
            elif parts == ['api', 'experiment', 'energymeter', 'status']:
                self._json(ENERGYMETER_MANAGER.status())
            elif parts == ['api', 'experiment', 'energymeter', 'stream']:
                self._energymeter_stream()
            elif parts == ['api', 'experiment', 'displacement', 'status']:
                self._json(DISPLACEMENT_MANAGER.status())
            elif parts == ['api', 'experiment', 'displacement', 'ports']:
                self._json(DISPLACEMENT_MANAGER.list_ports())
            elif parts == ['api', 'experiment', 'displacement', 'config']:
                self._json(DISPLACEMENT_CONFIG.get_config())
            elif parts == ['api', 'experiment', 'displacement', 'stream']:
                self._displacement_stream()
            elif parts == ['api', 'experiment', 'one-click', 'status']:
                self._json(EXPERIMENT_COORDINATOR.status())
            elif parts == ['api', 'experiment', 'one-click', 'export']:
                self._serve_one_click_export()
            elif parts == ['api', 'experiment', 'one-click', 'stream']:
                self._one_click_stream()
            elif parts == ['api', 'experiment', 'device-configs']:
                self._json(scan_device_configs())
            elif parts == ['api', 'experiment', 'device-configs', 'preview']:
                file_id = q.get('id', [''])[0]
                if not file_id:
                    raise ApiError(400, 'id is required', 'validation')
                try:
                    self._json(read_device_config_file(file_id))
                except KeyError:
                    raise ApiError(404, 'file not found', 'not_found')
            elif parts == ['api', 'experiment', 'stream']:
                self._experiment_stream()
            elif parts == ['api', 'experiment', 'events']:
                self._experiment_events_stream()
            elif parts == ['api', 'experiment', 'watch', 'status']:
                self._json(HOT_FOLDER_WATCHER.status())
            elif parts == ['api', 'experiment', 'watch', 'stream']:
                self._watch_stream()
            elif parts == ['api', 'diagnostics']:
                from simlibs_ui.runtime_diagnostics import inspect_runtime
                recheck = q.get('recheck', ['0'])[0] in ('1', 'true', 'yes')
                try:
                    STAGE_MANAGER.auto_init_if_ready(force_retry=recheck)
                except Exception:
                    pass
                self._json(inspect_runtime(BACKEND.engine_status('local').get('local'), BACKEND.get_settings(),
                                           stage_manager=STAGE_MANAGER))
            elif parts == ["api", "params"]:
                self._json(BACKEND.default_params())
            elif parts == ["api", "settings"]:
                self._json(BACKEND.get_settings())
            elif parts == ["api", "preview"]:
                def qget(key: str, default: str) -> str:
                    return q.get(key, [default])[0]
                pd = {
                    "te": _num(qget("te", "1.0")),
                    "ne": _num(qget("ne", "1e17")),
                    "resolution": _num(qget("resolution", "5000")),
                    "low_w": _num(qget("low_w", "350")),
                    "up_w": _num(qget("up_w", "560")),
                    "max_ion_charge": _num(qget("max_ion_charge", "2")),
                    "mode": qget("mode", "dynamic"),
                    "mode_version":_num(qget('mode_version','1')),
                    "headless": True,
                    "resample": qget("resample", "0") == "1",
                    "intensity_scale":qget('intensity_scale','photon'),
                }
                params = CommonParams.from_api(pd)
                elements = [e for e in (q.get("elements", [""])[0]).split(",") if e.strip()]
                self._json(BACKEND.preview(params, elements))
            elif parts == ["api", "jobs"]:
                self._json({"jobs": BACKEND.list_jobs()})
            elif len(parts) == 3 and parts[:2] == ["api", "jobs"]:
                self._json(BACKEND.get_job(parts[2]))
            elif len(parts) == 4 and parts[1] == "jobs" and parts[3] == "result":
                if 'frame' in q:
                    try:frame=int(q['frame'][0])
                    except ValueError:raise ApiError(400,'frame 必须为整数','validation')
                    self._json(BACKEND.get_result(parts[2],frame=frame))
                else:self._json(BACKEND.get_result(parts[2],sample=int(q['sample'][0]) if 'sample' in q else None))
            elif len(parts) == 4 and parts[1] == "jobs" and parts[3] == "events":
                self._sse(parts[2])
            elif len(parts) == 4 and parts[1] == "jobs" and parts[3] == "export":
                kind = q.get("kind", ["csv"])[0]
                frame: Optional[int] = None
                if "frame" in q:
                    try:
                        frame = int(q["frame"][0])
                    except ValueError:
                        raise ApiError(400, "frame 必须是整数", "validation")
                payload = BACKEND.export(parts[2], kind, frame)
                body = payload.payload
                if isinstance(body, str):
                    body = body.encode("utf-8")
                self._send(200, body, payload.media_type,
                           {"Content-Disposition": f'attachment; filename="{payload.filename}"'})
            else:
                raise ApiError(404, f"未知接口：{url.path}", "not_found")
        except ApiError as exc:
            self._fail(exc)
        except Exception as exc:
            self._fail(exc)

    def do_POST(self) -> None:  # noqa: N802
        if not self._authorized(): return
        try:
            parts = [p for p in urlparse(self.path).path.split("/") if p]
            if parts[:2] == ['api', 'spectrum-browser']:
                # Selected bytes only, bounded before allocating/reading the body.
                action = parts[2] if len(parts) == 3 else ''
                limit = 42_668_000 if action in ('import', 'references') else 65_536
                try:
                    length = int(self.headers.get('Content-Length') or 0)
                    if self.headers.get('Transfer-Encoding') or not 0 < length <= limit:
                        self.close_connection = True
                        raise ApiError(413, '光谱浏览请求长度非法或超限', 'upload_limit')
                    body = self._body()
                    self._json(SPECTRUM_BROWSER.call(action, body, BACKEND.get_settings()))
                except (ValueError, TypeError, KeyError, IndexError, OSError) as error:
                    raise ApiError(400, str(error), 'spectrum_validation') from error
                return
            if parts[:2] == ['api', 'experiment']:
                try:
                    self._experiment_post(parts, self._body())
                except WatchError as exc:
                    raise ApiError(400, str(exc), 'watch_error') from exc
                return
            body = self._body()
            if parts == ['api', 'shutdown']:
                self._json({'stopping': True})
                def stop():
                    EXPERIMENT_COORDINATOR.shutdown()
                    BACKEND.shutdown(); STAGE_MANAGER.shutdown(); HOT_FOLDER_WATCHER.shutdown()
                    ENERGYMETER_MANAGER.shutdown(); SPECTROMETER_MANAGER.shutdown()
                    DISPLACEMENT_MANAGER.shutdown()
                    ANDOR_MANAGER.shutdown(); self.server.shutdown()
                threading.Thread(target=stop, daemon=True).start()
            elif parts == ['api', 'simulate', 'advanced']:
                self._json({'job_id': BACKEND.start_advanced(body)})
            elif parts == ["api", "simulate", "single"]:
                self._json({"job_id": BACKEND.start_single(SingleRequest.from_api(body))})
            elif parts==['api','templates','validate']:
                req=BatchRequest.from_api(body)
                if req.template_plan is None:raise ApiError(400,'需要template_csv','validation')
                BACKEND.validate_batch(req)
                self._json({k:v for k,v in req.template_plan.items() if k not in ('source_csv','entries')})
            elif parts == ["api", "simulate", "batch"]:
                self._json({"job_id": BACKEND.start_batch(BatchRequest.from_api(body))})
            elif parts == ["api", "simulate", "scan"]:
                self._json({"job_id": BACKEND.start_scan(ScanRequest.from_api(body))})
            elif parts == ['api', 'convert']:
                from backend_api import ConversionRequest
                req=ConversionRequest.from_api(body)
                try:sources=SPECTRUM_BROWSER.conversion_snapshot(req.documents)
                except ValueError as error:raise ApiError(400,str(error),'conversion_input') from error
                self._json({'job_id':BACKEND.start_convert(sources,req.target,req.merge,output_dir=req.output_dir,output_dirs=req.output_dirs,documents=req.documents)})
            elif len(parts) == 4 and parts[1] == "jobs" and parts[3] == "cancel":
                ok = BACKEND.cancel(parts[2])
                self._json({"cancelled": bool(ok)})
            elif len(parts)==4 and parts[1]=='jobs' and parts[3]=='resume':
                if body:raise ApiError(400,'续跑不得附加新参数/模板','validation')
                self._json({'job_id':BACKEND.resume(parts[2])})
            elif parts == ["api", "settings"]:
                self._json(BACKEND.save_settings(body))
            else:
                raise ApiError(404, f"未知接口：{urlparse(self.path).path}", "not_found")
        except ApiError as exc:
            self._fail(exc)
        except Exception as exc:
            self._fail(exc)

    # ---- 静态文件 ----
    def _static(self, path: str) -> None:
        if path in ("", "/"):
            path = "/index.html"
        target = (STATIC_DIR / path.lstrip("/")).resolve()
        if not str(target).startswith(str(STATIC_DIR)) or not target.is_file():
            self._send(404, "404 Not Found".encode("utf-8"), "text/plain; charset=utf-8")
            return
        body = target.read_bytes()
        ctype = CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
        self._send(200, body, ctype)

    # ---- SSE 事件流 ----
    def _sse(self, job_id: str) -> None:
        job = BACKEND.get_job(job_id)  # 不存在时抛 404
        self.close_connection = True   # SSE 结束后由服务端关闭连接，浏览器会自动重连
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        q = BACKEND.subscribe(job_id)
        try:
            for ev in list(job["events"]):     # 先重放已有事件（dict 或 JobEvent 均可）
                data = ev if isinstance(ev, dict) else ev.to_dict()
                if not self._write_sse(data):
                    return
            if job["status"] in TERMINAL_STATUSES:
                return
            while True:
                kind, item = q.get(timeout=12)
                if kind == "timeout":
                    if not self._write_sse(None):
                        return
                    continue
                if kind == "close":
                    return
                data = item.to_dict()
                if not self._write_sse(data):
                    return
                if data.get("final"):
                    return
        except ApiError:
            pass
        finally:
            q.close()

    def _write_sse(self, ev: Optional[dict]) -> bool:
        try:
            if ev is None:
                self.wfile.write(b": ping\n\n")
            else:
                data = json.dumps(ev, ensure_ascii=False)
                self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return False

    # ---- 实验集成（位移平台 9030） ----
    def _experiment_post(self, parts, body) -> None:
        """实验集成 POST 路由：init/move/stop/exit/home/zero/params/limits/script/exec。"""
        if parts == ['api', 'experiment', 'watch', 'start']:
            directory = body.get('directory')
            if not isinstance(directory, str) or not directory.strip():
                raise ApiError(400, 'directory 不能为空', 'validation')
            self._json(HOT_FOLDER_WATCHER.start(directory))
            return
        if parts == ['api', 'experiment', 'watch', 'stop']:
            self._json(HOT_FOLDER_WATCHER.stop())
            return
        if parts == ['api', 'experiment', 'watch', 'import-latest']:
            self._json(HOT_FOLDER_WATCHER.import_latest(body.get('directory')))
            return
        if parts == ['api', 'experiment', 'init']:
            self._json(STAGE_MANAGER.init(dll_path=body.get('dll_path'), mock=body.get('mock')))
        elif parts == ['api', 'experiment', 'spectrometer', 'config']:
            dll_path = body.get('dll_path')
            if dll_path is not None and not isinstance(dll_path, str):
                raise ApiError(400, 'dll_path 必须为字符串或 null', 'validation')
            self._json(SPECTROMETER_CONFIG.set_dll_path(dll_path))
        elif parts == ['api', 'experiment', 'spectrometer', 'connect']:
            try:
                serial_number = body.get('serial_number')
                if serial_number is not None and not isinstance(serial_number, str):
                    raise ApiError(400, 'serial_number 必须为字符串或 null', 'validation')
                self._json(SPECTROMETER_MANAGER.connect(
                    serial_number=(serial_number or '').strip() or None))
            except SpectrometerError as exc:
                raise ApiError(400, str(exc), 'validation')
        elif parts == ['api', 'experiment', 'spectrometer', 'measure']:
            try:
                self._json(SPECTROMETER_MANAGER.start_measure(
                    mode=body.get('mode') or 'single',
                    integration_time_ms=1.05 if body.get('integration_time_ms') is None else body.get('integration_time_ms'),
                    averages=1 if body.get('averages') is None else body.get('averages'),
                    trigger_mode=body.get('trigger_mode') or 'software',
                    trigger_edge=body.get('trigger_edge') or 'rising',
                    delay_us=1.0 if body.get('delay_us') is None else body.get('delay_us'),
                    frame_count=50 if body.get('frame_count') is None else body.get('frame_count'),
                    interval_ms=100.0 if body.get('interval_ms') is None else body.get('interval_ms'),
                    subtract_dark=bool(body.get('subtract_dark', False)),
                ))
            except SpectrometerError as exc:
                raise ApiError(400, str(exc), 'validation')
        elif parts == ['api', 'experiment', 'spectrometer', 'stop']:
            run_id = body.get('run_id')
            if run_id is not None and not isinstance(run_id, str):
                raise ApiError(400, 'run_id must be a string or null', 'validation')
            # optional run_id forwards to manager.stop(run_id=...) for strict
            # ownership; absent/empty run_id keeps the legacy stop-current path
            self._json(SPECTROMETER_MANAGER.stop(run_id=(run_id or '').strip() or None))
        elif parts == ['api', 'experiment', 'spectrometer', 'dark']:
            integration_time_ms = body.get('integration_time_ms', 1.05)
            averages = body.get('averages', 1)
            try:
                self._json(SPECTROMETER_MANAGER.capture_dark(
                    integration_time_ms=integration_time_ms, averages=averages))
            except SpectrometerError as exc:
                raise ApiError(400, str(exc), 'validation')
        elif parts == ['api', 'experiment', 'spectrometer', 'disconnect']:
            SPECTROMETER_MANAGER.disconnect()
            self._json(SPECTROMETER_MANAGER.status())
        elif parts == ['api', 'experiment', 'spectrometer', 'send-to-browser']:
            try:
                result = SPECTROMETER_MANAGER.send_to_browser(
                    SPECTRUM_BROWSER, name=body.get('name'), all_frames=body.get('all_frames', False))
                displacement_stats = EXPERIMENT_COORDINATOR.get_displacement_stats(
                    spec_run_id=SPECTROMETER_MANAGER.run_id)
                if displacement_stats is not None:
                    result['displacement_stats'] = displacement_stats
                    for item in result.get('documents') or []:
                        info = item.get('info') if isinstance(item, dict) else None
                        if isinstance(info, dict):
                            info.setdefault('metadata', {})['displacement_stats'] = displacement_stats
                self._json(result)
            except SpectrometerError as exc:
                raise ApiError(400, str(exc), 'validation')
        elif parts == ['api', 'experiment', 'spectrometer', 'save-raw8']:
            directory = body.get('directory')
            if not isinstance(directory, str) or not directory.strip():
                raise ApiError(400, 'directory 不能为空', 'validation')
            try:
                self._json(SPECTROMETER_MANAGER.save_raw8_files(directory))
            except SpectrometerError as exc:
                raise ApiError(400, str(exc), 'validation')
        elif parts == ['api', 'experiment', 'spectrometer', 'export-raw8']:
            index = body.get('index')
            if index is not None and (isinstance(index, bool) or not isinstance(index, int)):
                raise ApiError(400, 'index 必须为整数', 'validation')
            try:
                if index is None:
                    filename, raw_bytes = SPECTROMETER_MANAGER.export_raw8_single()
                else:
                    filename, raw_bytes = SPECTROMETER_MANAGER.export_raw8_frame(index=index)
            except SpectrometerError as exc:
                raise ApiError(400, str(exc), 'validation')
            self._send(200, raw_bytes, 'application/octet-stream',
                       {'X-Suggested-Filename': filename,
                        'Content-Disposition': f'attachment; filename="{filename}"'})
        elif parts == ['api', 'experiment', 'spectrometer', 'clear']:
            try:
                self._json(SPECTROMETER_MANAGER.clear_preview())
            except SpectrometerError as exc:
                raise ApiError(400, str(exc), 'validation')
        elif parts == ['api', 'experiment', 'andor', 'config']:
            sdk_path = body.get('sdk_path')
            controller_sdk_path = body.get('controller_sdk_path')
            calibration = body.get('calibration')
            if sdk_path is not None and not isinstance(sdk_path, str):
                raise ApiError(400, 'sdk_path 必须为字符串或 null', 'validation')
            if controller_sdk_path is not None and not isinstance(controller_sdk_path, str):
                raise ApiError(400, 'controller_sdk_path 必须为字符串或 null', 'validation')
            if calibration is not None and not isinstance(calibration, dict):
                raise ApiError(400, 'calibration 必须为对象或 null', 'validation')
            if sdk_path is not None:
                self._json(ANDOR_CONFIG.set_sdk_path(sdk_path))
                return
            if controller_sdk_path is not None:
                self._json(ANDOR_CONFIG.set_controller_sdk_path(controller_sdk_path))
                return
            if calibration is not None:
                self._json(ANDOR_CONFIG.set_calibration(calibration))
                return
            self._json(ANDOR_CONFIG.get_config())
        elif parts == ['api', 'experiment', 'andor', 'connect']:
            try:
                serial_number = body.get('serial_number')
                if serial_number is not None and not isinstance(serial_number, str):
                    raise ApiError(400, 'serial_number 必须为字符串或 null', 'validation')
                self._json(ANDOR_MANAGER.connect(
                    serial_number=(serial_number or '').strip() or None))
            except AndorError as exc:
                raise ApiError(400, str(exc), 'validation')
        elif parts == ['api', 'experiment', 'andor', 'measure']:
            try:
                integration_time_us = body.get('integration_time_us')
                integration_time_ms = body.get('integration_time_ms')
                if integration_time_us is None and integration_time_ms is not None:
                    integration_time_us = float(integration_time_ms) * 1000.0
                if integration_time_us is not None:
                    integration_time_ms = float(integration_time_us) / 1000.0
                extra_start_settings = {}
                acq_mode = body.get('acq_mode')
                if acq_mode is not None:
                    if not isinstance(acq_mode, str) or not acq_mode:
                        raise ApiError(400, 'acq_mode 必须为字符串', 'validation')
                    extra_start_settings['acq_mode'] = acq_mode
                self._json(ANDOR_MANAGER.start_measure(
                    mode=body.get('mode') or 'single',
                    integration_time_ms=1.05 if integration_time_ms is None else integration_time_ms,
                    averages=1 if body.get('averages') is None else body.get('averages'),
                    trigger_mode=body.get('trigger_mode') or 'software',
                    trigger_edge=body.get('trigger_edge') or 'rising',
                    delay_us=1.0 if body.get('delay_us') is None else body.get('delay_us'),
                    frame_count=50 if body.get('frame_count') is None else body.get('frame_count'),
                    interval_ms=100.0 if body.get('interval_ms') is None else body.get('interval_ms'),
                    subtract_dark=bool(body.get('subtract_dark', False)),
                    extra_start_settings=extra_start_settings or None,
                ))
            except AndorError as exc:
                raise ApiError(400, str(exc), 'validation')
        elif parts == ['api', 'experiment', 'andor', 'stop']:
            self._json(ANDOR_MANAGER.stop())
        elif parts == ['api', 'experiment', 'andor', 'dark']:
            try:
                self._json(ANDOR_MANAGER.capture_dark(
                    integration_time_ms=body.get('integration_time_ms', 1.05),
                    averages=body.get('averages', 1)))
            except AndorError as exc:
                raise ApiError(400, str(exc), 'validation')
        elif parts == ['api', 'experiment', 'andor', 'disconnect']:
            ANDOR_MANAGER.disconnect()
            self._json(ANDOR_MANAGER.status())
        elif parts == ['api', 'experiment', 'andor', 'send-to-browser']:
            try:
                self._json(ANDOR_MANAGER.send_to_browser(
                    SPECTRUM_BROWSER, name=body.get('name'), all_frames=body.get('all_frames', False)))
            except AndorError as exc:
                raise ApiError(400, str(exc), 'validation')
        elif parts == ['api', 'experiment', 'energymeter', 'config']:
            dll_path = body.get('dll_path')
            if dll_path is not None and not isinstance(dll_path, str):
                raise ApiError(400, 'dll_path 必须为字符串或 null', 'validation')
            self._json(ENERGYMETER_CONFIG.set_dll_path(dll_path))
        elif parts == ['api', 'experiment', 'energymeter', 'start']:
            try:
                ENERGYMETER_MANAGER.start(
                    wavelength_nm=body.get('wavelength_nm'),
                    range_value=body.get('range_value'),
                    trigger_threshold=body.get('trigger_threshold'),
                    mode=body.get('mode'),
                    avg_time_ms=body.get('avg_time_ms'),
                    avg_count=body.get('avg_count'),
                    duration_s=body.get('duration_s'),
                )
                self._json(ENERGYMETER_MANAGER.status())
            except EnergyMeterError as exc:
                raise ApiError(400, str(exc), 'energymeter_error')
        elif parts == ['api', 'experiment', 'energymeter', 'pause']:
            ENERGYMETER_MANAGER.pause()
            self._json(ENERGYMETER_MANAGER.status())
        elif parts == ['api', 'experiment', 'energymeter', 'stop']:
            ENERGYMETER_MANAGER.stop()
            self._json(ENERGYMETER_MANAGER.status())
        elif parts == ['api', 'experiment', 'energymeter', 'clear']:
            ENERGYMETER_MANAGER.clear()
            self._json(ENERGYMETER_MANAGER.status())
        elif parts == ['api', 'experiment', 'energymeter', 'params']:
            try:
                ENERGYMETER_MANAGER.update_params(
                    wavelength_nm=body.get('wavelength_nm'),
                    range_value=body.get('range_value'),
                    trigger_threshold=body.get('trigger_threshold'),
                    avg_time_ms=body.get('avg_time_ms'),
                    avg_count=body.get('avg_count'),
                )
                self._json(ENERGYMETER_MANAGER.status())
            except EnergyMeterError as exc:
                raise ApiError(400, str(exc), 'energymeter_error')
        elif parts == ['api', 'experiment', 'displacement', 'config']:
            try:
                self._json(DISPLACEMENT_MANAGER.update_config(body))
            except DisplacementError as exc:
                raise ApiError(400, str(exc), 'displacement_error')
        elif parts == ['api', 'experiment', 'displacement', 'start']:
            try:
                DISPLACEMENT_MANAGER.start(
                    port=body.get('port'),
                    mode=body.get('mode'),
                    channel=body.get('channel'),
                    rate=body.get('rate'),
                    filter=body.get('filter'),
                    smooth_window=body.get('smooth_window'),
                )
                self._json(DISPLACEMENT_MANAGER.status())
            except DisplacementError as exc:
                raise ApiError(400, str(exc), 'displacement_error')
        elif parts == ['api', 'experiment', 'displacement', 'stop']:
            try:
                self._json(DISPLACEMENT_MANAGER.stop())
            except DisplacementError as exc:
                raise ApiError(400, str(exc), 'displacement_error')
        elif parts == ['api', 'experiment', 'displacement', 'tare']:
            try:
                self._json(DISPLACEMENT_MANAGER.tare(body.get('channel')))
            except DisplacementError as exc:
                raise ApiError(400, str(exc), 'displacement_error')
        elif parts == ['api', 'experiment', 'displacement', 'recording']:
            action = body.get('action')
            try:
                if action == 'start':
                    self._json(DISPLACEMENT_MANAGER.start_recording(body.get('output_dir')))
                elif action == 'stop':
                    self._json(DISPLACEMENT_MANAGER.stop_recording())
                else:
                    raise ApiError(400, 'action 必须为 start 或 stop', 'validation')
            except DisplacementError as exc:
                raise ApiError(400, str(exc), 'displacement_error')
        elif parts == ['api', 'experiment', 'one-click', 'start']:
            try:
                EXPERIMENT_COORDINATOR.start(
                    stage_script=body.get('stage_script'),
                    spec_params=body.get('spec_params'),
                    energy_params=body.get('energy_params'),
                    use_energymeter=body.get('use_energymeter', True),
                    use_spectrometer=body.get('use_spectrometer', True),
                )
                self._json(EXPERIMENT_COORDINATOR.status())
            except CoordinatorError as exc:
                raise ApiError(400, str(exc), 'coordinator_error')
        elif parts == ['api', 'experiment', 'one-click', 'stop']:
            self._json(EXPERIMENT_COORDINATOR.stop())
        elif parts == ['api', 'experiment', 'one-click', 'export']:
            self._serve_one_click_export()
        elif parts == ['api', 'experiment', 'device-configs']:
            avantes_ini_dir = body.get('avantes_ini_dir')
            thorlabs_config_dir = body.get('thorlabs_config_dir')
            if avantes_ini_dir is not None and not isinstance(avantes_ini_dir, str):
                raise ApiError(400, 'avantes_ini_dir 必须为字符串或 null', 'validation')
            if thorlabs_config_dir is not None and not isinstance(thorlabs_config_dir, str):
                raise ApiError(400, 'thorlabs_config_dir 必须为字符串或 null', 'validation')
            if avantes_ini_dir is not None:
                DEVICE_SETTINGS.set_avantes_ini_dir(avantes_ini_dir or None)
            if thorlabs_config_dir is not None:
                DEVICE_SETTINGS.set_thorlabs_config_dir(thorlabs_config_dir or None)
            self._json(scan_device_configs())
        elif parts == ['api', 'experiment', 'move']:
            axis = body.get('axis')
            if axis not in ('x', 'y'):
                raise ApiError(400, 'axis 必须为 x 或 y', 'validation')
            pos = body.get('pos')
            if not isinstance(pos, (int, float)):
                raise ApiError(400, 'pos 必须为数字', 'validation')
            STAGE_MANAGER.move(axis, float(pos))
            self._json({'axis': axis, 'pos': float(pos)})
        elif parts == ['api', 'experiment', 'move_xy']:
            x = body.get('x')
            y = body.get('y')
            if not isinstance(x, (int, float)) or isinstance(x, bool):
                raise ApiError(400, 'x 必须为数字', 'validation')
            if not isinstance(y, (int, float)) or isinstance(y, bool):
                raise ApiError(400, 'y 必须为数字', 'validation')
            if not math.isfinite(float(x)) or not math.isfinite(float(y)):
                raise ApiError(400, 'x/y 必须为有限数字', 'validation')
            STAGE_MANAGER.move_xy(float(x), float(y))
            self._json({'x': float(x), 'y': float(y)})
        elif parts == ['api', 'experiment', 'stop']:
            STAGE_MANAGER.stop()
            self._json({'stopped': True})
        elif parts == ['api', 'experiment', 'exit']:
            self._json(STAGE_MANAGER.exit())
        elif parts == ['api', 'experiment', 'home']:
            axis = body.get('axis', 'both')
            if axis not in ('x', 'y', 'both'):
                raise ApiError(400, 'axis 必须为 x、y 或 both', 'validation')
            STAGE_MANAGER.home(axis)
            self._json({'axis': axis})
        elif parts == ['api', 'experiment', 'zero']:
            axis = body.get('axis')
            if axis not in ('x', 'y'):
                raise ApiError(400, 'axis 必须为 x 或 y', 'validation')
            STAGE_MANAGER.zero(axis)
            self._json({'axis': axis})
        elif parts == ['api', 'experiment', 'params']:
            dll_path = body.get('dll_path')
            STAGE_MANAGER.set_params(
                x_speed=body.get('x_speed'), y_speed=body.get('y_speed'),
                x_acc=body.get('x_acc'), y_acc=body.get('y_acc'),
                dll_path=dll_path)
            if dll_path:
                try:
                    STAGE_MANAGER.auto_init_if_ready(force_retry=True)
                except Exception:
                    pass
            self._json(STAGE_MANAGER.read_status())
        elif parts == ['api', 'experiment', 'limits']:
            enabled = bool(body.get('enabled', True))
            STAGE_MANAGER.set_limits(enabled)
            self._json({'limits_enabled': enabled})
        elif len(parts) == 4 and parts[:2] == ['api', 'experiment'] and parts[3] == 'exec':
            lines = body.get('lines')
            text = body.get('text')
            if lines is not None:
                if not isinstance(lines, list) or not lines:
                    raise ApiError(400, 'lines 必须为非空数组', 'validation')
                payload = list(lines)
            elif text is not None:
                payload = text
            else:
                raise ApiError(400, '需要 lines 数组或 text 字符串', 'validation')
            STAGE_MANAGER.exec(payload)
            self._json({'started': True})
        elif parts == ['api', 'experiment', 'resume']:
            STAGE_MANAGER.resume_script()
            self._json({'resumed': True})
        elif parts == ['api', 'experiment', 'calibrate_limits']:
            # 触发低速行程与限位标定；成功后 travel_limits 自动写入并持久化
            axes = body.get('axes', 'both')
            if not isinstance(axes, str):
                raise ApiError(400, 'axes 必须为 x、y 或 both', 'validation')
            if axes not in ('x', 'y', 'both'):
                raise ApiError(400, 'axes 必须为 x、y 或 both', 'validation')
            seek = body.get('max_seek_mm', 45.0)
            if isinstance(seek, bool) or not isinstance(seek, (int, float)):
                raise ApiError(400, 'max_seek_mm 必须为数字', 'validation')
            self._json(STAGE_MANAGER.calibrate_limits(axes=axes, max_seek_mm=float(seek)))
        elif parts == ['api', 'experiment', 'travel_limits']:
            if body.get('reset'):
                self._json(STAGE_MANAGER.reset_travel_limits())
                return
            if body.get('default'):
                self._json(STAGE_MANAGER.reset_travel_limits(default=True))
                return
            self._json(STAGE_MANAGER.set_travel_limits(
                x_max=body.get('x_max'), y_max=body.get('y_max')))
        else:
            raise ApiError(404, f'未知接口：{urlparse(self.path).path}', 'not_found')

    def _experiment_stream(self) -> None:
        """GET /api/experiment/stream：SSE 状态流。连接即先推一帧当前快照，
        之后心跳 : ping\n\n，正常帧 data: ...\n\n，遇 CLOSE_SENTINEL 退出。"""
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        q = STAGE_MANAGER.subscribe()
        try:
            if not self._write_sse(STAGE_MANAGER.read_status()):
                return
            while True:
                item = q.get(timeout=12)
                if item is None:
                    if not self._write_sse(None):
                        return
                    continue
                if item is CLOSE_SENTINEL:
                    return
                if not self._write_sse(item):
                    return
        finally:
            STAGE_MANAGER.unsubscribe(q)

    def _experiment_events_stream(self) -> None:
        """GET /api/experiment/events：单连接多路复用 SSE。

        把 7 个实验管理器（stage/spectrometer/andor/energymeter/displacement/
        one-click/watch）的状态流合并到一条 HTTP/1.1 连接上，避免浏览器对
        127.0.0.1:<port> 的 6 条并发 HTTP/1.1 连接上限被长流占满导致存活检查超时。
        每个通道先订阅再发首帧快照，之后由独立 forwarder 线程把各管理器队列
        转发到共享 out_q，主循环统一写出；断开时 finally 必 unsubscribe 并唤醒
        forwarder，保证零泄漏订阅与线程。
        """
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

        channels = [
            ('stage', STAGE_MANAGER, CLOSE_SENTINEL, lambda item: item),
            ('spectrometer', SPECTROMETER_MANAGER, SPECTROMETER_CLOSE_SENTINEL,
             lambda item: {'type': 'status', 'status': item}),
            ('andor', ANDOR_MANAGER, SPECTROMETER_CLOSE_SENTINEL,
             lambda item: {'type': 'status', 'status': item}),
            ('energymeter', ENERGYMETER_MANAGER, ENERGYMETER_CLOSE_SENTINEL,
             lambda item: {'type': 'status', 'status': item}),
            ('displacement', DISPLACEMENT_MANAGER, DISPLACEMENT_CLOSE_SENTINEL,
             lambda item: {'type': 'status', 'status': item}),
            ('one-click', EXPERIMENT_COORDINATOR, COORDINATOR_CLOSE_SENTINEL,
             lambda item: {'type': 'status', 'status': item}),
            ('watch', HOT_FOLDER_WATCHER, WATCH_CLOSE_SENTINEL, lambda item: item),
        ]
        snapshots = [
            STAGE_MANAGER.read_status(),
            {'type': 'status', 'status': SPECTROMETER_MANAGER.status()},
            {'type': 'status', 'status': ANDOR_MANAGER.status()},
            {'type': 'status', 'status': ENERGYMETER_MANAGER.status()},
            {'type': 'status', 'status': DISPLACEMENT_MANAGER.status()},
            {'type': 'status', 'status': EXPERIMENT_COORDINATOR.status()},
            {'type': 'status', 'status': HOT_FOLDER_WATCHER.status()},
        ]

        out_q = queue.Queue(maxsize=128)
        stop_event = threading.Event()

        def _drain_full(q):
            try:
                q.get_nowait()
            except queue.Empty:
                pass

        def _forward(channel_name, q, sentinel, wrap):
            while not stop_event.is_set():
                item = q.get(timeout=12)
                if item is None:
                    continue
                if item is sentinel:
                    if not stop_event.is_set():
                        try:
                            out_q.put_nowait(('_close', None))
                        except queue.Full:
                            _drain_full(out_q)
                            try:
                                out_q.put_nowait(('_close', None))
                            except queue.Full:
                                pass
                    return
                payload = (channel_name, wrap(item))
                try:
                    out_q.put_nowait(payload)
                except queue.Full:
                    _drain_full(out_q)
                    try:
                        out_q.put_nowait(payload)
                    except queue.Full:
                        pass

        subs = []
        for (channel_name, manager, sentinel, wrap) in channels:
            q = manager.subscribe()
            subs.append((manager, q, sentinel))
        threads = [
            threading.Thread(
                target=_forward,
                args=(channels[i][0], subs[i][1], subs[i][2], channels[i][3]),
                daemon=True,
            )
            for i in range(len(channels))
        ]
        for t in threads:
            t.start()

        try:
            for i, (channel_name, _manager, _sentinel, _wrap) in enumerate(channels):
                if not self._write_sse({'channel': channel_name, 'event': snapshots[i]}):
                    return
            while not stop_event.is_set():
                try:
                    ch, payload = out_q.get(timeout=12)
                except queue.Empty:
                    if not self._write_sse(None):
                        return
                    continue
                if ch == '_close':
                    return
                if not self._write_sse({'channel': ch, 'event': payload}):
                    return
        finally:
            stop_event.set()
            for (manager, q, sentinel) in subs:
                try:
                    manager.unsubscribe(q)
                except Exception:
                    pass
                try:
                    q.put(sentinel)
                except Exception:
                    pass

    def _watch_stream(self) -> None:
        """GET /api/experiment/watch/stream：SSE。连接即先推状态帧，后续推
        status 与 spectrum 事件，心跳 : ping\\n\\n，遇 WATCH_CLOSE_SENTINEL 退出。"""
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        q = HOT_FOLDER_WATCHER.subscribe()
        try:
            if not self._write_sse({'type': 'status', 'status': HOT_FOLDER_WATCHER.status()}):
                return
            while True:
                item = q.get(timeout=12)
                if item is None:
                    if not self._write_sse(None):
                        return
                    continue
                if item is WATCH_CLOSE_SENTINEL:
                    return
                if not self._write_sse(item):
                    return
        finally:
            HOT_FOLDER_WATCHER.unsubscribe(q)

    def _spectrometer_preview_frames(self, q, manager=None) -> None:
        """GET /api/experiment/spectrometer/preview-frames：分页读取已保存 run 快照帧。

        只读传入 manager（默认 SPECTROMETER_MANAGER）内保存的 run 快照，不轮询真实 bridge；
        run_id 可选（缺省 None），after 为非负偏移（缺省 0），limit 为 1..64（缺省 32）。
        """
        def qget(key: str, default: str) -> str:
            return q.get(key, [default])[0]

        run_id = q.get('run_id', [None])[0] or None
        try:
            after = int(qget('after', '0'))
        except (TypeError, ValueError):
            raise ApiError(400, 'after 必须为非负整数', 'validation')
        if after < 0:
            raise ApiError(400, 'after 不能为负', 'validation')
        try:
            limit = int(qget('limit', '32'))
        except (TypeError, ValueError):
            raise ApiError(400, 'limit 必须为整数', 'validation')
        if not 1 <= limit <= 64:
            raise ApiError(400, 'limit 必须在 1..64 之间', 'validation')
        manager = manager or SPECTROMETER_MANAGER
        try:
            payload = manager.preview_frames(run_id=run_id, after=after, limit=limit)
        except SpectrometerError as exc:
            raise ApiError(400, str(exc), 'validation')
        if payload is None:
            payload = {'run_id': None, 'wavelengths': [], 'frames': [], 'total': 0}
        self._json(payload)

    def _spectrometer_stream(self) -> None:
        """GET /api/experiment/spectrometer/stream：SSE 光谱采集流。连接即推当前快照，
        之后每帧采集广播状态，心跳 : ping\\n\\n，遇 CLOSE_SENTINEL 退出。"""
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        q = SPECTROMETER_MANAGER.subscribe()
        try:
            if not self._write_sse({'type': 'status', 'status': SPECTROMETER_MANAGER.status()}):
                return
            while True:
                item = q.get(timeout=12)
                if item is None:
                    if not self._write_sse(None):
                        return
                    continue
                if item is SPECTROMETER_CLOSE_SENTINEL:
                    return
                if not self._write_sse({'type': 'status', 'status': item}):
                    return
        finally:
            SPECTROMETER_MANAGER.unsubscribe(q)

    def _andor_stream(self) -> None:
        """GET /api/experiment/andor/stream：Andor SSE 光谱采集流（与 spectrometer 流同构）。"""
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        q = ANDOR_MANAGER.subscribe()
        try:
            if not self._write_sse({'type': 'status', 'status': ANDOR_MANAGER.status()}):
                return
            while True:
                item = q.get(timeout=12)
                if item is None:
                    if not self._write_sse(None):
                        return
                    continue
                if item is SPECTROMETER_CLOSE_SENTINEL:
                    return
                if not self._write_sse({'type': 'status', 'status': item}):
                    return
        finally:
            ANDOR_MANAGER.unsubscribe(q)

    def _one_click_stream(self) -> None:
        """GET /api/experiment/one-click/stream：SSE 一键联合采集状态流。
        首帧 {'type':'status','status':...}，心跳 : ping\n\n，遇 COORDINATOR_CLOSE_SENTINEL 退出。"""
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        q = EXPERIMENT_COORDINATOR.subscribe()
        try:
            if not self._write_sse({'type': 'status', 'status': EXPERIMENT_COORDINATOR.status()}):
                return
            while True:
                item = q.get(timeout=12)
                if item is None:
                    if not self._write_sse(None):
                        return
                    continue
                if item is COORDINATOR_CLOSE_SENTINEL:
                    return
                if not self._write_sse({'type': 'status', 'status': item}):
                    return
        finally:
            EXPERIMENT_COORDINATOR.unsubscribe(q)

    def _displacement_stream(self) -> None:
        """GET /api/experiment/displacement/stream：SSE 位移传感器状态流。"""
        self.close_connection = True
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        self.end_headers()
        q = DISPLACEMENT_MANAGER.subscribe()
        try:
            if not self._write_sse({'type': 'status', 'status': DISPLACEMENT_MANAGER.status()}):
                return
            while True:
                item = q.get(timeout=12)
                if item is None:
                    if not self._write_sse(None):
                        return
                    continue
                if item is DISPLACEMENT_CLOSE_SENTINEL:
                    return
                if not self._write_sse({'type': 'status', 'status': item}):
                    return
        finally:
            DISPLACEMENT_MANAGER.unsubscribe(q)

    def _energymeter_stream(self) -> None:
        """GET /api/experiment/energymeter/stream：SSE 能量计状态流。
        连接即推 {'type':'status','status':...}，之后每条广播同格式，心跳 : ping\n\n，
        遇 ENERGYMETER_CLOSE_SENTINEL 退出，finally 必 unsubscribe。"""
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        q = ENERGYMETER_MANAGER.subscribe()
        try:
            if not self._write_sse({'type': 'status', 'status': ENERGYMETER_MANAGER.status()}):
                return
            while True:
                item = q.get(timeout=12)
                if item is None:
                    if not self._write_sse(None):
                        return
                    continue
                if item is ENERGYMETER_CLOSE_SENTINEL:
                    return
                if not self._write_sse({'type': 'status', 'status': item}):
                    return
        finally:
            ENERGYMETER_MANAGER.unsubscribe(q)


def _num(value: str) -> Any:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return value
    return int(f) if f == int(f) and "." not in str(value) and "e" not in str(value).lower() else f


def main() -> int:
    parser = argparse.ArgumentParser(description="simLIBS Web UI server")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("SIMLIBS_WEB_PORT", DEFAULT_PORT)))
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    ready = os.environ.get('SIMLIBS_READY_FILE')
    if ready:
        Path(ready).write_text(json.dumps({'endpoint': url.rstrip('/'), 'pid': os.getpid()}), encoding='utf-8')
    print(f"simLIBS Web UI · {url}")
    print(f"引擎：{BACKEND.engine_status()['engine_label']}")
    print("Ctrl+C 停止")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        EXPERIMENT_COORDINATOR.shutdown()
        BACKEND.shutdown()
        STAGE_MANAGER.shutdown()
        HOT_FOLDER_WATCHER.shutdown()
        ENERGYMETER_MANAGER.shutdown()
        DISPLACEMENT_MANAGER.shutdown()
        SPECTROMETER_MANAGER.shutdown()
        ANDOR_MANAGER.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
