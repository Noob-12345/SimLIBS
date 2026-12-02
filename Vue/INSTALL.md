# SimLIBS 安装与运行指南（Windows 桌面版）

本指南面向 **SimLIBS Vue 3 + Tauri 2 (Rust) Windows x64 桌面版**（版本 `0.1.0`，应用标识符 `com.simlibs.desktop`），说明安装程序清单、两种使用方式、首次启动的 Python 托管环境自动引导机制、运行期数据路径、常见排错与从源码构建方法。

相关文档：[项目说明 README.md](README.md) · [后端架构说明 backend/README.md](backend/README.md) · [依赖清单 backend/requirements.txt](backend/requirements.txt) · [交付目录 dist-desktop/](dist-desktop/)

---

## 1. 系统要求

- **操作系统**：Windows 10 / 11（64 位，x64）。
- **系统组件**：Microsoft Edge **WebView2 Runtime**（Windows 11 及多数已更新的 Windows 10 已内置）。
- **Python 环境**：安装包**不内置 Python 运行时**；首次启动时程序会自动检测或引导创建独立的 Python 3.11 托管环境（需要联网），也可直接指向本机已有环境（详见第 4 节）。
- **可选组件**：仅在使用 `server`（NIST 官方网页服务）模式时，需要联网及本机已安装 Google Chrome（由 `selenium` + `webdriver-manager` 调用匹配驱动）；`local` 离线模式无需联网或 Chrome，`client` 与高级客户端模式需联网但无需 Chrome。

---

## 2. `SimLIBS-Setup.exe` 到底安装了什么？

以下清单严格对应当前打包配置 [src-tauri/tauri.conf.json](src-tauri/tauri.conf.json) 与托管环境逻辑（`src-tauri/src/env.rs`、`src-tauri/src/backend.rs`）：

### 2.1 安装器本身

- **打包格式**：NSIS 安装程序（仅构建 `nsis` 目标，不生成 MSI）。
- **安装范围与语言**：`installMode: "currentUser"`（仅安装到当前 Windows 用户目录，无需管理员权限），向导界面语言为简体中文（`SimpChinese`）。
- **写入项**：安装主程序、只读 `backend/` 资源、快捷方式及当前用户卸载项。
- **代码签名**：当前构建**未配置代码签名**。
- **WebView2 策略**：沿用 Tauri 默认的 WebView2 Runtime 检测与引导策略；若目标系统缺失 WebView2 Runtime，安装向导可能需要联网获取。

### 2.2 桌面主程序

- **`SimLIBS.exe`**：Windows x64 原生桌面可执行文件，内嵌静态编译后的 Vue 3 前端界面（`dist/`）。
- 正式运行时双击即用，无需浏览器网址，也不启动开发阶段使用的 `http://localhost:1420` Vite 服务。默认窗口 `1360×860`，最小 `960×640`。

### 2.3 只读资源目录 `backend/`

安装目录（及便携版同级目录）下会随程序附带只读的 `backend/` 目录，内容按白名单打包，逐项如下：

| 目录 / 文件 | 用途说明 |
| --- | --- |
| `backend/simlibs_ui/*.py` | 核心业务逻辑、离线 LTE/Saha 引擎、任务管理、高级模拟、光谱浏览/预处理与格式解析模块 |
| `backend/web/server.py`<br>`backend/web/backend_api.py`<br>`backend/web/real_backend.py`<br>`backend/web/sampling.py` | 本机 HTTP API 后端（仅绑定 `127.0.0.1` 随机端口）。**`mock_backend.py` 明确排除在打包清单之外**，生产环境不包含模拟/示意回退 |
| `backend/source/simLIBS/*.py`<br>`backend/source/simLIBS/py.typed`<br>`backend/source/LICENSE*` | 内置核心模拟模块（含自吸收、Stark 解析与半经验模块）、类型标记及开源许可证（`LICENSE.md`） |
| `backend/source/simLIBS/data/*.json` | 只读科学数据快照：`stark_broadening.json`（内置 STARK-B 数据快照）与 `paper_atomic_data.json` |
| `backend/Linedatabase/*.csv`<br>`backend/Linedatabase/*.json`<br>`backend/Linedatabase/*.md` | 62 份元素离线谱线 CSV、`simlibs-atomic-metadata.json` 与 `Readme.md` |
| `backend/requirements.txt` | 钉死版本的 Python 后端依赖清单，供首次启动自动引导安装 |
| `backend/README.md` | 后端数据与边界说明 |

