# SimLIBS 协作工作流

在 Orca 里打开要修改的 SimLIBS 工作树，把下面这段发给主会话。改掉方括号里的内容即可。本文是协作手册，实际任务以你本次的指令和当前工作区为准。

## 1. 新任务直接复制

```text
$orchestration 请先读仓库根目录的 SimLIBS-Workflow.md，按里面的流程执行。
你担任 Plan，负责设计、规划、协调、审查、验收和交付。另开 Orca Codex Implementer 实现。
目标：[我在哪里做什么操作，现在出现什么现象，希望看到什么结果]
必须保留：[现有行为、数据、接口或界面]
模型：[若未填写，Plan 在初始化工作流时会先询问 Implementer 使用什么模型；也可直接写明默认模型或指定某项使用的模型]
验收：[最重要的两个操作场景，以及一个异常或边界场景]
交付：[只改源码并验证 / 另编译本机 EXE / 编译后提交并推送当前分支]
遇到新要求，合并到原目标，按最后确认的需求验收。遇到失败先查原因并恢复，最终给我可用结果和证据。
```

**例子**

```text
$orchestration 按根目录 SimLIBS-Workflow.md 执行。你做 Plan，Codex 实现。
1. 修复连续采集停止后再单次采集卡在第 0 帧。默认模型。
2. 调整独立页和联合台参数框，参照电子温度的主题色背景。另开 Astra 做这一项。
保留光谱仪参数、联合采集和离线编辑。用模拟设备测试快速重开、丢失结束事件、超时重试，
检查 960×640、150% 缩放下的停止按钮。最后编译 EXE，提交并推送当前分支。
```

## 2. 谁负责什么

| 角色 | 工作与交接 |
| --- | --- |
| Plan 主会话 | 确认工作树和改动基线，设计界面及接口，分配文件，处理冲突，核对真实差异和运行结果，向用户交付。 |
| Codex Implementer | 在授权范围内实现、自测、返工并发送正式完成回执。已收到 Task 和 Dispatch 的执行者直接做自己的任务，不再转派。 |
| 独立复核 | 涉及并发、跨设备操作或发布风险时，可另派只读审查。设计和最终验收由 Plan 负责。 |
| 发布执行者 | 分配给一位 Codex，等源码和联调收口后再统一构建、收集产物。按本次用户授权决定是否提交、推送。 |

**模型确认与分配**：初始化工作流时，若用户未在指令中明确指定 Implementer 模型，Plan 主会话必须先查看并告知当前 Codex 默认模型，**向用户询问并确认本轮 Implementer 要使用的模型**，确认后再启动 worker。每次启动带 `--model` 时从回执中核对 `model` 字段。若用户后续为某项单独点名其他模型（如 Astra），仅为该任务单开独立 worker（若说“再开一个 Astra”，同样另开独立 worker），不把单次指定自动覆盖到后续全部工作。涉及 Vue 时同时阅读 [Vue/AGENTS.md](Vue/AGENTS.md) 的现行项目约定，包括标签命名和每步最多 3 个业务文件。历史任务记录不代表当前任务状态。

## 3. Plan 开工与拆分

在当前工作树用 PowerShell 核实基线，尤其是上轮已经实现、尚未提交的文件。

```powershell
git rev-parse --show-toplevel
git status --short --branch --untracked-files=all
git log -3 --oneline --decorate
git branch -vv
```

1. **初始化时确认 Implementer 模型**：若用户尚未明确指定，Plan 须先核实当前环境 Codex 默认会使用的模型，向用户询问并确认本轮 Implementer 使用的模型（默认或显式 `--model <id>`），确认前不擅自启动 worker。
2. 记录分支、起始提交、已有修改、用户本地文件和待交付项。多工作树以当前目录为准，不能把主检出目录、其他工作树和当前分支混用。用户要求同步时先确认跟踪分支，再用 `git pull --ff-only`。分叉或文件冲突先评估，保留本地工作。
3. 把需求写成“触发操作 → 预期结果 → 验证办法”。UI 先写明有数据、无数据、离线、运行、失败、窄屏的行为。跨端先约定 HTTP 方法、字段、单位、错误、事件顺序和操作归属。
4. 按文件边界并行，通常同时 2–4 人。一个文件同时只有一位写入者。共享的 App.vue、路由和全局样式指定集成人，其他人先交独立组件。确需隔离时通过 Orca 分配工作树，确认未提交依赖也能被使用。不要从 HEAD 整文件覆盖在途修改。
5. 每轮临时设计、规格、验收截图和交接记录放在 `.ai-workflow/<日期-主题>/`，本仓库默认忽略这里。长期可复用测试留在 Vue/test 或 Vue/backend/tests。多 worker 不要同时写同一个构建输出目录。

