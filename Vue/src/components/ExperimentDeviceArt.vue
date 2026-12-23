<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ kind: 'stage' | 'spectrometer' | 'energymeter' | 'displacement' }>()

const meta = computed(() => {
  if (props.kind === 'stage') return { title: '二维位移平台草图', desc: 'DFJZH9030 正交 X/Y 双导轨滑台：步进电机、精密载物台与四向移动准星' }
  if (props.kind === 'spectrometer') return { title: '光谱仪草图', desc: 'Avantes AvaSpec 剖面：光纤探头经准直镜与衍射光栅分光，四色光束射向线阵 CCD' }
  if (props.kind === 'displacement') return { title: '位移传感器草图', desc: '松下 HG-C1100 激光测距头向下射出红色测量光束，打在微动目标表面，反射光沿三角测距角回到接收透镜，信号线接入 USB DAQ-280G 双通道采集盒' }
  return { title: '能量计草图', desc: 'Thorlabs PM100USB 与 ES220C：激光脉冲射入热释电探头，信号线接入 USB 采集模块' }
})
</script>

<template>
  <svg
    class="device-art"
    :class="'kind-' + kind"
    width="132"
    height="94"
    viewBox="0 0 132 94"
    fill="none"
    role="img"
    :aria-label="meta.desc"
  >
    <title>{{ meta.title }}</title>

    <!-- 衬底卡框与底边柔影 -->
    <rect x="2" y="2" width="128" height="86" rx="11" fill="var(--panel-soft)" stroke="var(--border)" stroke-width="1.6" />
    <rect x="44" y="90" width="44" height="3" rx="1.5" fill="currentColor" opacity=".16" />

    <!-- 点阵参考网格 -->
    <path
      d="M14 30h104M14 52h104M14 74h104M34 10v72M68 10v72M102 10v72"
      stroke="var(--border)"
      stroke-width="1"
      stroke-dasharray="1 5"
      stroke-linecap="round"
      opacity=".55"
    />

    <!-- 位移平台 -->
    <g v-if="kind === 'stage'" stroke-linecap="round" stroke-linejoin="round">
      <!-- Y 轴水平导轨 -->
      <rect x="36" y="62" width="72" height="13" rx="3" fill="var(--panel)" stroke="var(--border)" stroke-width="1.6" />
      <path d="M41 66h62M41 71h62" stroke="var(--art-blue)" stroke-width="1.1" opacity=".45" />
      <path d="M38 64.5v8M106 64.5v8" stroke="var(--border)" stroke-width="1.2" opacity=".85" />

      <!-- 左侧 X 轴步进电机 -->
      <rect x="14" y="38" width="17" height="24" rx="3" fill="var(--panel)" stroke="var(--art-cyan)" stroke-width="1.6" />
      <g class="stage-x-motor">
        <circle cx="22.5" cy="44.5" r="3.3" fill="var(--panel)" stroke="var(--art-cyan)" stroke-width="1.4" />
        <path d="M22.5 43v3M21 44.5h3" stroke="var(--art-cyan)" stroke-width="1.1" />
      </g>
      <path d="M17.5 52h10M17.5 55.4h10M17.5 58.8h10" stroke="var(--border)" stroke-width="1" />

      <!-- 下方 Y 轴步进电机 -->
      <rect x="46" y="76.5" width="26" height="10.5" rx="2.5" fill="var(--panel)" stroke="var(--art-amber)" stroke-width="1.5" />
      <circle cx="63" cy="81.8" r="3.2" fill="var(--panel)" stroke="var(--art-amber)" stroke-width="1.3" />
      <circle class="stage-y-motor" cx="63" cy="81.8" r=".9" fill="var(--art-amber)" />
      <path d="M51 76.5v-2.5" stroke="var(--art-amber)" stroke-width="1.3" />

      <!-- Y 轴承载组：水平滑台 + X 轴垂直导轨 -->
      <g class="stage-y-group">
        <!-- Y 轴移动副 -->
        <rect x="61" y="55" width="22" height="7" rx="2" fill="var(--good)" fill-opacity=".2" stroke="var(--good)" stroke-width="1.4" />
        <!-- X 轴垂直导轨 -->
        <rect x="66" y="37" width="12" height="19" rx="3" fill="var(--panel)" stroke="var(--border)" stroke-width="1.6" />
        <path d="M72 40v13" stroke="var(--art-blue)" stroke-width="1.1" opacity=".45" />
        <!-- X 轴承载组：垂直滑台 + 精密载物台 -->
        <g class="stage-x-group">
          <!-- X 轴移动副 -->
          <rect x="60" y="30" width="24" height="7" rx="2" fill="var(--good)" fill-opacity=".2" stroke="var(--good)" stroke-width="1.4" />
          <!-- 顶面精密载物台 -->
          <rect x="44" y="12" width="56" height="18" rx="3" fill="var(--panel)" stroke="var(--accent-text)" stroke-width="1.7" />
          <rect x="47" y="14.5" width="50" height="13" rx="2" stroke="var(--border)" stroke-width="1" opacity=".8" />
          <path d="M66.5 21h11M72 15.5v11" stroke="var(--art-blue)" stroke-width="1.2" />
          <path d="M75.2 19.4 77.5 21l-2.3 1.6M68.8 19.4 66.5 21l2.3 1.6M70.4 17.6 72 15.5l1.6 2.1M70.4 24.4 72 26.5l1.6-2.1" stroke="var(--art-blue)" stroke-width="1.2" />
          <circle cx="72" cy="21" r="1.9" fill="var(--panel)" stroke="var(--art-coral)" stroke-width="1.3" />
          <circle cx="72" cy="21" r=".8" fill="var(--art-coral)" />
        </g>
      </g>

      <!-- 限位开关高亮点（置于最上层，避免被导线遮盖） -->
      <circle class="stage-limit stage-limit-left" cx="33.6" cy="68.5" r="2.1" fill="var(--art-coral)" stroke="var(--panel)" stroke-width=".8" />
      <circle class="stage-limit stage-limit-right" cx="110.4" cy="68.5" r="2.1" fill="var(--art-amber)" stroke="var(--panel)" stroke-width=".8" />
    </g>

    <!-- 光谱仪 -->
    <g v-else-if="kind === 'spectrometer'" stroke-linecap="round" stroke-linejoin="round">
      <!-- 弯曲光纤探头 -->
      <g class="spec-fiber">
        <path d="M10 68c9-.6 13.4-5.4 15.6-11 1.8-4.6 4.4-8.4 8.4-9.6" stroke="var(--accent-text)" stroke-width="1.7" />
        <circle cx="10" cy="68" r="1.6" fill="var(--art-cyan)" />
        <rect x="34" y="45" width="8" height="9" rx="1.6" fill="var(--panel)" stroke="var(--accent-text)" stroke-width="1.4" />
        <path d="M36.4 47v5M39.6 47v5" stroke="var(--border)" stroke-width="1" opacity=".9" />
      </g>

      <!-- 机箱剖面 -->
      <rect x="41" y="19" width="71" height="45" rx="4.5" fill="var(--panel)" stroke="var(--accent-text)" stroke-width="1.7" />

      <!-- 准直镜与入射光 -->
      <g class="spec-collimator">
        <path d="M41 47.5h9" stroke="var(--art-cyan)" stroke-width="1.5" />
        <path d="M52 36.5v13" stroke="var(--art-cyan)" stroke-width="1.5" />
        <path d="M52 36.5q6.2 6.5 0 13" stroke="var(--art-cyan)" stroke-width="1.6" />
        <path d="M52 43 74 50" stroke="var(--art-cyan)" stroke-width="1.4" opacity=".9" />
      </g>

      <!-- 衍射光栅 -->
      <path d="M74 54 84 37" stroke="var(--accent-text)" stroke-width="1.8" />
      <path d="M76.6 50.2l2.4-4M79.4 45.8l2.4-4M82.2 41.4l2.4-4" stroke="var(--accent-text)" stroke-width="1" opacity=".7" />

      <!-- 四色色散光束 -->
      <g class="spec-dispersion">
        <path d="M79 45.5 103 27" stroke="var(--art-violet)" stroke-width="1.6" pathLength="100" />
        <path d="M79 45.5 103 34.5" stroke="var(--art-blue)" stroke-width="1.6" pathLength="100" />
        <path d="M79 45.5 103 42" stroke="var(--good)" stroke-width="1.6" pathLength="100" />
        <path d="M79 45.5 103 49.5" stroke="var(--art-amber)" stroke-width="1.6" pathLength="100" />
      </g>

      <!-- 线阵 CCD -->
      <rect x="103" y="24" width="6.5" height="32" rx="2" fill="var(--panel)" stroke="var(--good)" stroke-width="1.5" />
      <path d="M104.8 28v2M104.8 32v2M104.8 36v2M104.8 40v2M104.8 44v2M104.8 48v2M104.8 52v2" stroke="var(--good)" stroke-width="1" opacity=".8" />

      <!-- LIBS 发射谱显示窗 -->
      <rect x="44" y="66" width="66" height="17" rx="3" fill="var(--panel-soft)" stroke="var(--border)" stroke-width="1.2" />
      <path d="M48 80h58" stroke="var(--border)" stroke-width="1" opacity=".65" />
      <path class="spec-scan" d="M48 79h3l1.4-6.6 1.4 6.6h2.8l1.4-10.4 1.4 10.4h2.8l1.4-4.6 1.4 4.6h2.8l1.4-8.4 1.4 8.4h2.8l1.4-3.2 1.4 3.2h2.8l1.4-7.8 1.4 7.8h2.8l1.4-2.8 1.4 2.8h2.8l1.4-5.6 1.4 5.6h2.8l1.4-1.8 1.4 1.8" stroke="var(--good)" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" pathLength="100" />
      <g class="spec-marker">
        <path d="M61 79v-10" stroke="var(--art-coral)" stroke-width="1.3" />
        <circle cx="61" cy="69" r="1" fill="var(--art-coral)" />
      </g>
    </g>

    <!-- 位移传感器 -->
    <g v-else-if="kind === 'displacement'" stroke-linecap="round" stroke-linejoin="round">
      <!-- 上方 HG-C1100 激光头外壳与发射窗口 -->
      <rect x="46" y="10" width="40" height="20" rx="4" fill="var(--panel)" stroke="var(--art-cyan)" stroke-width="1.6" />
      <path d="M52 14h28M52 18h28M52 22h20" stroke="var(--border)" stroke-width="1" opacity=".8" />
      <rect x="58" y="26" width="16" height="7" rx="2" fill="var(--panel)" stroke="var(--art-cyan)" stroke-width="1.5" />
      <circle class="disp-emitter" cx="66" cy="29.5" r="2.2" fill="var(--art-coral)" />

      <!-- 向下红色测量激光束打在目标微动表面 -->
      <g class="disp-beam">
        <path d="M66 33.5V50" stroke="var(--bad)" stroke-width="1.8" />
        <path d="M63 33.5 63.5 50M69 33.5 68.5 50" stroke="var(--bad)" stroke-width="1" opacity=".7" />
      </g>
      <!-- 被测目标微动表面 -->
      <g class="disp-target">
        <rect x="52" y="50" width="28" height="6" rx="2" fill="var(--panel)" stroke="var(--accent-text)" stroke-width="1.5" />
        <path d="M56 53h20" stroke="var(--art-blue)" stroke-width="1" opacity=".6" />
      </g>

      <!-- 反射光沿三角测距角回到接收透镜 -->
      <g class="disp-return">
        <path d="M72 53 88 40" stroke="var(--art-amber)" stroke-width="1.5" />
        <path d="M76 51 90 42" stroke="var(--art-amber)" stroke-width="1" opacity=".7" />
        <circle cx="88" cy="40" r="3.4" fill="var(--panel)" stroke="var(--art-amber)" stroke-width="1.4" />
        <circle cx="88" cy="40" r="1.2" fill="var(--art-amber)" />
      </g>

      <!-- 右侧信号线连接 USB DAQ-280G 双通道采集盒 -->
      <g class="disp-signal">
        <path d="M91.4 41.4c6 1 9 3 10.6 5.4" stroke="var(--art-cyan)" stroke-width="1.5" />
        <rect x="100" y="46" width="24" height="16" rx="3" fill="var(--panel)" stroke="var(--art-violet)" stroke-width="1.6" />
        <path d="M104 50h6M104 54h10M104 58h7" stroke="var(--border)" stroke-width="1" opacity=".85" />
        <circle class="disp-led" cx="120" cy="49" r="1.3" fill="var(--good)" />
      </g>

      <!-- 迷你实时距离曲线 -->
      <rect x="102" y="64" width="20" height="14" rx="2" fill="var(--panel-soft)" stroke="var(--border)" stroke-width="1" />
      <path class="disp-curve" d="M104 75l2.4-4 2.4 3 2.4-6 2.4 4 2.4-2 2.4 4" stroke="var(--art-cyan)" stroke-width="1.6" fill="none" stroke-linecap="round" stroke-linejoin="round" />
    </g>

    <!-- 能量计 -->
    <g v-else stroke-linecap="round" stroke-linejoin="round">
      <!-- 入射激光脉冲与星芒 -->
      <g class="meter-pulse">
        <path d="M16 20 47.5 35.5" stroke="var(--bad)" stroke-width="1.8" />
        <path d="M19 21.5 45 34.4" stroke="var(--art-amber)" stroke-width="1" opacity=".8" />
        <path d="M16 20v-4.4M16 24.4v4.4M12 20h-4.4M20 20h4.4M13.2 17.2l-3-3M18.8 17.2l3-3M13.2 22.8l-3 3M18.8 22.8l3 3" stroke="var(--art-amber)" stroke-width="1.1" opacity=".85" />
        <circle cx="16" cy="20" r="1.3" fill="var(--art-coral)" />
      </g>

      <!-- ES220C 热释电探头 -->
      <circle cx="58" cy="46" r="15" fill="var(--panel)" stroke="var(--accent-text)" stroke-width="1.7" />
      <path d="M58 31v-2.6M67.4 34.6l1.8-1.8M70 44h2.6M67.4 57.4l1.8 1.8M58 61v2.6M48.6 57.4l-1.8 1.8M46 44h-2.6M48.6 34.6l-1.8-1.8" stroke="var(--border)" stroke-width="1.2" opacity=".9" />
      <circle class="meter-ring" cx="58" cy="46" r="10.4" fill="none" stroke="var(--art-amber)" stroke-width="1.5" />
      <circle cx="58" cy="46" r="5.2" fill="var(--art-amber)" fill-opacity=".18" stroke="var(--art-amber)" stroke-width="1.4" />
      <path d="M58 42.6v6.8M54.6 46h6.8" stroke="var(--art-coral)" stroke-width="1.2" />

      <!-- 探头支架 -->
      <path d="M58 61v6" stroke="var(--border)" stroke-width="1.5" />
      <path d="M48 69.5h20" stroke="var(--border)" stroke-width="1.6" />
      <path d="M52 73h12" stroke="var(--border)" stroke-width="1.2" opacity=".75" />

      <!-- 屏蔽信号线 -->
      <g class="meter-signal">
        <path d="M71.5 51.5c7.4 2 11.6 6 13.8 10.2" stroke="var(--art-cyan)" stroke-width="1.5" />
        <rect x="84.6" y="60.6" width="5.4" height="4.6" rx="1.2" fill="var(--panel)" stroke="var(--art-cyan)" stroke-width="1.2" />
        <path d="M90 65.2 92.5 67.8" stroke="var(--art-cyan)" stroke-width="1.4" />
      </g>

      <!-- PM100USB 采集模块 -->
      <rect x="92" y="66" width="28" height="15" rx="3" fill="var(--panel)" stroke="var(--art-violet)" stroke-width="1.6" />
      <circle class="meter-led" cx="96.5" cy="69.5" r="1.3" fill="var(--good)" />
      <path d="M95 77.5h12" stroke="var(--border)" stroke-width="1.1" opacity=".8" />
      <rect x="120" y="69.5" width="5.5" height="8" rx="1.2" fill="var(--panel)" stroke="var(--border)" stroke-width="1.3" />
      <path d="M122 72h2M122 75h2" stroke="var(--border)" stroke-width="1" opacity=".8" />

      <!-- 逐发脉冲能量读数柱 -->
      <path d="M93 35h29" stroke="var(--border)" stroke-width="1.2" />
      <rect class="meter-bar meter-bar-1" x="94.5" y="24" width="5" height="11" rx="1.5" fill="var(--good)" />
      <rect class="meter-bar meter-bar-2" x="102" y="18" width="5" height="17" rx="1.5" fill="var(--art-amber)" />
      <rect class="meter-bar meter-bar-3" x="109.5" y="27" width="5" height="8" rx="1.5" fill="var(--art-cyan)" />
      <rect class="meter-bar meter-bar-4" x="117" y="21" width="5" height="14" rx="1.5" fill="var(--good)" opacity=".85" />
    </g>
  </svg>