### 2.4 明确**不打包**的内容

- **不包含 Python 运行时**（未内嵌 `python.exe` 或预装第三方科学计算库）。
- **不包含 Chrome / Chromium 浏览器或浏览器驱动**。
- **不包含测试脚本、缓存文件、开发期 `mock_backend.py` 或历史输出目录**。

---

## 3. 两种使用方式

交付产物位于 [dist-desktop/](dist-desktop/) 根目录，提供**安装版**与**便携版**两种使用方式，功能完全一致：

### 方式 A：使用 `SimLIBS-Setup.exe` 安装版

1. 双击 `dist-desktop/SimLIBS-Setup.exe`。
2. 按简体中文 NSIS 安装向导完成安装（默认安装到当前 Windows 用户，不修改系统级目录）。
3. 通过桌面 / 开始菜单快捷方式启动 **SimLIBS**。
4. 如需卸载，可在 Windows“设置 → 应用”中直接卸载（用户数据目录 `%LOCALAPPDATA%\com.simlibs.desktop\` 视需要手动清理）。

### 方式 B：使用 `dist-desktop/` 便携版（免安装）

1. 将 `dist-desktop/` 中的 `SimLIBS.exe` 与同级 **`backend/` 文件夹**保持在同一目录中（如需快捷启动也可一并保留 `启动 SimLIBS.cmd`）。
2. 双击 `SimLIBS.exe` 或 `启动 SimLIBS.cmd` 即可运行。
3. **重要**：便携版 `SimLIBS.exe` **必须与同级完整的 `backend/` 目录一起复制和分发**。程序启动时从同级资源目录解析 `backend/web/server.py` 与谱线/数据文件，单独拷贝 `SimLIBS.exe` 会报缺少 `backend` 资源。

> 同目录中的 [使用说明.txt](dist-desktop/使用说明.txt)、[SHA256SUMS.txt](dist-desktop/SHA256SUMS.txt) 与 [artifact-manifest.json](dist-desktop/artifact-manifest.json) 记录了交付文件清单、字节数与 SHA-256 校验值。

---

## 4. 首次启动：Python 托管环境自动引导机制

启动 `SimLIBS.exe` 时，桌面外壳会自动启动并管理本程序专属（owned）的 Python 后端服务，无需手工运行命令行。

### 4.1 解释器查找优先级

程序启动后端时按以下严格顺序解析 Python 解释器（详见 `src-tauri/src/backend.rs`）：

1. **设置页显式配置**：用户在应用“设置”页指定的 `python.exe` 路径（更改并保存时触发受控重启；存在运行中任务时会拒绝重启以保护任务）。
2. **环境变量 `SIMLIBS_UI_PYTHON`**：若进程环境中显式设置了非空的 `SIMLIBS_UI_PYTHON`，优先采用。
3. **上次成功记录**：读取 `%LOCALAPPDATA%\com.simlibs.desktop\owned-python.json` 中保存的解释器路径。
   - 若其中保存的是托管环境路径且该文件已不存在（例如用户手动清理了 `runtime/`），程序不会死报错，而是将其视为过期记录并重新进入默认候选与自动引导流程。
4. **应用托管环境**：`%LOCALAPPDATA%\com.simlibs.desktop\runtime\simlibs-env\python.exe`。
5. **默认候选路径**：依次检查 `E:/Anaconda/envs/simLIBS/python.exe`、`D:/Anaconda3/envs/simLIBS/python.exe`，最后回退到 `PATH` 中的 `python`。

> **保护原则**：**用户显式指定的解释器**（设置页、`SIMLIBS_UI_PYTHON` 或已保存的非托管路径）**永不被自动引导流程修改或安装依赖**；若其缺少依赖，程序会直接报出明确诊断信息，由用户自行维护。

### 4.2 自动引导三级回退流程

当默认候选链路未找到可用的 Python 3.11 及完整后端依赖（返回 `PYTHON_ENV_MISSING`）时，前端会自动触发独立托管环境引导（在 `%LOCALAPPDATA%\com.simlibs.desktop\runtime\simlibs-env` 中干净重建，不影响系统全局 Python）：

1. **第一级 · 优先使用本机 `conda`**
   - 自动检索 `where conda` 以及 `%USERPROFILE%`、`%ProgramData%`、`C:\`、`D:\`、`E:\` 下的 `Anaconda3` / `anaconda3` / `Miniconda3` / `miniconda3` / `Anaconda` / `Miniconda` 中的 `Scripts\conda.exe`。
   - 执行 `conda create --quiet --yes -p <托管目录> python=3.11`（超时上限 600 秒）；如环境缺少 `pip`，自动执行 `conda install --quiet --yes -p <托管目录> pip`（超时上限 300 秒）。
2. **第二级 · 回退使用 `winget` 安装 Python 3.11 + `venv`**
   - 若本机无可用 `conda`，检索 `%LOCALAPPDATA%\Microsoft\WindowsApps\winget.exe` 或 `where winget`。
   - 执行 `winget install --exact --id Python.Python.3.11 --scope user --accept-package-agreements --accept-source-agreements --disable-interactivity`（超时上限 900 秒，需联网）。
   - 定位已安装的 `python.exe`（`%LOCALAPPDATA%\Programs\Python\Python311\python.exe` 等或 `py -3.11`），使用 `python -m venv <托管目录>` 创建隔离虚拟环境（超时上限 300 秒）。
3. **第三级 · 界面手动选择 `python.exe` + `venv`**
   - 若本机既无 `conda` 也无 `winget`（或 `winget` 安装后未定位到解释器），界面进入等待状态，提示用户手动安装 Python（推荐 3.11）并在程序界面中选择 `python.exe`。
   - 程序随后以所选解释器为基础执行 `python -m venv <托管目录>` 创建托管虚拟环境，不修改原解释器。

### 4.3 依赖安装与 9 模块导入探测

托管环境创建完成后，引导程序会：

1. 执行 `python -m pip install --disable-pip-version-check --no-input -r <资源目录>/backend/requirements.txt`（超时上限 1200 秒，需联网，首次通常耗时数分钟）。
   当前 [backend/requirements.txt](backend/requirements.txt) 钉死的 9 个已验证版本依赖为：
   - `numpy==2.4.6`
   - `pandas==3.0.5`
   - `scipy==1.17.1`
   - `matplotlib==3.11.1`
   - `Pillow==12.3.0`
   - `requests==2.34.2`
   - `beautifulsoup4==4.15.0`
   - `selenium==4.49.0`
   - `webdriver-manager==4.1.2`
2. 执行 9 模块导入探测（超时上限 12 秒）：
   ```text
   python -B -c "import numpy,pandas,scipy,matplotlib,PIL,requests,bs4,selenium,webdriver_manager"
   ```
   全部通过后才标记托管环境就绪并拉起本机后端。

### 4.4 进程隔离与安全边界

- 后端仅监听本机回环地址 `127.0.0.1` 的系统分配随机端口，并使用每次启动生成的 32 字节随机 `SIMLIBS_SESSION_TOKEN` 鉴权。
- 桌面壳通过 Windows **Job Object** 托管 owned 后端进程树；关闭窗口时先发起 `/api/shutdown` 协作关闭（最多等待 5 秒），再释放 Job Object 清理本应用所属子进程，不按 `python.exe` 或 `chrome.exe` 进程名误杀其他应用。

---

## 5. 运行期数据、日志与默认输出路径

安装目录与便携版目录中的 `backend/` 均为**只读资源**；所有运行期可变文件均写入当前用户的 Tauri `app_local_data_dir`，在 Windows 上默认对应：

```text
%LOCALAPPDATA%\com.simlibs.desktop\
```

常见子目录与文件如下：

| 路径（相对于 `%LOCALAPPDATA%\com.simlibs.desktop\`） | 说明 |
| --- | --- |
| `runtime\simlibs-env\python.exe` | 自动引导创建的独立 Python 托管环境 |
| `bootstrap.log` | Python 自动引导（conda / winget / venv / pip）的详细过程日志 |
| `backend.log` | 每次启动 owned Python 后端的标准输出与错误日志（覆盖写入最近一次启动日志） |
| `owned-python.json` | 上次成功启动后持久化的 Python 解释器路径 |
| `outputs\` | 正式 release 版的默认任务输出目录（可在“设置”页修改新任务的默认输出目录；开发模式 `debug_assertions` 默认写入 `Vue/outputs/`） |
| `cache\stark-v1\` | 高级模拟 STARK-B / NIST 身份与原子输入用户级缓存 |
| `ready-<16位token前缀>.json` | 后端启动握手临时文件，应用退出时自动清理 |

---

## 6. 常见问题与排错

### Q1：无网、内网或代理受限环境下首次启动引导失败怎么办？

首次自动引导需要联网下载 Python 3.11（如经由 conda / winget）与 `pip` 依赖包。若目标环境无法直连公网：

1. 在可联网环境或通过内网源预先准备一个 Python 3.11 环境（conda 或 venv 均可），并按 [backend/requirements.txt](backend/requirements.txt) 安装全部 9 个依赖。
2. 通过环境变量 `SIMLIBS_UI_PYTHON` 或在应用“设置”页中直接选择该环境的 `python.exe`。
3. 显式指定解释器会绕过自动引导流程，且程序不会对其执行 `pip` 修改。

### Q2：如何手动指定本机已有的 Python 或 conda 环境？

有两种方式（优先级：设置页 > `SIMLIBS_UI_PYTHON` > 自动托管）：

- **图形界面**：打开应用“设置”页，填写或选择已有 `python.exe` 路径（例如 `D:\Anaconda3\envs\simLIBS\python.exe`）并保存；确保当前没有运行中的模拟任务。
- **环境变量**（适合脚本启动或单次指定）：
  ```powershell
  $env:SIMLIBS_UI_PYTHON = 'D:\Anaconda3\envs\simLIBS\python.exe'
  & 'D:\LIBS\SimLIBS\Vue\dist-desktop\SimLIBS.exe'
  ```
- 如果所选环境缺少某个包，界面会给出明确缺失模块及对应的 pip 包名（如 `bs4` 对应 `beautifulsoup4`、`PIL` 对应 `Pillow`），在该环境中手动补齐即可。

### Q3：`server`（NIST 官方服务）模式报错或无法抓取？

- `server` 模式通过 `selenium` 与 `webdriver-manager` 调用本机 **Google Chrome** 访问 NIST LIBS 官方服务，要求：
  1. 本机已安装 Google Chrome；
  2. 网络可访问 NIST 服务及 ChromeDriver 下载源（或驱动缓存已存在）。
- 若仅需离线模拟，可使用 `local` 模式；若需联网获取 NIST 谱线并由本地引擎展宽，可使用不需要 Chrome 的 `client` 模式或高级模拟客户端模式。

### Q4：Windows SmartScreen 或杀毒软件提示“未知发布者”？

当前桌面构建**未配置代码签名**，首次双击 `SimLIBS-Setup.exe` 或 `SimLIBS.exe` 时可能触发 Windows SmartScreen 提示。请先对照 [dist-desktop/SHA256SUMS.txt](dist-desktop/SHA256SUMS.txt) 校验文件哈希，确认无误后在提示框点击“更多信息 → 仍要运行”。

### Q5：提示缺少 WebView2 Runtime 或白屏？

- 使用 `SimLIBS-Setup.exe` 安装时，若系统缺少 WebView2 Runtime，请保持网络畅通以完成 Tauri 默认引导；
- 若在离线机器或便携版中缺失 WebView2 Runtime，可从微软官网下载安装 **Microsoft Edge WebView2 Evergreen Standalone Installer (x64)** 后重新启动 `SimLIBS.exe`。

### Q6：启动提示“缺少 backend 资源”或后端启动失败如何排查？

1. 便携版请核对 `SimLIBS.exe` 同级目录是否存在完整的 `backend/`（至少包含 `backend/web/server.py`、`backend/requirements.txt` 等）。
2. 自动引导阶段失败请查看 `%LOCALAPPDATA%\com.simlibs.desktop\bootstrap.log`。
3. 后端启动或依赖导入失败请查看 `%LOCALAPPDATA%\com.simlibs.desktop\backend.log`。
4. 若托管环境因断网等原因损坏，可关闭软件后删除 `%LOCALAPPDATA%\com.simlibs.desktop\runtime\simlibs-env\` 再重新启动触发自动重建（或直接在界面重新引导）。

---

## 7. 开发者从源码构建说明

所有前端与 Tauri 命令均在项目根目录 `D:\LIBS\SimLIBS\Vue` 下执行。

### 7.1 开发环境前置条件

- Windows x64、系统 WebView2 Runtime；
- Node.js 与 npm；
- Rust 工具链（`cargo` / `rustc`，位于 `%USERPROFILE%\.cargo\bin`）及 Visual Studio C++ 生成工具（MSVC）；
- Python 3.11（用于本地调试运行后端，或由启动引导自动创建）。

### 7.2 安装前端依赖

若本机尚未安装 `node_modules/`，请使用 `npm ci` 以严格保留 `package-lock.json`：

```powershell
Set-Location -LiteralPath 'D:\LIBS\SimLIBS\Vue'
npm ci
```

### 7.3 桌面开发模式（热更新）

```powershell
Set-Location -LiteralPath 'D:\LIBS\SimLIBS\Vue'
$env:Path = (Join-Path $env:USERPROFILE '.cargo\bin') + ';' + $env:Path
npm run desktop:dev
```

- 该命令会自动执行 `npm run dev`（Vite 监听 `http://localhost:1420`）并打开 Tauri 原生开发窗口；
- 仅用于开发期调试，正式 EXE 不依赖 Vite 开发服务器。