**给每个 Implementer 的任务单**

```text
职责 / 模型：
工作树 / 分支 / 起始提交：
目标和具体复现操作：
可以改的文件；谁负责相邻文件：
需要保留的本地改动、原有行为：
接口约定（路径、单位、状态、失败处理）：
完成条件（可观察结果）和测试命令：
交付边界（是否允许真机、构建、提交、推送）：
完成时使用实际 Task ID 和 Dispatch ID 发送 worker_done，写明文件、证据和仍未验证的部分。
```

## 4. Orca 调度、返工与恢复

先按本机 orchestration 技能解析实际 CLI，下文以 Windows PowerShell 为例。可执行文件路径、模型和任务 ID 每次重新获取。命令中的示例路径与占位符要换成本轮实际值。

```powershell
$orcaCli = if ($env:ORCA_CLI_COMMAND) { $env:ORCA_CLI_COMMAND } elseif ($env:ORCA_DEV_REPO_ROOT) { 'orca-dev' } else { 'orca' }
& $orcaCli skills get orchestration
& $orcaCli chat rename --name Plan --json
# 每份规格发一次；须按初始化阶段与用户确认的模型决定是否传 --model，并核对回执中的 model 字段。
& $orcaCli orchestration worker-start --environment local --worktree current --agent codex --spec-file '.ai-workflow/<本轮>/logic.md' --json
& $orcaCli orchestration worker-start --environment local --worktree current --agent codex --model '<已确认模型>' --spec-file '.ai-workflow/<本轮>/visual.md' --json
```

需要同时启动多位 worker 时读 `& $orcaCli skills get orchestration --reference references/parallel-start.md`。逐个保存回执中的 runId、taskId、dispatchId、模型与文件范围。Orca 的 next 提示等待自动唤醒时结束当前轮，不在后台轮询收件箱。

| 发生什么 | Plan 如何处理 |
| --- | --- |
| 用户加要求 | 同文件发给原执行者；有独立文件边界再拆新任务。更新验收项，保留已授权的编译和推送。 |
| 收到 status | 记录进展。只有匹配实际 ID 的 worker_done 才表示该任务结束，仍需审查。 |
| 仅有文字报告、回执被拒 | 核对真实任务号，让原执行者补交。不要把自定义编号当作 Orca Task ID。 |
| 服务忙、429、终端中断 | 先确认 dispatch 和文件状态。仍开放时发继续指令；已失败且原因解除后按恢复指南在同一 Task 重试。不确定执行者是否仍在写时，先核实，避免重复派工。 |
| 验收发现问题 | 给出复现路径、截图或测量值、期望行为和回归要求，交原执行者返工。 |

```powershell
# Plan 查看某个任务、发送补充要求。多行正文使用 UTF-8 文件。
$dispatchId = '<本轮实际 dispatchId>'
& $orcaCli orchestration worker-show --dispatch $dispatchId --json
& $orcaCli orchestration worker-read --dispatch $dispatchId
& $orcaCli orchestration send --to "dispatch:$dispatchId" --subject '验收返工' --body-file '.ai-workflow/<本轮>/fix.md' --json
& $orcaCli skills get orchestration --reference references/recovery-and-cleanup.md
# 仅执行者发送。按真实结果填写 succeeded 或 failed。
$taskId = '<本轮实际 taskId>'
& $orcaCli orchestration send --type worker_done --task-id $taskId --dispatch-id $dispatchId --outcome succeeded --subject '实现及自测完成' --body-file '.ai-workflow/<本轮>/implementation.md' --json
```

## 5. 按改动验收