</template>

<style scoped>
.device-art {
  display: block;
  width: 132px;
  height: 94px;
  max-width: 100%;
  color: var(--accent-text);
  --art-blue: #2f6fb0;
  --art-cyan: #0d8ea8;
  --art-violet: #7c5cd6;
  --art-coral: #d0553c;
  --art-amber: #b8801a;
}
.device-art.kind-stage { --device-cycle: 6.6s }
.device-art.kind-spectrometer { --device-cycle: 4.8s }
.device-art.kind-energymeter { --device-cycle: 4.8s }
.device-art.kind-displacement { --device-cycle: 5.2s }
:global(:root[data-theme=dark]) .device-art {
  --art-blue: #7bbdf5;
  --art-cyan: #5fd4e8;
  --art-violet: #a78bfa;
  --art-coral: #ff9d84;
  --art-amber: #f0b95c;
}
@media (max-width: 520px) {
  .device-art { width: 104px; height: 74px }
}

/* 位移平台：Y 轴承载组水平移动 */
.stage-y-group { animation: stage-y var(--device-cycle) ease-in-out infinite; }
@keyframes stage-y {
  0%, 4% { transform: translateX(0); }
  16% { transform: translateX(10px); }
  22% { transform: translateX(10px); }
  34% { transform: translateX(-8px); }
  43%, 100% { transform: translateX(0); }
}

