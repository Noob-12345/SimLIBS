# Simulation navigation offline fixture（测试专用）

在真实浏览器里按真实 App.vue（侧栏 + .main-shell + .topbar + .workspace，全局样式来自 src/styles.css）检查光谱模拟导航：
侧栏四个模拟入口合并为单个「光谱模拟」，进入后在工作区顶部出现四个可切换标签。
不复制、不重建页面标记。

## 运行

```sh
cd Vue
npm run dev        # 端口 1420（vite.config.ts strictPort）
```

然后打开：

http://localhost:1420/test/simulation-nav/

打开时默认在前台标签页运行。若在 Orca/headless 后台标签页里运行（页面不可见，CSS 过渡不推进），
加 `?background=1`：fixture 会用测试专用帧调度（`setTimeout` 驱动 `requestAnimationFrame`）、压平页面过渡时长并启用 reduced motion，
确保真实组件与编辑器仍按真实 DOM 挂载，不修改任何生产代码。

核心流程在页面加载后自动执行：进入光谱模拟 → 校验首个入口为单次模拟 → 依次切换批量/扫描/高级 →
离开再进入校验回到最近使用的模式（校验编辑器重新挂载）→ 键盘 ArrowRight/ArrowLeft 作用于当前聚焦的标签 →
打开任务菜单，点击一个已知 id 且与当前不同的任务（参数扫描）校验跳转落回对应模式且不重复导航 → 校验无重复导航。

## 选择器约定

- 标签用 data-sim-tab id 定位（single/batch/scan/advanced），激活态读 aria-selected，标签文字读 .sim-tab-text。
 - 页面/编辑器用各自根节点校验（.single-workbench / .batch-grid / .scan-grid / [data-workbench="advanced"]）。
 - 切换/跳转后先 await Vue nextTick，再有界等待真实编辑器根节点出现（不等动画类消失），避免后台标签页过渡卡住导致误判。

## URL 开关

- view = spectrum-browser / experiment / jobs：核心流程结束后额外校验这些页面仍可进入。

## 检查结果

页面加载后 window.__SIMNAV_FIXTURE__ 会输出 results / failed / ok；控制台同时打印每项检查与导航请求路径。
全部 ok 时 failed 为空数组。任何失败项会打印 FAILURES。

## 合成数据与网络

- 挂载前拦截全部 fetch：只有 http://simlibs.workbench-fixture.test 的请求被应答，全部来自 entry.mjs 内的合成有限数据；其余请求一律 400。
- 任务记录通过 /api/jobs 返回四条已完成任务（单次/批量/扫描/高级），用于校验任务菜单跳转。
- 无真实硬件、无后端、无安装器、无外部请求；文档标题含「测试模式」。

## 布局

- 标签栏在紧凑宽度（960px / 150%）下 flex-wrap 换行，四个标签仍全部可见且不撑破工作区。

## 限制

- 数据全部为合成有限数据；设备状态与结果不会反映真实硬件。
- 浏览器预览下 Tauri 专属能力按应用自身降级路径运行。
- 不进入生产入口（生产入口仍是 Vue/index.html → src/main.ts），也不修改任何生产文件。
