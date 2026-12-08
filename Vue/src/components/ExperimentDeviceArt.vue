<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ kind: 'stage' | 'spectrometer' | 'energymeter' }>()

const meta = computed(() => {
  if (props.kind === 'stage') return { title: '二维位移平台草图', desc: 'DFJZH9030 正交 X/Y 双导轨滑台：步进电机、精密载物台与四向移动准星' }
  if (props.kind === 'spectrometer') return { title: '光谱仪草图', desc: 'Avantes AvaSpec 剖面：光纤探头经准直镜与衍射光栅分光，四色光束射向线阵 CCD' }
  return { title: '能量计草图', desc: 'Thorlabs PM100USB 与 ES220C：激光脉冲射入热释电探头，信号线接入 USB 采集模块' }
})
</script>

<template>
  <svg
    class="device-art"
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

      <!-- Y 轴移动副 -->
      <rect x="61" y="55" width="22" height="7" rx="2" fill="var(--good)" fill-opacity=".2" stroke="var(--good)" stroke-width="1.4" />

      <!-- X 轴垂直导轨 -->
      <rect x="66" y="37" width="12" height="19" rx="3" fill="var(--panel)" stroke="var(--border)" stroke-width="1.6" />
      <path d="M72 40v13" stroke="var(--art-blue)" stroke-width="1.1" opacity=".45" />

      <!-- X 轴移动副 -->
      <rect x="60" y="30" width="24" height="7" rx="2" fill="var(--good)" fill-opacity=".2" stroke="var(--good)" stroke-width="1.4" />

      <!-- 顶面精密载物台 -->
      <rect x="44" y="12" width="56" height="18" rx="3" fill="var(--panel)" stroke="var(--accent-text)" stroke-width="1.7" />
      <rect x="47" y="14.5" width="50" height="13" rx="2" stroke="var(--border)" stroke-width="1" opacity=".8" />
      <path d="M66.5 21h11M72 15.5v11" stroke="var(--art-blue)" stroke-width="1.2" />
      <path d="M75.2 19.4 77.5 21l-2.3 1.6M68.8 19.4 66.5 21l2.3 1.6M70.4 17.6 72 15.5l1.6 2.1M70.4 24.4 72 26.5l1.6-2.1" stroke="var(--art-blue)" stroke-width="1.2" />
      <circle cx="72" cy="21" r="1.9" fill="var(--panel)" stroke="var(--art-coral)" stroke-width="1.3" />
      <circle cx="72" cy="21" r=".8" fill="var(--art-coral)" />

      <!-- 左侧 X 轴步进电机 -->
      <rect x="14" y="38" width="17" height="24" rx="3" fill="var(--panel)" stroke="var(--art-cyan)" stroke-width="1.6" />
      <circle cx="22.5" cy="44.5" r="3.3" fill="var(--panel)" stroke="var(--art-cyan)" stroke-width="1.4" />
      <path d="M22.5 43v3M21 44.5h3" stroke="var(--art-cyan)" stroke-width="1.1" />
      <path d="M17.5 52h10M17.5 55.4h10M17.5 58.8h10" stroke="var(--border)" stroke-width="1" />

      <!-- 下方 Y 轴步进电机 -->
      <rect x="46" y="76.5" width="26" height="10.5" rx="2.5" fill="var(--panel)" stroke="var(--art-amber)" stroke-width="1.5" />
      <circle cx="63" cy="81.8" r="3.2" fill="var(--panel)" stroke="var(--art-amber)" stroke-width="1.3" />
      <circle cx="63" cy="81.8" r=".9" fill="var(--art-amber)" />
      <path d="M51 76.5v-2.5" stroke="var(--art-amber)" stroke-width="1.3" />

      <!-- 限位开关高亮点（置于最上层，避免被导线遮盖） -->
      <circle cx="33.6" cy="68.5" r="2.1" fill="var(--art-coral)" stroke="var(--panel)" stroke-width=".8" />
      <circle cx="110.4" cy="68.5" r="2.1" fill="var(--art-amber)" stroke="var(--panel)" stroke-width=".8" />
    </g>

    <!-- 光谱仪 -->
    <g v-else-if="kind === 'spectrometer'" stroke-linecap="round" stroke-linejoin="round">
      <!-- 弯曲光纤探头 -->
      <path d="M10 68c9-.6 13.4-5.4 15.6-11 1.8-4.6 4.4-8.4 8.4-9.6" stroke="var(--accent-text)" stroke-width="1.7" />
      <circle cx="10" cy="68" r="1.6" fill="var(--art-cyan)" />

      <!-- SMA 接口 -->
      <rect x="34" y="45" width="8" height="9" rx="1.6" fill="var(--panel)" stroke="var(--accent-text)" stroke-width="1.4" />
      <path d="M36.4 47v5M39.6 47v5" stroke="var(--border)" stroke-width="1" opacity=".9" />

      <!-- 机箱剖面 -->
      <rect x="41" y="19" width="71" height="45" rx="4.5" fill="var(--panel)" stroke="var(--accent-text)" stroke-width="1.7" />

      <!-- 准直镜与入射光 -->
      <path d="M41 47.5h9" stroke="var(--art-cyan)" stroke-width="1.5" />
      <path d="M52 36.5v13" stroke="var(--art-cyan)" stroke-width="1.5" />
      <path d="M52 36.5q6.2 6.5 0 13" stroke="var(--art-cyan)" stroke-width="1.6" />
      <path d="M52 43 74 50" stroke="var(--art-cyan)" stroke-width="1.4" opacity=".9" />

      <!-- 衍射光栅 -->
      <path d="M74 54 84 37" stroke="var(--accent-text)" stroke-width="1.8" />
      <path d="M76.6 50.2l2.4-4M79.4 45.8l2.4-4M82.2 41.4l2.4-4" stroke="var(--accent-text)" stroke-width="1" opacity=".7" />

      <!-- 四色色散光束 -->
      <path d="M79 45.5 103 27" stroke="var(--art-violet)" stroke-width="1.6" />
      <path d="M79 45.5 103 34.5" stroke="var(--art-blue)" stroke-width="1.6" />
      <path d="M79 45.5 103 42" stroke="var(--good)" stroke-width="1.6" />
      <path d="M79 45.5 103 49.5" stroke="var(--art-amber)" stroke-width="1.6" />

      <!-- 线阵 CCD -->
      <rect x="103" y="24" width="6.5" height="32" rx="2" fill="var(--panel)" stroke="var(--good)" stroke-width="1.5" />
      <path d="M104.8 28v2M104.8 32v2M104.8 36v2M104.8 40v2M104.8 44v2M104.8 48v2M104.8 52v2" stroke="var(--good)" stroke-width="1" opacity=".8" />

      <!-- LIBS 发射谱显示窗 -->
      <rect x="44" y="66" width="66" height="17" rx="3" fill="var(--panel-soft)" stroke="var(--border)" stroke-width="1.2" />
      <path d="M48 80h58" stroke="var(--border)" stroke-width="1" opacity=".65" />
      <path
        d="M48 79h3l1.4-6.6 1.4 6.6h2.8l1.4-10.4 1.4 10.4h2.8l1.4-4.6 1.4 4.6h2.8l1.4-8.4 1.4 8.4h2.8l1.4-3.2 1.4 3.2h2.8l1.4-7.8 1.4 7.8h2.8l1.4-2.8 1.4 2.8h2.8l1.4-5.6 1.4 5.6h2.8l1.4-1.8 1.4 1.8"
        stroke="var(--good)"
        stroke-width="1.7"
      />
      <path d="M61 79v-10" stroke="var(--art-coral)" stroke-width="1.3" />
      <circle cx="61" cy="69" r="1" fill="var(--art-coral)" />
    </g>

    <!-- 能量计 -->
    <g v-else stroke-linecap="round" stroke-linejoin="round">
      <!-- 入射激光脉冲与星芒 -->
      <path d="M16 20 47.5 35.5" stroke="var(--bad)" stroke-width="1.8" />
      <path d="M19 21.5 45 34.4" stroke="var(--art-amber)" stroke-width="1" opacity=".8" />
      <path
        d="M16 20v-4.4M16 24.4v4.4M12 20h-4.4M20 20h4.4M13.2 17.2l-3-3M18.8 17.2l3-3M13.2 22.8l-3 3M18.8 22.8l3 3"
        stroke="var(--art-amber)"
        stroke-width="1.1"
        opacity=".85"
      />
      <circle cx="16" cy="20" r="1.3" fill="var(--art-coral)" />

      <!-- ES220C 热释电探头 -->
      <circle cx="58" cy="46" r="15" fill="var(--panel)" stroke="var(--accent-text)" stroke-width="1.7" />
      <path
        d="M58 31v-2.6M67.4 34.6l1.8-1.8M70 44h2.6M67.4 57.4l1.8 1.8M58 61v2.6M48.6 57.4l-1.8 1.8M46 44h-2.6M48.6 34.6l-1.8-1.8"
        stroke="var(--border)"
        stroke-width="1.2"
        opacity=".9"
      />
      <circle cx="58" cy="46" r="10.4" fill="none" stroke="var(--art-amber)" stroke-width="1.5" />
      <circle cx="58" cy="46" r="5.2" fill="var(--art-amber)" fill-opacity=".18" stroke="var(--art-amber)" stroke-width="1.4" />
      <path d="M58 42.6v6.8M54.6 46h6.8" stroke="var(--art-coral)" stroke-width="1.2" />

      <!-- 探头支架 -->
      <path d="M58 61v6" stroke="var(--border)" stroke-width="1.5" />
      <path d="M48 69.5h20" stroke="var(--border)" stroke-width="1.6" />
      <path d="M52 73h12" stroke="var(--border)" stroke-width="1.2" opacity=".75" />

      <!-- 屏蔽信号线 -->
      <path d="M71.5 51.5c7.4 2 11.6 6 13.8 10.2" stroke="var(--art-cyan)" stroke-width="1.5" />
      <rect x="84.6" y="60.6" width="5.4" height="4.6" rx="1.2" fill="var(--panel)" stroke="var(--art-cyan)" stroke-width="1.2" />
      <path d="M90 65.2 92.5 67.8" stroke="var(--art-cyan)" stroke-width="1.4" />

      <!-- PM100USB 采集模块 -->
      <rect x="92" y="66" width="28" height="15" rx="3" fill="var(--panel)" stroke="var(--art-violet)" stroke-width="1.6" />
      <circle cx="96.5" cy="69.5" r="1.3" fill="var(--good)" />
      <path d="M95 77.5h12" stroke="var(--border)" stroke-width="1.1" opacity=".8" />
      <rect x="120" y="69.5" width="5.5" height="8" rx="1.2" fill="var(--panel)" stroke="var(--border)" stroke-width="1.3" />
      <path d="M122 72h2M122 75h2" stroke="var(--border)" stroke-width="1" opacity=".8" />

      <!-- 逐发脉冲能量读数柱 -->
      <path d="M93 35h29" stroke="var(--border)" stroke-width="1.2" />
      <rect x="94.5" y="24" width="5" height="11" rx="1.5" fill="var(--good)" />
      <rect x="102" y="18" width="5" height="17" rx="1.5" fill="var(--art-amber)" />
      <rect x="109.5" y="27" width="5" height="8" rx="1.5" fill="var(--art-cyan)" />
      <rect x="117" y="21" width="5" height="14" rx="1.5" fill="var(--good)" opacity=".85" />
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
</style>

