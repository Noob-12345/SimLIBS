# SimLIBS.AvantesBridge — Avantes AvaSpec x86 桥接进程

## 用途

Avantes AvaSpec 驱动（avaspec.dll / avaspecx64.dll）为 32 位 x86 DLL，
而 simLIBS 主程序运行在 64 位 Python 上，无法直接加载。本桥接进程为
纯 .NET Framework 4.x 编译的 **x86 32 位** EXE（零第三方依赖），
负责加载驱动并以 UTF-8 JSON 与 Python 端通信。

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
| connect | serial_number? | AVS_Init + 枚举 + AVS_Activate + 读取波长轴 |
| start_scan | integration_time_ms, averages, trigger_mode, trigger_edge, delay_us | AVS_PrepareMeasure（41 字节配置）+ AVS_Measure（非阻塞） |
| poll_scan | — | AVS_PollScan + AVS_GetScopeData；未就绪返回 {"ready":false} |
| stop_scan | — | AVS_StopMeasure，随时可发（绝不阻塞） |
| disconnect | — | AVS_StopMeasure + AVS_Deactivate + AVS_Done |

设计要点：

- **非阻塞三命令模式**：start_scan 立即返回，Python 端轮询 poll_scan，
  需要停止时随时插入 stop_scan——旧版「start→阻塞读→stop」协议在硬件
  未连接时会死锁 stdin，已废弃。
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
