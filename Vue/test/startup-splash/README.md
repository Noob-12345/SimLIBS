# SimLIBS 启动页验收

在 `Vue/` 运行：

```powershell
node test/startup-splash/run.mjs
```

脚本用项目已有的 jsdom 执行真实 `index.html`（去除 `/src/main.ts`），用 TypeScript 提取 `src/lib/preferences.ts` 的配色表和 `apply()` 作为首帧对照。逐项输出 PASS / FAIL，全部通过退出码为 0，任一失败为 1。退场使用真实计时，8 秒超时测试直接触发已注册的定时器。

运行 `npm run dev` 后打开 [启动页预览](http://localhost:1420/test/startup-splash/)。预览读取同一份启动页，暂停超时与退场，保留 CSS 动画，不改写浏览器偏好。

| 参数 | 取值及默认行为 |
| --- | --- |
| `theme` | `light`（默认）、`dark` |
| `palette` | `amber`（默认）、`ocean`、`violet`、`forest`、`rose` |
| `reduced` | `0`（默认）、`1`（减少动态）；系统减少动态偏好仍生效 |
| `hour` | `8`（默认）、`12`、`16`、`23` |
| `state` | `loading`（默认）、`ready`（满圈）、`error`（50% 时触发失败） |
| `progress` | 仅对 `loading` 有效：`0`、`25`、`50`（默认）、`75`、`100`（调用 `ready()`） |
| `clean` | `1` 隐藏右下角标，默认显示 |

截图示例：[加载 75%](http://localhost:1420/test/startup-splash/?theme=light&palette=forest&hour=16&progress=75&clean=1) · [夜间满圈](http://localhost:1420/test/startup-splash/?theme=dark&palette=ocean&hour=23&state=ready&clean=1) · [失败重试](http://localhost:1420/test/startup-splash/?palette=rose&hour=12&state=error&reduced=1&clean=1)