/* 位移平台：X 轴承载组垂直微移 */
.stage-x-group { animation: stage-x var(--device-cycle) ease-in-out infinite; }
@keyframes stage-x {
  0%, 13% { transform: translateY(0); }
  20% { transform: translateY(-2.5px); }
  30% { transform: translateY(2px); }
  38%, 100% { transform: translateY(0); }
}

/* 位移平台：X 电机转轴旋转 */
.stage-x-motor {
  transform-box: fill-box;
  transform-origin: center;
  animation: stage-motor var(--device-cycle) linear infinite;
}
@keyframes stage-motor {
  0%, 4% { transform: rotate(0deg); }
  43% { transform: rotate(360deg); }
  100% { transform: rotate(360deg); }
}

/* 位移平台：Y 电机指示微闪 */
.stage-y-motor { animation: stage-y-motor var(--device-cycle) ease-in-out infinite; }
@keyframes stage-y-motor {
  0%, 4%, 43%, 100% { opacity: 1; }
  15% { opacity: .4; }
  25% { opacity: 1; }
}

/* 位移平台：限位点微亮 */
.stage-limit {
  transform-box: fill-box;
  transform-origin: center;
  animation: stage-limit var(--device-cycle) ease-in-out infinite;
}
@keyframes stage-limit {
  0%, 28%, 38%, 100% { transform: scale(1); }
  33% { transform: scale(1.3); }
}
.stage-limit-left { animation-name: stage-limit-left; }
@keyframes stage-limit-left {
  0%, 28%, 38%, 100% { transform: scale(1); }
  33% { transform: scale(1.3); }
}
.stage-limit-right { animation-name: stage-limit-right; }
@keyframes stage-limit-right {
  0%, 10%, 20%, 100% { transform: scale(1); }
  15% { transform: scale(1.3); }
}