| 范围 | 必查行为 |
| --- | --- |
| 总览、单设备和联合台 | 点三张卡分别进入对应控制台；离线可改本地参数；只在联合台同时显示三台设备。独立页 → 联合台 → 再返回，参数与实时数据不丢，不重复订阅，不误操作其他设备。 |
| 布局 | 1360×860、960×640、断点两侧、80% / 100% / 150% 缩放和明暗主题。拖动两条分隔线到极限再恢复，展开参数和长错误，检查读数、图例和按钮无重叠，停止与急停可达。 |
| 光谱仪 | 用实际前端请求核对积分时间单位与延时，覆盖连续点单次、连续 → 停止 → 单次、外触发等待、丢失结束事件、断流、超时重开、帧数与批次隔离。区分提交参数、SDK 接受和硬件实测。 |
| 位移、能量 | 红线重开仍在，回零时只移动十字点，断线不跨段；能量计暂停恢复不重写设置，零线固定，刻度可辨，切页仍有新读数。 |
| 模拟和任务 | 四种模式切换、任务跳转、进度与错误、结果打开、重试和续跑。未知进度不伪造百分比。 |

**前端和后端**。以下命令从仓库根目录开始。用项目已有环境；Python 路径按本机替换。测试优先用模拟设备，真机动作另按本次授权执行。

```powershell
Push-Location Vue
npm run build
Pop-Location
Push-Location Vue/backend
python -m unittest discover -s tests -p 'test_experiment_*.py'
Pop-Location
git diff --check
```

UI 改动要看实际渲染。执行 `npm run dev` 后，按 Vite 实际端口用 Orca 浏览器打开 [模拟设备预览](Vue/test/workbench-responsive/README.md) 的 `/test/workbench-responsive/?view=hub`，追加 `&offline=1` 或 `&theme=night`。切页验证可参考 [单仪器测试](Vue/test/instrument-controls/README.md)。按改动选择 `Vue/test/` 下现有专项测试，先读入口注释确认 jsdom 等测试依赖。使用同一个 test-dist 的测试要逐一构建并立即运行，防止后一次构建覆盖前一次。

## 6. Windows 构建和推送

仅在本轮要求交付 EXE 时执行。进入 Vue，检查程序占用，再构建。

```powershell
Get-Process -Name SimLIBS,simlibs-vue -ErrorAction SilentlyContinue | Select-Object Id,Path
Push-Location Vue
npm run desktop:build
Pop-Location
```

- 若运行中的 SimLIBS 锁定路径，保留用户进程。已成功编译且只差收集时，关闭应用后从 Vue 执行 `npm run desktop:collect`。源码后来变更则重新构建。
- 交付 [Vue/dist-desktop/](Vue/dist-desktop/) 下的 SimLIBS.exe、同级 backend/、SimLIBS-Setup.exe、SHA256SUMS.txt 和 artifact-manifest.json。核对两个程序与 release 原件、清单中的每一项及本轮新增的后端资源。直接使用主程序时保留同目录 backend/。
- 获得推送指令后，按实际范围逐项暂存源码、测试、文档与需要提交的交付产物。排除本地配置、临时探针、设备运行数据和无关文件。检查 git diff --cached --stat 与 git diff --cached --check。仅清理由本轮测试生成且已核实来源的文件。

```powershell
# 已核实当前分支与远端目标、审查暂存差异后执行。分支名按本轮目标核对。
$releaseBranch = git branch --show-current
if (-not $releaseBranch) { throw '当前处于分离 HEAD，请先确认交付分支' }
git commit -m '<说明用户可见行为和修复目的>'
if ($LASTEXITCODE -ne 0) { throw '提交失败，停止推送' }
git push origin "HEAD:refs/heads/$releaseBranch"
if ($LASTEXITCODE -ne 0) { throw '推送失败，保留本地提交并排查' }
git rev-parse HEAD
git ls-remote --exit-code origin "refs/heads/$releaseBranch"
```

确认最后两条命令的提交哈希相同。远端有新提交时先核对差异，不用强推覆盖。只有收到明确授权才发布 Release 或修改其他分支。

## 7. 中断续接与交付模板

```text
继续 SimLIBS 当前任务。先读 SimLIBS-Workflow.md 和本轮交接，核对工作树、分支、Git 差异及仍在工作的 Orca 任务。
目标及用户最新更正：
已完成且有证据的内容：
未完成项 / 负责人 / Task ID / Dispatch ID：
需要保留的本地改动：
已获授权的交付范围与目标分支：
下一步验证或阻塞原因：
```

交付时先告诉用户怎么使用，附产物或截图链接。再列出通过、跳过和失败的验证，注明模拟或真机、是否实际安装、是否已推送以及远程提交。用本轮实测结果，不复用历史数字。