### 7.4 仅构建前端静态产物与类型检查

```powershell
Set-Location -LiteralPath 'D:\LIBS\SimLIBS\Vue'
npm run build
```

执行 `vue-tsc --noEmit && vite build`，输出静态文件至 `dist/`。

### 7.5 正式桌面版打包与产物收集

```powershell
Set-Location -LiteralPath 'D:\LIBS\SimLIBS\Vue'
$env:Path = (Join-Path $env:USERPROFILE '.cargo\bin') + ';' + $env:Path
npm run desktop:build
```

该命令依次执行 `tauri build --bundles nsis` 与 `node scripts/collect-desktop.mjs`：

1. 编译 release 可执行文件 `src-tauri/target/release/simlibs-vue.exe`；
2. 生成简体中文 NSIS 安装包 `src-tauri/target/release/bundle/nsis/SimLIBS_0.1.0_x64-setup.exe`；
3. 将 `SimLIBS.exe`、`SimLIBS-Setup.exe`、白名单 `backend/` 资源、`使用说明.txt`、`启动 SimLIBS.cmd`、`SHA256SUMS.txt` 与 `artifact-manifest.json` **直接更新到 `dist-desktop/` 根目录**（不新建版本子目录）。
4. 收集脚本在覆盖前会检测是否存在运行中的 `SimLIBS.exe` / `simlibs-vue.exe`；如发现运行中实例，会直接中止收集以保护用户进程，请手动退出程序后再运行 `npm run desktop:collect`。

---

## 8. 已知限制与验证边界

- **安装向导未做实机验收**：生成者未在本机实际执行 `SimLIBS-Setup.exe` 安装、卸载或无 WebView2 机器的在线引导过程；如实保留此验证边界。
- **未配置代码签名**：`SimLIBS.exe` 与 `SimLIBS-Setup.exe` 均未签名。
- **运行环境未打包**：Python 运行时与 Chrome 不随包分发，首次在新机上使用需要联网完成托管环境引导或手动提供满足 `backend/requirements.txt` 的环境。
- **原生文件对话框验收边界**：历史原生 OS 文件对话框完整点击验收仍处于暂停状态，不将浏览器/开发期回退视作 OS 对话框全量验收。