/* ===== 光谱仪因果动画（4.8s 周期） ===== */

/* 光纤入射脉冲：10%~18% 亮起 */
.spec-fiber { animation: spec-fiber var(--device-cycle) ease-in-out infinite; }
@keyframes spec-fiber {
  0%, 9%, 27%, 100% { filter: brightness(1); }
  14% { filter: brightness(1.9); }
}

/* 准直光路：14%~22% 亮起 */
.spec-collimator { animation: spec-collimator var(--device-cycle) ease-in-out infinite; }
@keyframes spec-collimator {
  0%, 13%, 27%, 100% { filter: brightness(1); }
  19% { filter: brightness(1.9); }
}

/* 四色色散光束：22%~38% 从光栅射向 CCD */
.spec-dispersion path {
  stroke-dasharray: 100 100;
  stroke-dashoffset: 100;
  opacity: 0;
  animation: spec-dispersion var(--device-cycle) ease-in-out infinite;
}
.spec-dispersion path:nth-child(2) { animation-delay: .06s }
.spec-dispersion path:nth-child(3) { animation-delay: .12s }
.spec-dispersion path:nth-child(4) { animation-delay: .18s }
@keyframes spec-dispersion {
  0%, 21%, 39%, 100% { opacity: 0; stroke-dashoffset: 100; }
  28% { opacity: 1; stroke-dashoffset: 0; }
  38% { opacity: 1; stroke-dashoffset: 0; }
  39% { opacity: 0; stroke-dashoffset: 0; }
}

