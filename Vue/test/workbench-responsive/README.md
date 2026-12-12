# Workbench responsive preview fixture（测试专用）

在真实浏览器里按多种视口与 UI 缩放检查当前联合实验工作台的可复现预览入口。
直接挂载真实 App.vue（侧栏 + .main-shell + .topbar + .workspace，全局样式来自 src/styles.css）
与真实 ExperimentPage，并点开「进入联合实验工作台」。不复制、不重建工作台标记。

## 运行

cd Vue
npm run dev        # 端口 1420（vite.config.ts strictPort）

然后打开（默认即在线、标准缩放、白天；未指定 view 时自动进入联合工作台）：

http://localhost:1420/test/workbench-responsive/

## URL 开关

- theme = day / night：真实应用主题偏好（setThemeMode，走应用自己的外观 CSS）
- mode = standard / zoomed：真实应用 UI 缩放（setUiZoom；浏览器下应用 root.style.zoom + --ui-zoom）
- offline = 0 / 1：在线（3 台设备就绪）/ 离线（设备 error + 设备不可用遮罩）
- long = 0 / 1：诊断接口延迟 6s，先呈现「正在检测…」长诊断态
- view = hub / spectrometer / energymeter / stage / workbench：通过点击真实总览卡进入对应页；未指定时保持原默认（进入联合工作台）

示例：http://localhost:1420/test/workbench-responsive/?view=spectrometer&theme=night&offline=0

视口大小由浏览器窗口决定（fixture 不改窗口尺寸）：建议依次试 1920×1080、1440×900、1366×768、1024×768、768×1024。

## 父工作台预期选择器

- 外壳：.app-shell、.sidebar、.main-shell、.topbar、.workspace
- 封面入口：.experiment-cover、.cover-actions .btn.primary（进入联合实验工作台）
- 工作台：.workbench-grid、.workbench-left、.workbench-spec-card、.workbench-energy-card、.workbench-stage-card、.wb-splitter、.workbench-device-content
- 设备胶囊：.device-capsule（位移平台 / 光谱仪 / 能量计）
- 诊断条：.workbench-diagnostics；一键采集状态条：.oneclick-statusbar
- 光谱图：.spec-svg（合成高斯峰）；能量计趋势：能量面板内趋势图

页面加载后 window.__WORKBENCH_FIXTURE__ 会输出 ready / entered / workbenchRendered / fixture，右下角小徽标显示当前开关状态（fixture 自带，可忽略）。

## 单仪器请求核对

fixture 会把每个模拟请求记录到 window.__WORKBENCH_FIXTURE__.requests，并提供：

- window.__WORKBENCH_FIXTURE__.getRequests(pattern)：按正则筛选路径
- window.__WORKBENCH_FIXTURE__.clearRequests()：清空记录

每条记录形如 { method, path, body, status, ts }。检查单设备操作时，可先 clearRequests()，再操作设备，然后确认只出现对应设备路径，且没有其他仪器命令。例如在光谱仪独立页采集后：

```js
window.__WORKBENCH_FIXTURE__.getRequests('/spectrometer/(measure|stop|dark|send-to-browser)')
window.__WORKBENCH_FIXTURE__.getRequests('/energymeter/(start|pause|stop)') // 应为空
window.__WORKBENCH_FIXTURE__.getRequests('/experiment/(move_xy|stop)')     // 应为空
```

## 合成数据与网络

- 挂载前拦截全部 fetch：只有 http://simlibs.workbench-fixture.test 的请求被应答，全部来自 entry.mjs 内的合成有限数据；其余请求一律 400（拦截外部/设备/后端）。
- SSE 桩流（/api/experiment/stream 等）永不关闭，避免重连循环；离线态直接 503，且 initialized=false，同样不产生循环。
- 无真实硬件、无后端、无安装器、无外部请求；文档标题含「测试模式」。

## 打包验证（可选）

cd Vue
npx vite build --config test/workbench-responsive/vite.config.mjs   # 产物在 test-dist/workbench-responsive/

## 限制

- 数据全部为合成有限数据；设备状态、轨迹与趋势不会反映真实硬件。
- 浏览器预览下 Tauri 专属能力（环境安装、原生缩放、原生主题同步）按应用自身降级路径运行。
- 其他 worker 正在并行修改生产组件（例如 ExperimentSpectrometerPanel.vue 曾短暂为空文件），fixture 按当时磁盘内容挂载；组件为空时对应卡片为空。
- fixture 不进入生产入口（生产入口仍是 Vue/index.html → src/main.ts），也不修改任何生产文件。
