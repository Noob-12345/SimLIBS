"""Avantes 时序检验。退出码 0=PASS，1=FAIL，2=WARN（证据不足或行为依固件而异）。"""

import argparse
import json
import math
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from simlibs_ui import experiment_spectrometer as spec


@dataclass
class Frame:
    receipt: dict
    elapsed_ms: float
    label: int | None
    delta_ms: float | None
    counts: list


def fmt(value):
    return '—' if value is None else f'{value:.3f}'


def median(frames, key):
    values = [getattr(frame, key) for frame in frames if getattr(frame, key) is not None]
    return statistics.median(values) if values else None


def check_receipt(ack, ms, delay_us, mode):
    applied = ack.get('applied_settings') or {}
    if (ack.get('armed') is not True or applied.get('trigger_mode') != mode
            or not math.isclose(applied.get('integration_time_ms', -1), ms, rel_tol=1e-6)
            or applied.get('delay_ticks') != round(delay_us * 48)
            or applied.get('averages') != 1 or applied.get('trigger_edge') != 'rising'
            or (mode == 'hardware' and ack.get('sdk_trigger_source') != 0)):
        raise spec.SpectrometerError(f'武装回执与请求不符，收到 {ack}')
    return applied


def acquire(client, ms, delay_us, mode, pixels):
    frames = []
    previous = None
    print(f'\n{mode}  积分 {ms:g} ms  延迟 {delay_us:g} µs', flush=True)
    try:
        for _ in range(3):
            start = time.monotonic()
            ack = client.start_scan(integration_time_ms=ms, delay_us=delay_us, trigger_mode=mode)
            receipt = check_receipt(ack, ms, delay_us, mode)
            if mode == 'hardware':
                print(f'外触发已武装，等待上升沿。SDK 回执 {receipt}', flush=True)
            deadline = start + ms / 1000 + delay_us / 1e6 + (60 if mode == 'hardware' else 5)
            while time.monotonic() < deadline:
                data = client.poll_scan()
                end = time.monotonic()
                if data.get('ready') is True:
                    break
                time.sleep(0.001)
            else:
                raise spec.SpectrometerError(f'{mode} 取帧超时，已收到 {len(frames)}/3 帧')
            counts = data.get('intensities')
            if not spec._valid_intensities(counts) or len(counts) != pixels:
                raise spec.SpectrometerError('光谱数据无效或像素数与连接信息不符')
            label = spec.timestamp_label(data)
            frames.append(Frame(receipt, (end - start) * 1000, label,
                                spec.timestamp_delta_ms(previous, label), counts))
            previous = label
    finally:
        # SDK 可能已 PrepareMeasure，失败和 Ctrl+C 同样需要解除武装。
        stopped = client.stop_scan()
        if stopped.get('stop_error') or stopped.get('stopped') is not True:
            raise spec.SpectrometerError(f'停扫失败 {stopped}')
    print('帧  取帧耗时(ms)  时间戳(tick)  帧间隔(ms)  未饱和均值(counts)  applied_settings')
    for i, frame in enumerate(frames, 1):
        usable = [v for v in frame.counts if v < 65000]
        mean = statistics.fmean(usable) if usable else None
        print(i, fmt(frame.elapsed_ms), frame.label if frame.label is not None else '—',
              fmt(frame.delta_ms), fmt(mean), json.dumps(frame.receipt), sep='  ')
    return frames


def integration_checks(groups):
    shortest, longest = min(groups), max(groups)
    span = longest - shortest
    checks = []
    for key, name in [('elapsed_ms', '墙钟取帧耗时'), ('delta_ms', '硬件帧间隔')]:
        short, long = (median(groups[ms], key) for ms in (shortest, longest))
        detail = f'积分 {shortest:g} → {longest:g} ms，{name}中位数 {fmt(short)} → {fmt(long)} ms'
        if short is None or long is None or span < 10:
            checks.append(('WARN', detail + '，缺少可比较的数据或积分跨度小于 10 ms'))
        elif abs(long - longest) <= 10 + 0.2 * longest and long - short >= 0.65 * span:
            checks.append(('PASS', detail))
        else:
            checks.append(('WARN', detail + '，未观察到接近设定值的增长'))

    # 跨组使用相同像素，避免长积分造成的削顶改变均值采样区域。
    all_frames = [f for frames in groups.values() for f in frames]
    common = [i for i, column in enumerate(zip(*(f.counts for f in all_frames))) if max(column) < 65000]
    if common:
        means = [statistics.median(statistics.fmean(f.counts[i] for i in common) for f in groups[ms])
                 for ms in sorted(groups)]
        rising = all(a < b for a, b in zip(means, means[1:]))
        checks.append(('PASS' if rising else 'WARN', f'共同未饱和像素 {len(common)} 个，组均值中位数 '
                       + ' → '.join(map(fmt, means))
                       + ('，单调递增' if rising else '，未单调递增。全暗时信号可能接近本底')))
    else:
        checks.append(('WARN', '缺少各积分组共同未饱和的像素，无法评估强度趋势'))
    return checks


