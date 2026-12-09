<template>
  <svg
    class="cover-art"
    width="176"
    height="100"
    viewBox="0 0 176 100"
    fill="none"
    role="img"
    aria-label="LIBS 实验硬件控制台：激光脉冲聚焦激发等离子体羽辉，二维位移平台承载样品，分光探测与光纤探头联动光谱采集"
  >
    <title>LIBS 实验硬件控制台</title>

    <!-- 外框卡片与柔和投影 -->
    <rect x="16" y="8" width="144" height="78" rx="13" fill="var(--panel-soft)" stroke="var(--border)" stroke-width="1.8" />
    <rect x="64" y="91" width="48" height="3" rx="1.5" fill="currentColor" opacity=".16" />

    <!-- 右上角十字准星徽章 -->
    <circle cx="148" cy="16" r="10" fill="var(--panel)" stroke="var(--border)" stroke-width="1.8" />
    <path d="M148 11.6v8.8M143.6 16h8.8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" opacity=".85" />

    <!-- 顶部聚焦镜组 -->
    <path d="M70 14h28" stroke="var(--border)" stroke-width="1.6" stroke-linecap="round" />
    <path d="M74 17.6h20" stroke="var(--border)" stroke-width="1.2" stroke-linecap="round" opacity=".7" />

    <!-- 激光脉冲：15%~27% 自上而下射向样品，28% 熄灭 -->
    <path class="cover-laser" d="M84 18v22" stroke="var(--bad)" stroke-width="2" stroke-linecap="round" pathLength="100" />

    <!-- 等离子体羽辉：23%~40% 绽放，42% 消散 -->
    <g class="cover-plume">
      <path d="M84 39.6c2.4 2.4 3.6 4.8 3.6 7.4 0 2.3-1.6 4.2-3.6 4.2s-3.6-1.9-3.6-4.2c0-2.6 1.2-5 3.6-7.4z" stroke="var(--art-amber)" stroke-width="1.3" stroke-linejoin="round" opacity=".65" />
      <circle cx="84" cy="45.6" r="1.5" fill="var(--art-amber)" opacity=".9" />
      <path d="M84 41.2v-1.8M79.6 45.4h-1.8M88.4 45.4h1.8M81 42.4l-1.2-1.2M87 42.4l1.2-1.2" stroke="var(--art-amber)" stroke-width="1.1" stroke-linecap="round" opacity=".55" />
    </g>

    <!-- 左侧：分光片与能量探头 -->
    <g class="cover-energy-hit">
      <path d="M81 28.4l6 6" stroke="var(--border)" stroke-width="1.5" stroke-linecap="round" opacity=".8" />
      <path d="M79 31h-23" stroke="var(--border)" stroke-width="1.5" stroke-linecap="round" />
      <circle cx="52" cy="31" r="4.8" fill="var(--panel)" stroke="currentColor" stroke-width="1.6" />
      <circle cx="52" cy="31" r="1.5" fill="currentColor" opacity=".85" />
      <path d="M52 24.2v-2.4M52 37.8v2.4" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" opacity=".55" />
    </g>
    <!-- 分光反射脉冲：18%~28% 从分光片射向能量探头 -->
    <path class="cover-energy-pulse" d="M76 29.4 56.2 31.2" stroke="var(--art-cyan)" stroke-width="1.6" stroke-linecap="round" pathLength="100" />

    <!-- 右侧：光纤探头 -->
    <path d="M94 60c8 0 12.4-2.8 13.8-7.4" stroke="var(--border)" stroke-width="1.6" stroke-linecap="round" />
    <circle cx="108.2" cy="52.6" r="3.2" fill="var(--panel)" stroke="currentColor" stroke-width="1.5" />
    <path d="M110.8 54.4c2.2 1.6 3.4 3.8 3.6 6.4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" opacity=".6" />
    <!-- 光纤收集脉冲：32%~45% 沿光纤流向右侧光谱区 -->
    <path class="cover-fiber-pulse" d="M110.8 54.4c2.2 1.6 3.4 3.8 3.6 6.4" stroke="var(--good)" stroke-width="1.8" stroke-linecap="round" pathLength="100" />

    <!-- 右侧：微型光谱峰值曲线（40%~64% 逐步绘出） -->
    <path d="M112 66h22" stroke="var(--border)" stroke-width="1.2" stroke-linecap="round" opacity=".8" />
    <path class="cover-scan" d="M113 66l3.2-1.6 2.4-7.2 2.2-3.6 2.4 10.2 2.6-1.4 2.2 3.6" stroke="var(--good)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" pathLength="100" />

    <!-- 二维位移平台底座 -->
    <path d="M38 67h66" stroke="var(--border)" stroke-width="1.8" stroke-linecap="round" />
    <path d="M30 72h74" stroke="var(--border)" stroke-width="1.8" stroke-linecap="round" />
    <path d="M48 63.6v6.4M62 63.6v6.4M90 63.6v6.4" stroke="var(--border)" stroke-width="1" stroke-linecap="round" opacity=".9" />
    <path d="M30 52v20" stroke="var(--border)" stroke-width="1.5" stroke-linecap="round" opacity=".8" />
    <path d="M30 56.5h3M30 62h3M30 67.5h3" stroke="var(--border)" stroke-width="1" stroke-linecap="round" opacity=".8" />

    <!-- 台面上的样品与载物滑块 -->
    <g class="cover-stage-carriage">
      <rect x="74" y="55" width="20" height="11" rx="2.4" fill="var(--panel)" stroke="currentColor" stroke-width="1.6" />
      <path d="M81 55v-2.4h6V55" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" opacity=".75" />
      <path d="M78 74.6h12" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" opacity=".35" />
    </g>
  </svg>
