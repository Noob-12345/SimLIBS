import vue from '@vitejs/plugin-vue'

// 测试专用构建配置：仅用于验证 fixture 可打包/可路由（npm run build 不会使用它）。
export default {
  plugins: [vue()],
  build: {
    outDir: 'test-dist/workbench-responsive',
    emptyOutDir: true,
    rollupOptions: { input: 'test/workbench-responsive/index.html' },
  },
}
