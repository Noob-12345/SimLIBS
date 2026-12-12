import vue from '@vitejs/plugin-vue'
import { fileURLToPath } from 'node:url'
import { readFileSync } from 'node:fs'
const stubSrc = readFileSync(fileURLToPath(new URL('./coordinatorStub.ts', import.meta.url)), 'utf8')
function stubCoordinator() {
  return {
    name: 'stub-coordinator',
    enforce: 'pre',
    load(id) {
      if (id.replace(/\\\\/g, '/').endsWith('/src/lib/experimentCoordinator.ts')) return stubSrc
      return null
    },
  }
}
export default {
  plugins: [vue(), stubCoordinator()],
  resolve: { alias: [{ find: /^vue$/, replacement: 'vue/dist/vue.esm-bundler.js' }] },
  build: {
    lib: { entry: 'test/avantes-restart/entry.mjs', formats: ['es'], fileName: 'avantes-restart-test' },
    outDir: 'test-dist',
    minify: false,
    rollupOptions: { external: ['jsdom'] },
  },
}
