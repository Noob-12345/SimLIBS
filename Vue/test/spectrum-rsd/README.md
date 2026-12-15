# SimLIBS 光谱 RSD 浏览器多态验收夹具

在 `Vue/` 运行：

```powershell
npm run dev
```

打开 [光谱 RSD 浏览器验收](http://localhost:1420/test/spectrum-rsd/)。

夹具加载**真实** `src/components/BrowserSpectrumChart.vue`（含 T2 视口感知、同峰范围棒、微漂／窗口／局部视口与饱和平顶告警升级），用仿真 LIBS 光谱覆盖四种场景。页面加载后确认 0 个控制台报错与页面报错，右下角徽标显示 `console-clean`。

## URL 参数

| 参数 | 取值 | 默认行为 |
| --- | --- | --- |
| `scenario` | `full`（默认）、`zoomed`、`saturated`、`error` | `full`：5 帧仿真光谱（200–800 nm，步长 0.4 nm），含多峰竞争跳峰（393.4 nm 平均最强，第 2 帧在 589.0 nm 更高）与 ±1 像素微漂（±0.4 nm），自动开启 RSD |
| | `zoomed` | 同组光谱，预设缩放视口 `view = [580, 600]`，自动聚焦 589.0 nm 次强峰（`inViewport = true`） |
| | `saturated` | 5 帧光谱，主峰 589.0 nm 中 2 帧连续 4 点饱和平顶（65535）、3 帧未饱和（57000–62000），验证计算正常与饱和告警高亮 |
| | `error` | 2 条无公共波长交集的曲线，启用 RSD 验证 `.rsd-reason` 与 `:title` 显示 |
| `theme` | `light`（默认）、`dark` | 切换 `document.documentElement.dataset.theme` |
| `tip` | `0`（默认）、`1` | 自动聚焦/展示 `.rsd-tooltip` |

顶部工具条提供切换场景、明暗主题、一键放大到 589 nm 次强峰与恢复全谱的按钮。

截图示例：[全谱](http://localhost:1420/test/spectrum-rsd/?scenario=full) · [缩放聚焦](http://localhost:1420/test/spectrum-rsd/?scenario=zoomed) · [饱和告警](http://localhost:1420/test/spectrum-rsd/?scenario=saturated) · [错误提示](http://localhost:1420/test/spectrum-rsd/?scenario=error) · [暗色饱和](http://localhost:1420/test/spectrum-rsd/?scenario=saturated&theme=dark)