/* LIBS 发射谱：34%~62% 从左到右逐峰绘制，62%~84% 停留，84%~96% 淡出 */
.spec-scan {
  stroke-dasharray: 100 100;
  stroke-dashoffset: 100;
  opacity: 0;
  animation: spec-scan var(--device-cycle) ease-in-out infinite;
}
@keyframes spec-scan {
  0%, 33% { opacity: 0; stroke-dashoffset: 100; }
  34% { opacity: 1; stroke-dashoffset: 100; }
  62% { opacity: 1; stroke-dashoffset: 0; }
  84% { opacity: 1; stroke-dashoffset: 0; }
  96% { opacity: 0; stroke-dashoffset: 100; }
  100% { opacity: 0; stroke-dashoffset: 100; }
}

/* 红色标峰针：34% 前隐藏，48% 弹出轻闪，96% 淡出 */
.spec-marker {
  transform-box: fill-box;
  transform-origin: center;
  opacity: 0;
  transform: scaleY(0);
  animation: spec-marker var(--device-cycle) ease-in-out infinite;
}
@keyframes spec-marker {
  0%, 33% { opacity: 0; transform: scaleY(0); }
  48% { opacity: 1; transform: scaleY(1); }
  50% { opacity: .5; transform: scaleY(1.35); }
  52% { opacity: 1; transform: scaleY(1); }
  84% { opacity: 1; transform: scaleY(1); }
  96% { opacity: 0; transform: scaleY(0); }
  100% { opacity: 0; transform: scaleY(0); }
}

