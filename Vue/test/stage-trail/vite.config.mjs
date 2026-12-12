import vue from '@vitejs/plugin-vue'
export default {
  plugins: [vue()],
  resolve: { alias: { vue: 'vue/dist/vue.esm-bundler.js' } },
  build: {
    lib: { entry: 'test/stage-trail/entry.mjs', formats: ['es'], fileName: 'stage-trail-test' },
    outDir: 'test-dist',
    minify: false,
    rollupOptions: { external: ['jsdom'] },
  },
}
