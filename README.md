# SimLIBS — Windows 桌面 LIBS 光谱浏览与模拟工作台

<p align="center">
  <a href="https://github.com/Noob-12345/SimLIBS/releases/tag/Beta">
    <img src="https://img.shields.io/badge/Release-Beta-2563eb?style=flat-square" alt="Release Beta" />
  </a>
  <img src="https://img.shields.io/badge/Platform-Windows%20x64-0ea5e9?style=flat-square" alt="Platform Windows x64" />
  <img src="https://img.shields.io/badge/Desktop-Tauri%202%20%2B%20Vue%203%20%2B%20Rust-10b981?style=flat-square" alt="Tauri 2 + Vue 3 + Rust" />
  <img src="https://img.shields.io/badge/Engine-Python%203.11%20(simLIBS)-f59e0b?style=flat-square" alt="Python 3.11 Engine" />
  <a href="simLIBS-2.0.3/LICENSE.md">
    <img src="https://img.shields.io/badge/License-MIT-64748b?style=flat-square" alt="License MIT" />
  </a>
</p>

**SimLIBS** 是一款基于 **Tauri 2 (Rust) + Vue 3 (TypeScript) + Python** 构建的 Windows 原生桌面应用程序，面向激光诱导击穿光谱（LIBS）实验分析、光谱数据整理与等离子体光谱模拟研究。

软件将**实测光谱浏览、预处理、多格式无损转化、参考谱线对照**与**离线 LTE / NIST / 自吸收与 Stark 展宽光谱模拟**整合在统一工作台中，开箱即用，无需手动启动命令行服务或配置浏览器地址。

