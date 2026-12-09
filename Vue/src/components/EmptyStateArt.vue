<template>
  <svg class="empty-art" width="164" height="96" viewBox="0 0 164 96" fill="none" aria-hidden="true">
    <rect x="18" y="10" width="128" height="72" rx="12" fill="var(--panel-soft)" stroke="var(--border)" stroke-width="1.8" />
    <path d="M31 31h102M31 48h102M31 65h102M54 24v46M82 24v46M110 24v46" stroke="var(--border)" stroke-width="1" stroke-dasharray="1 5" stroke-linecap="round" />
    <path d="M30 65h17l7-17 9 17h12l8-36 9 36h12l7-24 9 24h14" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" opacity=".75" pathLength="100" />
    <path class="empty-scan" d="M30 65h17l7-17 9 17h12l8-36 9 36h12l7-24 9 24h14" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" pathLength="100" />
    <rect x="58" y="87" width="48" height="3" rx="1.5" fill="currentColor" opacity=".16" />
    <circle cx="140" cy="16" r="10" fill="var(--panel-overlay,var(--panel))" stroke="var(--border)" stroke-width="1.8" />
    <g class="empty-badge">
      <path d="M137 16h6M140 13v6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
    </g>
  </svg>
</template>
<style scoped>
.empty-art { display: block; max-width: 100%; margin: 0 auto 20px; color: var(--accent-text) }
.empty-scan {
  stroke-dasharray: 26 74;
  stroke-dashoffset: 100;
  opacity: 0;
  animation: empty-scan 6.4s ease-in-out infinite;
}
@keyframes empty-scan {
  0%, 3% { opacity: 0; stroke-dashoffset: 100; }
  5% { opacity: .95; stroke-dashoffset: 100; }
  36% { opacity: .95; stroke-dashoffset: 0; }
  44% { opacity: 0; stroke-dashoffset: 0; }
  100% { opacity: 0; stroke-dashoffset: 0; }
}
.empty-badge {
  transform-box: fill-box;
  transform-origin: center;
  animation: empty-badge 6.4s ease-in-out infinite;
}
@keyframes empty-badge {
  0%, 27% { transform: scale(1); }
  35% { transform: scale(1.12); }
  42% { transform: scale(1); }
  100% { transform: scale(1); }
}
@media (prefers-reduced-motion: reduce) {
  .empty-scan, .empty-badge { animation: none !important; }
}
</style>