/* ===== 能量计因果动画（4.8s 周期） ===== */

/* 激光脉冲：12%~28% 打出，28% 后熄灭（脉冲而非常亮） */
.meter-pulse {
  opacity: 0;
  animation: meter-pulse var(--device-cycle) ease-in-out infinite;
}
@keyframes meter-pulse {
  0%, 11%, 29%, 100% { opacity: 0; }
  18% { opacity: 1; }
  24% { opacity: 1; }
  28% { opacity: 0; }
}

/* ES220C 探头内环：20%~34% 扩张脉冲 */
.meter-ring {
  transform-box: fill-box;
  transform-origin: center;
  animation: meter-ring var(--device-cycle) ease-in-out infinite;
}
@keyframes meter-ring {
  0%, 19%, 35%, 100% { transform: scale(1); }
  27% { transform: scale(1.18); }
}

/* 屏蔽信号线：28%~44% 青色脉冲推进 */
.meter-signal { animation: meter-signal var(--device-cycle) ease-in-out infinite; }
@keyframes meter-signal {
  0%, 27%, 45%, 100% { filter: brightness(1); }
  36% { filter: brightness(1.8); }
}

/* 绿色 LED：28%~44% 闪亮 */
.meter-led { animation: meter-led var(--device-cycle) ease-in-out infinite; }
@keyframes meter-led {
  0%, 27%, 45%, 100% { opacity: 1; }
  36% { opacity: .35; }
}

/* 能量读数柱：0%~12% 待机基线，36%~78% 拔地而起波动，78%~94% 回落 */
.meter-bar {
  transform-box: fill-box;
  transform-origin: center bottom;
  opacity: .35;
  transform: scaleY(.1);
  animation: meter-bar var(--device-cycle) ease-in-out infinite;
}
@keyframes meter-bar {
  0%, 11% { opacity: .35; transform: scaleY(.1); }
  36% { opacity: 1; transform: scaleY(.1); }
  42% { opacity: 1; transform: scaleY(1.15); }
  48% { opacity: 1; transform: scaleY(.95); }
  54% { opacity: 1; transform: scaleY(1.08); }
  60% { opacity: 1; transform: scaleY(1); }
  78% { opacity: 1; transform: scaleY(1); }
  94% { opacity: .35; transform: scaleY(.1); }
  100% { opacity: .35; transform: scaleY(.1); }
}
.meter-bar-2 { animation-delay: .08s }
.meter-bar-3 { animation-delay: .16s }
.meter-bar-4 { animation-delay: .24s }