> **立即体验**：前往 [GitHub Releases (`Beta`)](https://github.com/Noob-12345/SimLIBS/releases/tag/Beta) 下载 **`SimLIBS-Setup.exe`**，安装后双击启动即可自动完成 Python 后端托管环境准备。

---

## 核心功能亮点

### 1. 实测光谱浏览与分屏对比
- **多格式原生导入**：支持 `CSV`、`XLSX`、Andor `SIF`（含多帧 / ROI / 轨道）以及 Avantes `RAW8`（`.raw8` / `.raw` / `.roh` / `.trm` 等），不静默扣暗、平均、裁零或归一化。
- **AvaSoft 8 自适应解析**：自动识别 AvaSoft 8 导出表格的 6 行元数据表头、数据起始行、X 轴列及轴单位（`nm` / `pixel`），避免表头文本触发数值报错。
- **多文件 / 多曲线交互**：支持一次导入多个光谱文件叠加显示，独立切换文件/曲线显隐；Canvas 保峰渲染 + 10 px 局部峰吸附读数；多谱/多列可见时，光标悬停读数旁实时显示当前位置所有可见曲线的 **强度范围（`min – max`）**。
- **光谱区分屏对比**：支持 **向下 / 向左 / 向右分屏**，主副两屏各自独立切换文件/曲线与缩放平移，并可一键开启 **「联动波长轴」** 或交换主副屏。
- **全局概览与波长分区条**：主图与概览联动，支持滚轮缩放、左键框选、中键 / `Shift` 平移、`←/→` 逐节点读取、`Home` 恢复全谱，以及按极紫外 / 深紫外 / 紫外 / 可见光 / 红外直观标注的概览波段条。

### 2. 光谱预处理流水线（`BG` / `EC` / `PF` / `DC`）
- **四步独立可控**：
  - **`BG` 去背景**：交替削峰多项式基线估计（可调阶数、最大迭代次数与面积变化阈值 $\varepsilon$）；
  - **`EC` 效率校正**：导入波长–效率标定文件（CSV / XLSX），按 $I_{\text{true}} = I_{\text{meas}} / \eta(\lambda)$ 校正；
  - **`PF` 小波寻峰**：连续小波脊线寻峰（支持 `mexh` / `morl` / `gaus1` / `gaus2`，尺度/邻域/窗口按样本点解释）；
  - **`DC` 漂移校正**：基于谱线库多项式漂移校准，输出匹配诊断与校正后波长轴。
- **防误触交互**：同会话首次启用任一步骤自动展开对应分色参数卡并要求确认后执行；已生效阶段调整参数后通过显式 **「保存并应用」**（附撤销修改）重新计算，参数卡片副标题实时同步当前生效参数。

### 3. 谱线位置参考（本地库 & NIST 在线库）
- **双库来源**：内置 62 份元素离线谱线库（`Linedatabase/`），同时支持在线查询 **NIST Handbook Persistent Lines**（I / II 态）及导入用户自定义参考 CSV。
- **便捷元素检索**：NIST 面板提供元素周期表点选，并在周期表下方提供 **搜索添加** 输入框。
- **高区分度防撞色**：为已加载参考元素动态分配独立色相（彻底避免 `Al` / `Mn` 等元素撞色），同元素不同电离态保持清晰区分；画布虚线、图例与侧栏色块严格一致。
- **紧凑来源查阅**：所有 NIST 物种来源收拢至统一的 **「谱线来源」** 折叠项；悬停画布虚线即可浮层查阅原行号、`Aki`、能级、组态与 `Term / J / g` 原始字段。

### 4. 无损文件转化与 AvaSoft 8 合并导出
- **四格式批量互转**：支持将已打开的测量光谱批量无损转化为 `CSV`、`XLSX`、`RAW8`、`SIF`。
- **AvaSoft 8 标准格式 & 零冗余文件**：CSV / XLSX 输出对齐 AvaSoft 8 固定 6 行表头（`Filename-->`、`Mode/Unit-->`、`Int.time[ms]-->`、`NrOfAverages-->`、`Smoothing-->`、`Wavelength [nm]` / `Pixel`），支持超过 26 列导出，用户输出目录不再生成多余的 `.metadata.json` 或元数据副表。
- **多文件按列合并**：支持将多个同轴/同单位光谱文件按列合并为单个 `*-merged.csv` / `*-merged.xlsx`（单位或波长轴不一致时明确报错，不插值、不截断）。
- **一键定位产物**：转化完成后点击路径或按钮即可直接打开 Windows 资源管理器定位输出目录。

### 5. LIBS 等离子体光谱模拟工作台
| 模块 | 核心能力 |
| --- | --- |
| **单次模拟** | 精确设定电子温度 $T_e$（eV）、电子密度 $N_e$（$\text{cm}^{-3}$）、分辨率 $R$、波长窗口与元素配比；支持 `local`（离线 LTE/Saha）、`client`（NIST 跃迁 + 本地展宽）、`server`（NIST 在线服务）三模式 |
| **批量模拟** | 固定配比、带种子随机采样或 CSV 模板批量生成光谱与训练数据集（最高 5,000 样本） |
| **参数扫描** | 沿 $T_e$ / $N_e$ / $R$ 轴生成多帧扫描光谱，支持时间轴回放、逐帧检查与 GIF/数据导出 |
| **高级模拟** | 独立开关控制 **Stark 展宽**（内置 `stark_broadening.json` 60 元素 / 172 物种 → 在线 STARK-B → NIST + DK1980 半经验公式级联）、**逐线自吸收**（有限能级 LTE slab）、**仪器高斯展宽**与参数化基体效应；提供分元素与三谱对照视图及缺失系数补数闭环 |
| **任务记录** | 真实任务持久化历史、SSE 实时进度、安全取消、结果重开与合法批量续跑 |

### 6. 原生桌面体验与进程隔离
- **主题与缩放**：支持日间 / 夜间 / 跟随系统（同步 Windows 原生标题栏）与 5 种主题配色；支持 `Ctrl + + / - / 0` 在 `80%–150%` 间原生缩放全局界面并即时持久化。
- **双栏独立滚动**：宽屏下左参数栏与右图谱区独立原生滚动，闲置约 1.2 s 自动隐去细滚动条滑块且保持槽位零抖动。
- **退出零残留**：后端仅监听本机回环 `127.0.0.1` 随机端口并使用 32 字节随机令牌鉴权；关闭程序时先发起协作 `/api/shutdown`，随后由 Windows **Job Object**（`TerminateJobObject`）彻底终止 Python 后端与全部计算子进程树，不留僵尸后台进程。

---

## 快速开始

### 方式 A：新电脑直接安装（推荐）

1. 前往 [GitHub Releases (`Beta`)](https://github.com/Noob-12345/SimLIBS/releases/tag/Beta) 下载 **`SimLIBS-Setup.exe`**。
2. 双击安装（简体中文向导，默认安装到当前 Windows 用户目录，无需管理员权限；安装包内已包含主程序与完整只读 `backend/` 资源）。
3. 通过桌面或开始菜单快捷方式启动 **SimLIBS**。
4. **首次启动自动准备 Python 后端**（需联网，首次约需数分钟）：
   - 程序会自动检测可用环境，若缺失则在 `%LOCALAPPDATA%\com.simlibs.desktop\runtime\simlibs-env\` 下创建独立托管 Python 3.11 环境（按 `conda` → `winget` → 界面手动选择 `python.exe` 三级回退），并自动安装 `backend/requirements.txt` 中的 9 个钉死版本科学计算依赖；
   - 若本机已有配置好的 Python / conda 环境，也可直接在应用 **「设置」** 页或通过环境变量 `SIMLIBS_UI_PYTHON` 指定（显式指定的解释器不会被自动改动）。

> **提示**：安装包目前未配置代码签名，Windows SmartScreen 弹窗时请核对 `SHA256SUMS.txt` 后点击「更多信息 → 仍要运行」。详细排错与离线配置方法请参阅 **[Vue/INSTALL.md](Vue/INSTALL.md)**。

### 方式 B：便携版免安装

克隆或下载仓库后，直接使用 `Vue/dist-desktop/` 目录下的 `SimLIBS.exe`（必须与同级完整的 `backend/` 文件夹放在一起，不能单独拷贝 `SimLIBS.exe` 运行）。

### 方式 C：开发者从源码运行与构建

环境要求：Windows 10/11 x64、Node.js & npm、Rust (`cargo` / `rustc`) + MSVC 生成工具、Python 3.11。

```powershell
# 1. 进入桌面应用目录并安装前端依赖
cd Vue
npm ci

# 2. 启动桌面开发模式（前端热更新 + Tauri 原生窗口）
npm run desktop:dev

# 3. 正式构建 Windows x64 EXE 与 NSIS 安装包（输出收集至 Vue/dist-desktop/）
npm run desktop:build
```

---

## 系统架构

```mermaid
flowchart LR
    subgraph Desktop["SimLIBS Windows 桌面应用 (Tauri 2)"]
        UI["Vue 3 + TypeScript 前端\n光谱浏览 / 预处理 / 分屏 / 四类模拟"]
        Shell["Rust 原生外壳 (src-tauri)\n窄权限命令 · 原生缩放 · 环境引导 · Job Object 进程树管理"]
        UI <-->|"Tauri IPC / 原生文件对话框"| Shell
    end

    subgraph Backend["受控本机 Python 后端 (127.0.0.1 随机端口 + Session Token)"]
        API["HTTP + SSE 服务\nbackend/web/server.py"]
        Core["simlibs_ui 核心模块\n多格式解析 · AvaSoft 转化 · 预处理 · 任务调度"]
        Engine["simLIBS 2.0.3 物理引擎\nLTE/Saha · Stark 级联 · 逐线自吸收"]
        Data["只读科学数据资源\n62 元素谱线库 · stark_broadening.json · paper_atomic_data.json"]
        API --> Core --> Engine --> Data
    end

    Shell -->|"拉起 / 鉴权 / 退出强清"| API
    UI <-->|"Localhost API & SSE"| API
```

---

## 仓库目录结构

```text
SimLIBS/
├── README.md                              # 项目总览与展示说明（本文件）
├── Vue/                                   # SimLIBS 正式桌面应用（Tauri 2 + Vue 3 + Python 后端）
│   ├── INSTALL.md                         # 完整安装、托管环境引导与排错指南
│   ├── README.md                          # 桌面端详细技术与交互说明
│   ├── PROJECT_FUNCTIONS_AND_PRINCIPLES.md# 物理模型、功能原理与数据边界文档
│   ├── src/                               # Vue 3 + TypeScript 前端页面、组件与状态逻辑
│   ├── src-tauri/                         # Tauri 2 Rust 原生外壳、权限清单与进程生命周期
│   ├── backend/                           # 随包分发的 Python HTTP 后端、单测与只读数据快照
│   ├── scripts/                           # 桌面产物收集与 SHA-256 清单生成脚本
│   └── dist-desktop/                      # 最新正式交付产物（SimLIBS.exe / SimLIBS-Setup.exe / SHA256SUMS.txt）
├── simLIBS-2.0.3/                         # 核心 Python LIBS 模拟库源码与物理验证文档
│   ├── README.md                          # Python 库调用说明
│   ├── SELF_ABSORPTION_REPORT.md          # 有限能级自吸收模型验证报告
│   └── STARK_DATA_COVERAGE.md             # Stark 展宽数据覆盖统计
└── Linedatabase/                          # 62 种元素离线谱线数据 CSV 与原子元数据
```

---

## 科学边界与致谢

- **科学使用边界**：
  - 光谱浏览中的参考谱线仅表示理论/文献**谱线位置**，不构成自动元素定性鉴定结论；
  - 高级模拟中的参数化基体响应仍需结合实验标准样品标定；
  - `server`（NIST 在线网页服务）模式依赖本机 Google Chrome；`local` 离线模式、光谱浏览与文件转化可完全离线使用。
- **开源与数据致谢**：
  - 光谱模拟核心基于 **[Marcin Kastek](https://github.com/MKastek)** 创建的开源项目 **[MKastek/simLIBS](https://github.com/MKastek/simLIBS)**（MIT License，DOI: [10.5281/zenodo.7260706](https://doi.org/10.5281/zenodo.7260706)）二次开发与扩展，感谢原作者及其导师 **Paweł Gąsior**（Institute of Plasma Physics and Laser Microfusion, IPPLM）的开源贡献；
  - 原子光谱数据与展宽参数参考 **[NIST Atomic Spectra Database / LIBS](https://physics.nist.gov/PhysRefData/ASD/LIBS/libs-form.html)** 与 **[STARK-B](https://stark-b.obspm.fr/)**；
  - 仪器二进制格式解析参考 `sif_parser`（BSD-3-Clause）与 `avaread`（MIT）公开格式规范。

---

## 鸣谢名单

衷心感谢在项目构想、基础源码、实验数据验证、功能反馈与持续改进过程中给予指导、支持与帮助的各位老师、同学与开源作者：

- **李嘉铭老师**
- **Marcin Kastek**（以及导师 **Paweł Gąsior**，IPPLM）— 光谱模拟原始仓库 **[MKastek/simLIBS](https://github.com/MKastek/simLIBS)** 原作者
- **梁杏围师姐**
- **彭军师兄**
- **华师激光光谱小组的全体成员**
