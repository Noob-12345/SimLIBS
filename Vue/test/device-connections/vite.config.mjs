 import vue from '@vitejs/plugin-vue'

 // 测试专用构建配置：仅用于验证 fixture 可打包（npm run build 不会使用它）。
 export default {
   plugins: [vue()],
   build: {
     outDir: 'test-dist/device-connections',
     emptyOutDir: true,
     rollupOptions: { input: 'test/device-connections/index.html' },
   },
 }