/* ===== 位移传感器因果动画（5.2s 周期） ===== */

/* 激光发射窗口：8%~16% 亮起 */
.disp-emitter { animation: disp-emitter var(--device-cycle) ease-in-out infinite; }
@keyframes disp-emitter {
  0%, 7%, 17%, 100% { filter: brightness(1); }
  12% { filter: brightness(2.1); }
}

/* 向下测量激光束：10%~26% 射出打向目标 */
.disp-beam { animation: disp-beam var(--device-cycle) ease-in-out infinite; }
@keyframes disp-beam {
  0%, 9%, 27%, 100% { opacity: 0; }
  16% { opacity: 1; }
  24% { opacity: 1; }
  27% { opacity: 0; }
}

/* 被测目标微动表面：18%~34% 上下微移 */
.disp-target { transform-box: fill-box; transform-origin: center; animation: disp-target var(--device-cycle) ease-in-out infinite; }
@keyframes disp-target {
  0%, 17%, 35%, 100% { transform: translateY(0); }
  24% { transform: translateY(1.6px); }
  30% { transform: translateY(-1.2px); }
}

/* 反射光：26%~42% 沿三角测距角返回 */
.disp-return { animation: disp-return var(--device-cycle) ease-in-out infinite; }
@keyframes disp-return {
  0%, 25%, 43%, 100% { opacity: 0; }
  34% { opacity: 1; }
  42% { opacity: 1; }
  43% { opacity: 0; }
}

/* 信号线：34%~50% 青色脉冲推进 */
.disp-signal { animation: disp-signal var(--device-cycle) ease-in-out infinite; }
@keyframes disp-signal {
  0%, 33%, 51%, 100% { filter: brightness(1); }
  42% { filter: brightness(1.8); }
}

/* 采集盒 LED：34%~50% 闪亮 */
.disp-led { animation: disp-led var(--device-cycle) ease-in-out infinite; }
@keyframes disp-led {
  0%, 33%, 51%, 100% { opacity: 1; }
  42% { opacity: .35; }
}

/* 迷你实时距离曲线：48%~76% 从左到右绘制，76%~92% 停留，92%~100% 淡出 */
.disp-curve {
  stroke-dasharray: 100 100;
  stroke-dashoffset: 100;
  opacity: 0;
  animation: disp-curve var(--device-cycle) ease-in-out infinite;
}
@keyframes disp-curve {
  0%, 47% { opacity: 0; stroke-dashoffset: 100; }
  48% { opacity: 1; stroke-dashoffset: 100; }
  76% { opacity: 1; stroke-dashoffset: 0; }
  92% { opacity: 1; stroke-dashoffset: 0; }
  100% { opacity: 0; stroke-dashoffset: 100; }
}

/* ===== 减少动态：静态展示完整清晰 ===== */
@media (prefers-reduced-motion: reduce) {
  .stage-y-group, .stage-x-group, .stage-x-motor, .stage-y-motor,
  .stage-limit-left, .stage-limit-right { animation: none !important; }
  .spec-fiber, .spec-collimator { animation: none !important; filter: brightness(1.5); }
  .spec-dispersion path { animation: none !important; opacity: 1; stroke-dashoffset: 0; }
  .spec-scan { animation: none !important; opacity: 1; stroke-dashoffset: 0; }
  .spec-marker { animation: none !important; opacity: 1; transform: scaleY(1); }
  .meter-pulse { animation: none !important; opacity: 1; }
  .meter-ring { animation: none !important; transform: scale(1.1); }
  .meter-signal { animation: none !important; filter: brightness(1.5); }
  .meter-led { animation: none !important; opacity: 1; }
  .meter-bar, .meter-bar-2, .meter-bar-3, .meter-bar-4 { animation: none !important; opacity: 1; transform: scaleY(1); }
  .disp-beam, .disp-return, .disp-target, .disp-signal, .disp-curve, .disp-emitter, .disp-led { animation: none !important; }
  .disp-beam { opacity: 1; }
  .disp-return { opacity: 1; }
  .disp-target { transform: none; }
  .disp-curve { stroke-dashoffset: 0; opacity: 1; }
}
</style>
