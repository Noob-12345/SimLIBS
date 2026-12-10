import vue from '@vitejs/plugin-vue'
export default {
  plugins: [vue()],
  build: {
    lib: { entry: 'test/behavior-dismiss/entry.mjs', formats: ['es'], fileName: 'behavior-dismiss-test' },
    outDir: 'test-dist',
    minify: false,
    rollupOptions: { external: ['jsdom'] },
  },
}