def delay_check(baseline, delayed):
    gains = []
    for key in ('elapsed_ms', 'delta_ms'):
        before, after = median(baseline, key), median(delayed, key)
        gains.append(after - before if after is not None and before is not None else None)
    detail = f'软件触发加 500 ms 延迟后，墙钟耗时增加 {fmt(gains[0])} ms，硬件帧间隔增加 {fmt(gains[1])} ms'
    if all(v is not None and 400 <= v <= 600 for v in gains):
        return 'PASS', detail + '，观察到固件执行积分延迟的时序特征'
    if all(v is not None and abs(v) < 100 for v in gains):
        return 'WARN', detail + '，该模式下未观察到固件执行积分延迟'
    return 'WARN', detail + '，数据不足或两项测量无法确认延迟效果'


def verify(args):
    if args.mock:
        client = spec.MockSpectrometerClient()
        print('模拟模式。时钟、驱动回执与光谱均由 Mock 生成，本次结果仅用于验证检验流程。')
    else:
        exe = spec._DEFAULT_AVANTES_BRIDGE_EXE
        pong = subprocess.run([str(exe), '--ping'], capture_output=True, encoding='utf-8',
                              timeout=5, check=True)
        ping = json.loads(pong.stdout)
        print(f'桥接 --ping {ping}')
        if (spec.read_pe_machine(exe) != spec.PE_MACHINE_X86 or ping.get('arch') != 'x86'
                or ping.get('pong') is not True or ping.get('meas_config_bytes') != 41):
            raise spec.SpectrometerError('桥接的 x86 或 41 字节 ABI 校验失败')
        dll = spec.resolve_avantes_bridge_dll(args.dll or spec.SPECTROMETER_CONFIG.get_config().get('dll_path'))
        print(f'SDK DLL  {dll}')
        client = spec.SpectrometerSessionClient(exe_path=exe, dll_path=dll)

    print('请在积分对比期间保持照明和光路稳定。墙钟含桥接、轮询和传输耗时，时间戳间隔含重新武装间隔。')
    try:
        device = client.connect(args.serial)
        pixels = device['num_pixels']
        print(f"型号/设备名称（SDK）  {device.get('user_friendly_name') or '未提供'}  "
              f"序列号  {device['serial_number']}  像素  {pixels}")
        groups = {ms: acquire(client, ms, 0, 'software', pixels) for ms in args.integration_ms}
        checks = integration_checks(groups)
        baseline = acquire(client, 1.05, 0, 'software', pixels)
        delayed = acquire(client, 1.05, 500000, 'software', pixels)
        checks.append(delay_check(baseline, delayed))
        all_groups = [*groups.values(), baseline, delayed]
        if args.hardware_trigger:
            print('请提供重复外触发上升沿，每个延迟设置采集三帧，每帧等待触发最多 60 秒。')
            for us in (0, 10, 100):
                frames = acquire(client, 1.05, us, 'hardware', pixels)
                all_groups.append(frames)
                checks.append(('PASS', f'外触发延迟 {us} µs，SDK 接受配置且取得三帧。'
                               '测得耗时包含触发等待，微秒级物理延迟需用外部时基测量'))
        if any(f.label is None for group in all_groups for f in group):
            checks.append(('WARN', '部分帧缺少有效的硬件时间戳'))
    finally:
        if client.is_alive():
            client.disconnect()
        client.close()
    print('\n判定  检验结果')
    for level, detail in checks:
        print(f'{level}  {detail}')
    level = 'WARN' if any(level == 'WARN' for level, _ in checks) else 'PASS'
    print(f'最终结论 {level}（{"模拟流程" if args.mock else "真机采集"}）')
    return 0 if level == 'PASS' else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mock', action='store_true', help='使用模拟光谱仪')
    parser.add_argument('--dll', help='32 位 avaspec.dll 或其安装目录')
    parser.add_argument('--serial', help='目标设备序列号')
    parser.add_argument('--hardware-trigger', action='store_true', help='额外验证外触发，需要重复触发信号')
    parser.add_argument('--integration-ms', nargs='+', default=['1.05', '10', '100', '500'],
                        help='两组以上积分时间，单位 ms，以空格或逗号分隔')
    args = parser.parse_args()
    try:
        args.integration_ms = sorted({float(v) for arg in args.integration_ms for v in arg.split(',')})
        if len(args.integration_ms) < 2 or any(not math.isfinite(v) or not 0.002 <= v <= 6000000
                                               for v in args.integration_ms):
            raise ValueError
    except ValueError:
        parser.error('请提供至少两个不同的有限积分时间，范围 0.002 至 6000000 ms')
    try:
        return verify(args)
    except (spec.SpectrometerError, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        print(f'最终结论 FAIL（{"模拟流程" if args.mock else "真机检验"}）  {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