</template>

<style scoped>
.cover-art { display: block; max-width: 100%; margin: 0 auto 6px; color: var(--accent-text) }
@media (max-width: 720px) { .cover-art { width: 148px; height: 84px } }
@media (max-height: 800px) { .cover-art { width: 132px; height: 75px } }

/* ===== 因果动画（5.2s 周期） ===== */

/* 载物滑块：0%~14% 平移到位，84%~94% 回原位 */
.cover-stage-carriage { animation: cover-carriage 5.2s ease-in-out infinite; }
@keyframes cover-carriage {
  0% { transform: translateX(0); }
  10% { transform: translateX(4px); }
  14% { transform: translateX(4px); }
  84% { transform: translateX(4px); }
  94% { transform: translateX(0); }
  100% { transform: translateX(0); }
}

/* 激光脉冲：15%~27% 自上而下射向样品，28% 熄灭 */
.cover-laser {
  stroke-dasharray: 100 100;
  stroke-dashoffset: 100;
  opacity: 0;
  animation: cover-laser 5.2s ease-in-out infinite;
}
@keyframes cover-laser {
  0%, 14% { opacity: 0; stroke-dashoffset: 100; }
  15% { opacity: 1; stroke-dashoffset: 100; }
  27% { opacity: 1; stroke-dashoffset: 0; }
  28% { opacity: 0; stroke-dashoffset: 0; }
  100% { opacity: 0; stroke-dashoffset: 100; }
}

/* 等离子体羽辉：23%~40% 绽放，42% 消散 */
.cover-plume {
  transform-box: fill-box;
  transform-origin: center bottom;
  opacity: 0;
  transform: scale(0.25);
  animation: cover-plume 5.2s ease-in-out infinite;
}
@keyframes cover-plume {
  0%, 22% { opacity: 0; transform: scale(0.25); }
  23% { opacity: 1; transform: scale(1.25); }
  32% { opacity: 1; transform: scale(1.25); }
  38% { opacity: 0.9; transform: scale(1.15); }
  42% { opacity: 0; transform: scale(0.8); }
  100% { opacity: 0; transform: scale(0.25); }
}

/* 能量探头受激：18%~28% 高亮 */
.cover-energy-hit { animation: cover-energy 5.2s ease-in-out infinite; }
@keyframes cover-energy {
  0%, 17%, 29%, 100% { filter: brightness(1); }
  23% { filter: brightness(1.7); }
}

/* 分光反射脉冲：18%~28% 从分光片射向能量探头 */
.cover-energy-pulse {
  stroke-dasharray: 100 100;
  stroke-dashoffset: 100;
  opacity: 0;
  animation: cover-energy-pulse 5.2s ease-in-out infinite;
}
@keyframes cover-energy-pulse {
  0%, 17% { opacity: 0; stroke-dashoffset: 100; }
  18% { opacity: 1; stroke-dashoffset: 100; }
  28% { opacity: 1; stroke-dashoffset: 0; }
  29% { opacity: 0; stroke-dashoffset: 0; }
  100% { opacity: 0; stroke-dashoffset: 100; }
}

/* 光纤收集脉冲：32%~45% 沿光纤流向右侧光谱区 */
.cover-fiber-pulse {
  stroke-dasharray: 100 100;
  stroke-dashoffset: 100;
  opacity: 0;
  animation: cover-fiber-pulse 5.2s ease-in-out infinite;
}
@keyframes cover-fiber-pulse {
  0%, 31% { opacity: 0; stroke-dashoffset: 100; }
  32% { opacity: 1; stroke-dashoffset: 100; }
  45% { opacity: 1; stroke-dashoffset: 0; }
  46% { opacity: 0; stroke-dashoffset: 0; }
  100% { opacity: 0; stroke-dashoffset: 100; }
}

/* 微型光谱曲线：40%~64% 从无到有逐步绘出，64%~84% 停留，84%~94% 淡出 */
.cover-scan {
  stroke-dasharray: 100 100;
  stroke-dashoffset: 100;
  opacity: 0;
  animation: cover-scan 5.2s ease-in-out infinite;
}
@keyframes cover-scan {
  0%, 39% { opacity: 0; stroke-dashoffset: 100; }
  40% { opacity: 1; stroke-dashoffset: 100; }
  64% { opacity: 1; stroke-dashoffset: 0; }
  84% { opacity: 1; stroke-dashoffset: 0; }
  94% { opacity: 0; stroke-dashoffset: 100; }
  100% { opacity: 0; stroke-dashoffset: 100; }
}

/* ===== 减少动态：静态展示完整清晰 ===== */
@media (prefers-reduced-motion: reduce) {
  .cover-stage-carriage { animation: none !important; }
  .cover-laser { animation: none !important; opacity: .95; stroke-dashoffset: 0; }
  .cover-plume { animation: none !important; opacity: 1; transform: scale(1.15); }
  .cover-energy-hit { animation: none !important; filter: brightness(1.4); }
  .cover-energy-pulse { animation: none !important; opacity: 1; stroke-dashoffset: 0; }
  .cover-fiber-pulse { animation: none !important; opacity: 1; stroke-dashoffset: 0; }
  .cover-scan { animation: none !important; opacity: 1; stroke-dashoffset: 0; }
}
</style>
