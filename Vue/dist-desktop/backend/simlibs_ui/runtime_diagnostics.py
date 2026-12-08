"""Bounded, read-only runtime evidence. Never installs or probes the network."""
import contextlib
from datetime import datetime, timezone
import importlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import threading

from simlibs_ui.experiment_stage import STAGE_MANAGER, StageError, _DEFAULT_EXE, resolve_dll_dir

# These imports are used by the existing worker/adapter and export paths.
# Import names deliberately differ from pip distribution names where required.
DEPENDENCIES = (
    ('numpy', 'numpy', '任务初始化与数值计算'),
    ('pandas', 'pandas', '任务初始化与数据表'),
    ('scipy.special', 'scipy', '本地展宽'),
    ('scipy.interpolate', 'scipy', '引擎初始化与插值'),
    ('scipy.integrate', 'scipy', '高级自吸收积分'),
    ('requests', 'requests', '引擎初始化与在线请求'),
    ('bs4', 'beautifulsoup4', '适配器初始化与网页解析'),
    ('selenium.webdriver', 'selenium', '适配器初始化；未启动浏览器'),
    ('webdriver_manager.chrome', 'webdriver-manager', '适配器初始化；未下载驱动'),
    ('matplotlib.figure', 'matplotlib', '引擎初始化与图像导出'),
    ('matplotlib.backends.backend_agg', 'matplotlib', '无界面图像导出'),
    ('PIL.Image', 'Pillow', '图像与动画导出'),
)
_lock = threading.Lock()


try:
    import importlib.metadata as _distribution_metadata
except ImportError:  # Python < 3.8 无 importlib.metadata
    _distribution_metadata = None


def _distribution_version(distribution):
    """查询发行版版本；解释器过旧或元数据缺失时降级为占位文本。"""
    if _distribution_metadata is not None:
        try:
            return _distribution_metadata.version(distribution)
        except Exception:
            return '版本元数据不可用'
    try:
        import pkg_resources
        return pkg_resources.get_distribution(distribution).version
    except Exception:
        return '版本元数据不可用'


def safe_message(error):
    text = str(error)
    secret = os.environ.get('SIMLIBS_SESSION_TOKEN', '')
    if secret:
        text = text.replace(secret, '[已隐藏凭证]')
    text = re.sub(r'(?i)(token|authorization|password)([\s:=\"\']+)[^\s,;]+', r'\1=[已隐藏]', text)
    text = re.sub(r'(?i)\b[0-9a-f]{32,}\b', '[已隐藏]', text)
    return re.sub(r'[\x00-\x1f\x7f]', ' ', text)[:240]


def probe_imports(importer=importlib.import_module):
    checks = []
    for module, distribution, affected in DEPENDENCIES:
        try:
            with open(os.devnull, 'w') as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                importer(module)
            version = _distribution_version(distribution)
            checks.append(dict(module=module, distribution=distribution, state='ok', summary='导入通过 · ' + version, affected=affected))
        except Exception as error:
            checks.append(dict(module=module, distribution=distribution, state='error', summary=type(error).__name__ + ': ' + safe_message(error), affected=affected))
    return checks


