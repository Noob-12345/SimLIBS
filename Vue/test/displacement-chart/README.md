# 位移传感器趋势图 · 测试 fixture

run.mjs 零依赖验收：直接复用项目已安装的 typescript 加载 src/lib/experimentDisplacement.ts，
对 Y 轴范围/刻度纯函数与 localStorage v1->v2 迁移做断言。

node test/displacement-chart/run.mjs

index.html + entry.mjs 为交互预览（vite 构建）：
npx vite build --config test/displacement-chart/vite.config.mjs
npx vite preview --outDir test-dist/displacement-chart

预览模式（?mode=）：
- chart（默认）：DisplacementTrendChart 单组件，?scenario=micro|mid|constant|dual、?compact=1、?theme=light|dark
- standalone：真实 <ExperimentDisplacementPanel standalone>，1360x860 独立页容器
  ?mode=standalone&theme=light&port=COM3（已选端口）/ &port=（未选端口）
- compact：真实紧凑面板，固定高度 460x360 卡片容器
  ?mode=compact&theme=light&port=COM3（已选端口）/ &port=（未选端口）
- compact-stacked：同一紧凑面板置于自动高度堆叠容器，验证主体不再塌缩为 0px
  ?mode=compact-stacked&theme=light&port=COM3 / &port=

深色主题：index.html <head> 内联脚本在样式表加载前设置 data-theme，theme=dark 呈现 #11151c 背景与 #1a202a 卡片。
面板预览不发起真实后端请求：预置 service 连接态并拦截 fetch 返回仿真状态/端口（含完整 HG-C1100 传感器默认值），
挂载前注入 240 点仿真历史波形（30 秒视窗约 3.5 个周期 + 高次谐波）与 CH1/CH2 实时读数，console-clean。

run.mjs 覆盖：微幅 0.03mm Y 轴占有率 >= 65%、中幅 0.3mm 跨度不拉宽、恒定信号对称 ±0.02、
双通道共同包络、可见窗口空回退全部点、固定模式不外扩、刻度 3~6 可读、
步长规范阶梯 {1,2,2.5,5}x10^k、对称固定量程 [-40,40] 端点刻度包含、空数据 fixedMin===fixedMax 有效区间、
v1 快照 yAutoScale=false 升级 true、v2 保留用户选择、build 写版本 2。