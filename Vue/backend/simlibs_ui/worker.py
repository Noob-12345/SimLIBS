"""专属任务进程入口。先等待父进程确认所有权，再做任何慢操作。"""
import json
import os
from pathlib import Path
import sys
import time
import traceback
from .models import Parameters
from .settings import Settings
from .storage import read_history, save_result, write_json


def _validate_output_dir(value, name='输出目录'):
    if not isinstance(value, str) or not value.strip(): raise ValueError(f'{name}须为非空字符串')
    if any(ord(ch) < 32 for ch in value): raise ValueError(f'{name}不得包含控制字符或 NUL')
    if not Path(value).is_absolute(): raise ValueError(f'{name}须为绝对路径')
    return value


def execute(request, emit, cancelled):
    kind = request['kind']
    settings = Settings(**request['settings']).validated()
    directory = Path(request['directory'])
    if kind == 'convert':
        from .spectrum_conversion import execute_conversion
        sources=[]
        for file in request['source_files']:
            path=Path(file).resolve()
            if path.parent != (directory/'staging').resolve():raise ValueError('转换快照不属于本任务')
            sources.append(json.loads(path.read_text(encoding='utf-8')))
        (directory/'conversion-job').touch()
        # The task directory keeps the request/events/private manifest. Converted
        # files themselves belong in the user's validated Settings.output folder.
        merge=bool(request.get('merge'))
        if merge and request['target'] not in ('csv', 'xlsx'):
            raise ValueError('多文件合并转化仅支持 CSV 或 XLSX 格式')
        output_dir=request.get('output_dir');output_dirs=request.get('output_dirs');documents=request.get('documents')
        if output_dir is not None and output_dirs is not None:raise ValueError('output_dir 与 output_dirs 只能提供其一')
        if output_dir is not None:_validate_output_dir(output_dir,'output_dir')
        if output_dirs is not None:
            if merge:raise ValueError('merge 模式不能使用 output_dirs')
            if not isinstance(output_dirs,dict):raise ValueError('output_dirs 须为对象')
            if not isinstance(documents,list) or not documents or set(output_dirs)!=set(documents):raise ValueError('output_dirs 的 key 须与 documents 一致')
            for value in output_dirs.values():_validate_output_dir(value,'output_dirs')
        output=output_dir if output_dir is not None else settings.output
        per_source_outputs=None
        if not merge and output_dirs:per_source_outputs=[output_dirs[key] for key in documents]
        return execute_conversion(sources,request['target'],output,emit,cancelled,directory/'result',merge=merge,per_source_outputs=per_source_outputs)
    if kind == 'advanced':
        from .advanced import simulate
        p = Parameters.from_dict(request['parameters'])
        frames, origin = simulate(p, settings, request['advanced'], cancelled, emit)
        if cancelled(): return None
        return save_result(directory / 'result', frames, origin)
    if kind == 'single':
        from .adapter import simulate
        p = Parameters.from_dict(request['parameters'])
        emit('progress', message='正在计算离线 LTE/Saha 光谱' if p.webscraping=='local' else '正在请求真实 NIST 光谱', deadline=p.deadline(settings))
        frames, origin = simulate(p, settings, cancelled=cancelled, emit=emit)
        if cancelled():
            return None
        return save_result(directory / 'result', frames, origin)
    if kind == 'history':
        frames, origin = read_history(request['path'])
        return save_result(directory / 'result', frames, origin)
    if kind == 'compositions':
        from .storage import read_compositions
        df = read_compositions(request['path'], request.get('name_column', 'name'))
        if len(df) > 5000:
            raise ValueError('组成 CSV 最多 5000 行，请拆分文件')
        path = directory / 'compositions.json'
        # 缺失数据保留空字符串供 UI 校验，绝不作为 0 提交。
        write_json(path, {'kind': 'compositions', 'columns': list(df), 'records': df.fillna('').to_dict('records'), 'path': request['path']})
        return str(path)
    if kind=='resume':
        from .batch_pipeline import load_checkpoint
        from .models import BatchSpec
        from .operations import batch
        import pandas as pd
        plan,_=load_checkpoint(request['checkpoint_path'],settings)
        p=Parameters.from_dict(plan['parameters'])
        return batch(p,settings,BatchSpec(**plan['spec']),pd.DataFrame(),directory/'result',emit,cancelled,resume_checkpoint=request['checkpoint_path'])
    if kind in ('batch', 'scan'):
        from .operations import batch, scan
        from .models import BatchSpec, ScanSpec
        p = Parameters.from_dict(request['parameters'])
        if kind == 'batch':
            import pandas as pd
            return batch(p, settings, BatchSpec(**request['spec']), pd.DataFrame(request['compositions']), directory / 'result', emit, cancelled,planned=request.get('template_plan'))
        return scan(p, settings, ScanSpec(**request['spec']), directory / 'result', emit, cancelled)
    if kind == 'export':
        from .operations import export_result
        emit('progress', message='正在后台导出完整数据/图像', deadline=600)
        export_result(request['manifest'], request['target'], request['format'], view=request.get('view', 'interpolated'),
                      title=request.get('title', 'Simulated LIBS'), color=request.get('color', '#2563eb'),
                      normalize=request.get('normalize', False), cancelled=cancelled)
        path = directory / 'export.json'
        write_json(path, {'kind': 'export', 'target': request['target'], 'format': request['format']})
        return str(path)
    raise ValueError(f'未知任务：{kind}')


def main():
    request_path = Path(sys.argv[1]).resolve()
    directory = request_path.parent
    request = json.loads(request_path.read_text(encoding='utf-8'))
    events = directory / 'events.jsonl'
    def emit(event, **payload):
        with events.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(dict(job_id=request['job_id'], event=event, **payload), ensure_ascii=False, allow_nan=False) + '\n')
            stream.flush()
    cancelled = lambda: (directory / 'cancel').exists()
    # 启动门：父进程将 worker 纳入 Windows Job Object 后才创建 go 文件。
    limit = time.monotonic() + 10
    while not (directory / 'go').exists():
        if cancelled() or time.monotonic() > limit:
            return 2
        time.sleep(.02)
    os.environ['SIMLIBS_TASK_DIR'] = str(directory)
    try:
        path = execute(request, emit, cancelled)
        emit('cancelled' if cancelled() else 'success', path=path)
    except Exception as exc:
        if isinstance(exc, InterruptedError) and cancelled():
            emit('cancelled')
            return 0
        code = getattr(exc, 'code', 'task_error')
        write_json(directory / 'error.json', {'error': str(exc), 'code': code, 'traceback': traceback.format_exc()})
        emit('error', message=str(exc), code=code, log=str(directory / 'error.json'))
        return 1
    return 0


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    raise SystemExit(main())
