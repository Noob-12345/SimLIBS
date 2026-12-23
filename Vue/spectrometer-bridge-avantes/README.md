# SimLIBS.AvantesBridge — Avantes AvaSpec x86 桥接进程

## 用途

Avantes AvaSpec 驱动（avaspec.dll / avaspecx64.dll）为 32 位 x86 DLL，
而 simLIBS 主程序运行在 64 位 Python 上，无法直接加载。本桥接进程为
纯 .NET Framework 4.x 编译的 **x86 32 位** EXE（零第三方依赖），
负责加载驱动并以 UTF-8 JSON 与 Python 端通信。

## SDK 触发语义映射（依据官方头文件）

三份独立头文件交叉验证（官方 avaspec.h 注释、两份 vendored 头文件）：

- m_Mode：0=SW_TRIGGER_MODE（软件内触发）、1=HW_TRIGGER_MODE（硬件外触发，外部触发时为 pin 6 上升沿）、2=SS_TRIGGER_MODE（单次扫描，仅 AS7010/Mini）；
- m_Source：0=EXTERNAL_TRIGGER（外部）、1=SYNC_TRIGGER（多台同步）；
- m_SourceType：0=EDGE_TRIGGER_SOURCE（边沿）、1=LEVEL_TRIGGER_SOURCE（电平）。

**关键结论：SDK 不表达上升/下降沿选择。** SourceType 只有 EDGE/LEVEL 两个值，默认边沿触发即上升沿。桥接对 trigger_edge=falling 显式返回错误（不支持），绝不静默忽略，也不再把 falling 错误映射成电平触发（旧实现的 bug）。

其他 ABI 事实（同样来自头文件）：
- AVS_PollScan 返回 int：0=未就绪，1=就绪，<0=错误码；
- AVS_StopMeasure 返回 int：0=成功，<0=通信错误码（桥接在 stop_scan / capture_dark / disconnect 中显式调用并回显 stop_error）；
- AVS_PrepareMeasure 返回 0=参数已生效，负值=设备/参数错误（桥接据此拒绝非法参数：integration_time 范围 [0.002, 6e6] ms、averages >= 1、delay_us 换算 ticks 后不超过 0xFFFFFFF（48 MHz FPGA ticks 约 5.59 s））。

## 构建

    powershell -ExecutionPolicy Bypass -File Vue\\spectrometer-bridge-avantes\\build.ps1

产物：Vue\\backend\\spectrometer_bridge\\SimLIBS.AvantesBridge.exe
（PE Machine = 0x014C，32 位）。构建脚本会校验 PE 架构并拒绝误产 64 位二进制。

## 命令行模式

- --ping：存活检查，输出 {"pong":true,"arch":"x86","meas_config_bytes":41}。
  meas_config_bytes 严格等于 41（AvaSpec DllStruct 采集配置，1 字节对齐）。
- --probe <dll_path>：**只读枚举**（兼容旧协议）：加载驱动 → AVS_Init →
  AVS_UpdateUSBDevices → AVS_GetList → AVS_Done，单行 JSON 输出设备列表。
  任何失败都会输出 {"devices":[],"error":...} 并以非零码退出，绝不挂起
  （6 秒看门狗强制退出）。

## 持久会话模式（实时采集）

    SimLIBS.AvantesBridge.exe --session <dll_path>

stdin/stdout 均为 UTF-8 **JSON Lines**（每行一个 JSON 对象），支持命令：

| 命令 | 参数 | 说明 |
| ---- | ---- | ---- |
| ping | — | 存活检查（同 --ping） |
| connect | serial_number? | AVS_Init + 枚举 + AVS_Activate + AVS_UseHighResAdc(true) + 读取波长轴 |
| start_scan | integration_time_ms, averages, trigger_mode, trigger_edge, delay_us | AVS_PrepareMeasure（41 字节配置）+ AVS_Measure（非阻塞） |
| poll_scan | — | AVS_PollScan + AVS_GetScopeData；未就绪返回 {"ready":false} |
| read_latest | — | 返回最近一次采集的 scope 缓存 {"ready":true,"source":"latest","intensities":[…]}；无缓存返回 {"ready":false} |
| set_trigger | trigger_source(external/internal), trigger_edge(rising/falling) | 切换触发源（采集间隙调用，不重启采集） |
| capture_dark | integration_time_ms, averages | 强制软件内触发单次采集，返回暗谱计数 {"dark":true,"intensities":[…]} |
| stop_scan | — | AVS_StopMeasure，随时可发（绝不阻塞） |
| disconnect | — | AVS_StopMeasure + AVS_Deactivate + AVS_Done |

设计要点：

- **非阻塞三命令模式**：start_scan 立即返回，Python 端轮询 poll_scan，
  需要停止时随时插入 stop_scan——旧版「start→阻塞读→stop」协议在硬件
  未连接时会死锁 stdin，已废弃。
- **触发源一致设置**：start_scan 同时设置 m_Trigger_Mode 与 m_Trigger_Source
  （软件触发：Mode=0/Source=internal；硬件触发：Mode=1/Source=external），
  避免硬件触发时采集不启动；采集间隙可用 set_trigger 切换。
- **缓存最近帧**：poll_scan 成功时缓存 scope 数据，read_latest 供实时浏览页
  立即展示最近已采到的光谱（无需等待新帧）。
- **16-bit 高分辨率 ADC**：connect 在 AVS_Activate 成功后立即调用 AVS_UseHighResAdc(handle, true)，启用 16-bit 全量程 ADC（0..65,535 counts，与 AvaSoft 8 一致，替代旧 14-bit 0..16,383.75）；DLL 未导出该符号或返回负值时优雅降级为 14-bit，并在响应中回传 high_res_adc / high_res_adc_error 供上层判定饱和阈值。
- 每个响应带 id（请求 id 原样回显）与 ok 标志，失败时 ok:false +
  error 中文描述。
- 进程不主动退出；stdin EOF（Python 关闭管道）即结束，
  DLL 由操作系统在进程退出时原子回收（不在会话内 FreeLibrary，
  避免驱动后台线程死锁）。

## Python 端

simlibs_ui/experiment_spectrometer.py 中的 AvantesSessionClient 以
subprocess.Popen 拉起本进程并维护会话；SpectrometerManager 在其之上
提供暗谱采集、单次/连续/LIBS/时序采集、扣暗背景、饱和判定与 SSE 广播。
无硬件时可注入 Mock 客户端（MockSpectrometerClient）做全流程回归。