def dependency_evidence(runner=subprocess.run):
    if not _lock.acquire(blocking=False):
        return dict(state='checking', checks=[], summary='另一次依赖检查正在执行，请稍后重新检查')
    try:
        options = dict(capture_output=True, text=True, encoding='utf-8', timeout=18, check=False,
                       env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1', MPLBACKEND='Agg'))
        if os.name == 'nt':
            options['creationflags'] = subprocess.CREATE_NO_WINDOW
        child = runner([sys.executable, '-B', str(Path(__file__).resolve()), '--imports'], **options)
        if child.returncode:
            return dict(state='unknown', checks=[], summary='依赖检查子进程未正常完成；未采用其日志作为就绪证据')
        checks = json.loads(child.stdout)
        if not isinstance(checks, list) or len(checks) != len(DEPENDENCIES):
            raise ValueError('依赖检查结果不完整')
        return dict(state='error' if any(item['state'] != 'ok' for item in checks) else 'ok', checks=checks,
                    summary='逐项导入检查；不代表模拟正确性或在线服务可用性')
    except subprocess.TimeoutExpired:
        return dict(state='unknown', checks=[], summary='依赖导入检查超过18秒，已停止该检查子进程；请检查解释器或安全软件后重试')
    except (OSError, ValueError, KeyError, TypeError):
        return dict(state='unknown', checks=[], summary='无法取得完整依赖导入证据，请检查所选 Python 后重新检查')
    finally:
        _lock.release()


def library_evidence(local):
    local = local or {}
    issues = local.get('issues') or {}
    evidence = [safe_message(local['error'])] if local.get('error') else []
    evidence += [safe_message(el + ': ' + '；'.join(errors)) for el, errors in list(issues.items())[:8]]
    ready = local.get('ready') is True and bool(local.get('elements'))
    state = 'error' if not ready else 'warning' if evidence else 'ok'
    return dict(state=state, summary=f"{len(local.get('elements') or [])} 个可用元素 · {local.get('csv_count', 0)} 个 CSV",
                root=local.get('root', ''), evidence=evidence,
                guidance='请恢复本程序 backend/Linedatabase 中缺失或损坏的谱线与静态元数据，然后重新检查；不要用空文件代替。' if state != 'ok' else '仅验证现有本地谱库；元素/离子覆盖范围以实际任务预检为准。')


# ---- 实验硬件（位移平台 + 光谱仪）安全只读检测 ----
# 位移平台只做文件存在性校验与运行态读取，绝不初始化控制卡、绝不拉起桥接进程。
# 光谱仪当前无驱动/SDK，提供可扩展探针槽位。

_spectrometer_probe = None


def register_spectrometer_probe(probe):
    """注册自定义光谱仪探针；传入 None 恢复默认探针。"""
    global _spectrometer_probe
    _spectrometer_probe = probe


def default_spectrometer_probe():
    """默认光谱仪探针：尚无驱动/SDK，仅检查预留的环境变量配置。"""
    configured = os.environ.get('SIMLIBS_SPECTROMETER_DLL') or os.environ.get('SIMLIBS_SPECTROMETER_DRIVER')
    if configured:
        path = Path(configured)
        if path.is_file() or path.is_dir():
            return dict(state='warning', ready=False, configured=True, driver=str(path),
                        summary='光谱仪驱动文件已配置，但尚未接入采集 SDK',
                        guidance='驱动文件存在仅代表环境已预留；接入采集 SDK 前光谱仪不可用。',
                        evidence=[f'配置路径：{path}', '驱动文件存在；采集 SDK 尚未接入'])
        return dict(state='error', ready=False, configured=True, driver=str(configured),
                    summary='光谱仪驱动配置路径不存在',
                    guidance='请修正 SIMLIBS_SPECTROMETER_DLL / SIMLIBS_SPECTROMETER_DRIVER 指向实际驱动文件，或清除该环境变量回到未接入状态。',
                    evidence=[f'配置路径不存在：{path}'])
    return dict(state='warning', ready=False, configured=False, driver='none',
                summary='尚未接入光谱仪驱动（预留检测接口）',
                guidance='光谱仪为预留检测槽位；接入驱动/SDK 后可注册自定义探针，当前不影响位移平台等其他功能。',
                evidence=['未配置 SIMLIBS_SPECTROMETER_DLL / SIMLIBS_SPECTROMETER_DRIVER', '光谱仪检测接口已预留，暂无采集 SDK'])


def spectrometer_evidence(probe=None):
    """光谱仪证据：优先使用注册/注入的探针，异常兜底，不让诊断接口 500。"""
    if probe is None:
        probe = _spectrometer_probe
    if probe is None:
        probe = default_spectrometer_probe
    try:
        result = probe() if callable(probe) else probe
        if not isinstance(result, dict):
            raise TypeError('探针必须返回字典')
    except Exception as error:
        result = dict(state='error', ready=False, configured=False, driver='none',
                      summary='光谱仪探针执行失败',
                      guidance='请检查探针实现；本次诊断不影响其余检查项。',
                      evidence=[safe_message(error)])
    return dict(
        id='spectrometer', name='光谱仪',
        state=str(result.get('state') or 'unknown'),
        ready=bool(result.get('ready')),
        configured=bool(result.get('configured')),
        driver=str(result.get('driver') or 'none'),
        summary=str(result.get('summary') or ''),
        guidance=str(result.get('guidance') or ''),
        evidence=[str(item) for item in (result.get('evidence') or [])],
    )


def stage_evidence(stage_manager=None):
    """位移平台（DFJZH9030）安全只读检测。

    仅读取 StageManager 运行态与文件存在性；绝不调用 InitCard/Home，
    绝不在未初始化时拉起桥接进程或调用 client.init()/client.read_status()。
    """
    manager = stage_manager if stage_manager is not None else STAGE_MANAGER
    with manager._lock:
        initialized = bool(getattr(manager, '_initialized', False))
        is_mock = bool(getattr(manager, '_mock', False))
        dll_path = getattr(manager, '_dll_path', None)
        last_error = getattr(manager, '_last_error', None)
        exe_path = getattr(manager, '_exe_path', None)
    bridge_exe = str(exe_path) if exe_path else str(_DEFAULT_EXE)
    bridge_exists = Path(bridge_exe).is_file()

    dll_dir = None
    dll_found = False
    if not is_mock:
        # 复用 experiment_stage.resolve_dll_dir 的解析顺序；找不到时不抛未捕获异常。
        try:
            dll_dir = str(resolve_dll_dir(dll_path))
            dll_found = True
        except StageError:
            dll_dir = None
            dll_found = False

    evidence = [
        f'驱动后端：{"模拟（mock）" if is_mock else "桥接（bridge）"}',
        f'桥接程序：{bridge_exe}（{"存在" if bridge_exists else "缺失"}）',
    ]
    if dll_found:
        evidence.append(f'控制卡驱动目录：{dll_dir}（dfjzh9030dll.dll 已定位）')
    else:
        evidence.append('dfjzh9030dll.dll 未在解析路径中找到')
    if last_error:
        evidence.append(f'最近错误：{safe_message(last_error)}')

    if is_mock:
        if last_error:
            state, ready = 'warning', False
            summary = '模拟平台驱动就绪，但最近一次操作报错'
            guidance = '模拟模式下不影响真实硬件；请查看最近错误并修正操作后重新检测。'
        elif initialized:
            state, ready = 'ok', True
            summary = '模拟平台驱动就绪且已初始化'
            guidance = '模拟模式正常；接入真实硬件时可在实验模块切换驱动后端。'
        else:
            state, ready = 'warning', True
            summary = '模拟平台驱动就绪，尚未初始化'
            guidance = '模拟模式无需真实硬件；如需真实平台，请在实验模块初始化并配置 dfjzh9030dll.dll。'
    else:
        if not bridge_exists:
            state, ready = 'error', False
            summary = '桥接程序缺失，无法连接位移平台控制卡'
            guidance = '请恢复 SimLIBS.StageBridge9030.exe 到 backend/stage_bridge 目录，或在实验中配置桥接程序路径。'
        elif not dll_found:
            state, ready = 'error', False
            summary = '未找到 dfjzh9030dll.dll 控制卡驱动'
            guidance = '请在实验模块填写 dfjzh9030dll.dll 所在目录，或设置 SIMLIBS_STAGE_DLL_DIR 环境变量。'
        elif last_error:
            state, ready = 'error', False
            summary = '控制卡驱动就绪，但最近一次操作报错'
            guidance = '请查看最近错误；常见原因包括控制卡占用、驱动目录不符或桥接进程异常，修正后重新检测。'
        elif initialized:
            state, ready = 'ok', True
            summary = '位移平台驱动就绪且已初始化'
            guidance = '只读检测通过；运动与初始化请在实验模块中操作。'
        else:
            state, ready = 'warning', True
            summary = '位移平台驱动就绪，尚未初始化控制卡'
            guidance = '驱动环境已具备；只读检测不触发初始化，请在实验模块中初始化平台。'

    return dict(
        id='stage', name='位移平台（DFJZH9030）', state=state, ready=ready,
        initialized=initialized, driver='mock' if is_mock else 'bridge',
        bridge_exe=bridge_exe, bridge_exists=bridge_exists,
        dll_dir=dll_dir, dll_found=dll_found,
        last_error=safe_message(last_error) if last_error else None,
        summary=summary, guidance=guidance, evidence=evidence,
    )


def experiment_evidence(stage_manager=None, spectrometer_probe=None):
    """汇总位移平台与光谱仪检测结果。"""
    stage = stage_evidence(stage_manager)
    spectrometer = spectrometer_evidence(spectrometer_probe)
    states = (stage['state'], spectrometer['state'])
    if states == ('ok', 'ok'):
        state = 'ok'
    elif 'error' in states:
        state = 'error'
    elif 'warning' in states:
        state = 'warning'
    else:
        state = 'unknown'

    def label(device, ok_text, bad_text, pending_text):
        return ok_text if device['state'] == 'ok' else bad_text if device['state'] == 'error' else pending_text

    summary = ' · '.join([
        label(stage, '位移平台正常', '位移平台异常', '位移平台未就绪'),
        label(spectrometer, '光谱仪正常', '光谱仪异常', '光谱仪未就绪'),
    ])
    if state == 'ok':
        guidance = '实验硬件就绪。'
    elif state == 'error':
        guidance = '请按下方各区块的修复建议处理后再重新检测。'
    elif state == 'warning':
        guidance = '部分就绪；请按各区块提示完成初始化或接入后再重新检测。'
    else:
        guidance = '请重新检测以取得实验硬件证据。'
    return dict(id='experiment', name='实验硬件', state=state, stage=stage,
                spectrometer=spectrometer, summary=summary, guidance=guidance)


def inspect_runtime(local, settings, stage_manager=None, spectrometer_probe=None):
    return dict(schema=1, checked_at=datetime.now(timezone.utc).isoformat(),
                interpreter=dict(executable=sys.executable, version=platform.python_version(), worker_executable=settings.get('python', '')),
                dependencies=dependency_evidence(), local=library_evidence(local),
                online=dict(state='unknown', summary='未检测 NIST 连通性、Chrome 或驱动版本匹配；本地模式无需这些在线条件。',
                            guidance='需要在线模式时，可在设置中配置匹配的浏览器驱动；本次检查不启动浏览器、不下载驱动、不访问 NIST。'),
                experiment=experiment_evidence(stage_manager=stage_manager, spectrometer_probe=spectrometer_probe))


if __name__ == '__main__' and sys.argv[1:] == ['--imports']:
    sys.stdout.reconfigure(encoding='utf-8')
    print(json.dumps(probe_imports(), ensure_ascii=False))
