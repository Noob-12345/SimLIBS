<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { isTauri } from '@tauri-apps/api/core'
import { open } from '@tauri-apps/plugin-dialog'
import { runtime, recheckRuntime, openRuntimeDiagnostics } from '../lib/backend'
import {
  state, ensureExperimentConnected, saveStageParams,
  refreshSpectrometerConfig, saveSpectrometerConfig,
  refreshEnergymeterConfig, saveEnergymeterConfig,
} from '../lib/experiment'
import { request } from '../lib/backend'
import { displacementDraft, saveDisplacementConfig } from '../lib/experimentDisplacement'
import AppIcon from './AppIcon.vue'

interface DeviceConfigFile {
  id: string
  category: 'avantes' | 'thorlabs' | 'simlibs'
  name: string
  path: string
  ext: string
  size: number
  mtime: string
}

interface ScanResult {
  settings: { avantes_ini_dir: string | null; thorlabs_config_dir: string | null }
  simlibs_data_dir: string
  searched_dirs: { avantes: string[]; thorlabs: string[] }
  files: DeviceConfigFile[]
}

const scanResult = ref<ScanResult | null>(null)
const scanning = ref(false)
const previewId = ref<string | null>(null)
const previewContent = ref<{ content: string; truncated: boolean; name: string; path: string } | null>(null)
const avantesIniDir = ref('')
const thorlabsConfigDir = ref('')
const desktopHost = isTauri()

const stageDiagnostic = computed(() => runtime.report?.experiment?.stage ?? null)
const spectrometerDiagnostic = computed(() => runtime.report?.experiment?.spectrometer ?? null)
const energymeterDiagnostic = computed(() => runtime.report?.experiment?.energymeter ?? null)
const displacementDiagnostic = computed(() => runtime.report?.experiment?.displacement ?? null)

const avantesFiles = computed(() => scanResult.value?.files.filter(f => f.category === 'avantes') ?? [])
const thorlabsFiles = computed(() => scanResult.value?.files.filter(f => f.category === 'thorlabs') ?? [])
const simlibsFiles = computed(() => scanResult.value?.files.filter(f => f.category === 'simlibs') ?? [])

const hasAvantesIni = computed(() => avantesFiles.value.some(f => f.ext === '.ini'))

async function doScan() {
  scanning.value = true
  try {
    const result = await request<ScanResult>('/experiment/device-configs')
    scanResult.value = result
    avantesIniDir.value = result.settings.avantes_ini_dir ?? ''
    thorlabsConfigDir.value = result.settings.thorlabs_config_dir ?? ''
  } catch (e) {
    console.warn('scan failed', e)
  } finally {
    scanning.value = false
  }
}

async function saveAvantesDir() {
  const path = avantesIniDir.value.trim()
  await request('/experiment/device-configs', { avantes_ini_dir: path || null })
  await doScan()
}

async function saveThorlabsDir() {
  const path = thorlabsConfigDir.value.trim()
  await request('/experiment/device-configs', { thorlabs_config_dir: path || null })
  await doScan()
}

function resetAvantesDir() {
  avantesIniDir.value = ''
  void saveAvantesDir()
}

async function chooseDll(target: 'stage' | 'spectrometer' | 'energymeter') {
  if (!desktopHost) return
  try {
    const path = await open({ directory: false, multiple: false, title: '选择 DLL 文件', filters: [{ name: 'DLL', extensions: ['dll'] }] })
    if (typeof path === 'string' && path.trim()) {
      if (target === 'stage') state.dllPath = path
      else if (target === 'spectrometer') state.spectrometerDllPath = path
      else state.energymeterDllPath = path
    }
  } catch (e) {
    console.warn('choose dll failed', e)
  }
}

async function chooseAvantesDir() {
  if (!desktopHost) return
  try {
    const path = await open({ directory: true, multiple: false, title: '选择 Avantes INI 目录' })
    if (typeof path === 'string' && path.trim()) avantesIniDir.value = path
  } catch (e) {
    console.warn('choose dir failed', e)
  }
}

async function chooseThorlabsDir() {
  if (!desktopHost) return
  try {
    const path = await open({ directory: true, multiple: false, title: '选择 Thorlabs 配置目录' })
    if (typeof path === 'string' && path.trim()) thorlabsConfigDir.value = path
  } catch (e) {
    console.warn('choose dir failed', e)
  }
}

async function saveStageDll() {
  await saveStageParams()
  await ensureExperimentConnected()
}

function clearStageDll() {
  state.dllPath = ''
  void saveStageDll()
}

async function saveSpectrometerDll() {
  await saveSpectrometerConfig()
}

function clearSpectrometerDll() {
  state.spectrometerDllPath = ''
  void saveSpectrometerDll()
}

async function saveEnergymeterDll() {
  await saveEnergymeterConfig()
}

async function saveDisplacementPort() {
  await saveDisplacementConfig({ port: displacementDraft.port })
  await recheckRuntime()
}

function clearDisplacementPort() {
  displacementDraft.port = ''
  void saveDisplacementPort()
}

function clearEnergymeterDll() {
  state.energymeterDllPath = ''
  void saveEnergymeterDll()
}

async function openPreview(file: DeviceConfigFile) {
  try {
    const result = await request<{ content: string; truncated: boolean; name: string; path: string }>(
      '/experiment/device-configs/preview?id=' + encodeURIComponent(file.id)
    )
    previewId.value = file.id
    previewContent.value = result
  } catch (e) {
    console.warn('preview failed', e)
  }
}

function closePreview() {
  previewId.value = null
  previewContent.value = null
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return bytes + ' B'
  if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KB'
  return (bytes / 1048576).toFixed(1) + ' MB'
}

function deviceState(device: { state: string } | null): string {
  if (!device || runtime.checking) return '未知'
  if (device.state === 'ok') return '正常'
  if (device.state === 'error') return '异常'
  if (device.state === 'warning') return '占用'
  return '未检测'
}

onMounted(async () => {
  await ensureExperimentConnected()
  void refreshSpectrometerConfig().catch(() => {})
  void refreshEnergymeterConfig().catch(() => {})
  await doScan()
})
</script>

<template>
  <section class="panel settings-section device-settings">
    <div class="panel-heading">
    <div><h2>实验设备连接、驱动与 INI 管理</h2><p class="hint">集中管理四台实验设备的连接状态、驱动 DLL 路径与设备 INI / 用户配置文件。</p></div>
      <AppIcon name="cpu" :size="22" />
    </div>

    <!-- 区块 A：设备连接状态总览 -->
    <div class="settings-section-title"><h3>设备连接状态总览</h3></div>
    <div class="device-status-grid">
      <div class="device-status-card" :data-state="stageDiagnostic?.state ?? 'unknown'">
        <span class="device-status-name">位移平台 DFJZH9030</span>
        <span class="device-status-label" :class="stageDiagnostic?.state">{{ deviceState(stageDiagnostic) }}</span>
      </div>
      <div class="device-status-card" :data-state="spectrometerDiagnostic?.state ?? 'unknown'">
        <span class="device-status-name">光谱仪 Avantes</span>
        <span class="device-status-label" :class="spectrometerDiagnostic?.state">{{ deviceState(spectrometerDiagnostic) }}</span>
      </div>
      <div class="device-status-card" :data-state="energymeterDiagnostic?.state ?? 'unknown'">
        <span class="device-status-name">能量计 Thorlabs PM100USB</span>
        <span class="device-status-label" :class="energymeterDiagnostic?.state">{{ deviceState(energymeterDiagnostic) }}</span>
      </div>
      <div class="device-status-card" :data-state="displacementDiagnostic?.state ?? 'unknown'">
        <span class="device-status-name">位移传感器 松下 HG-C1100</span>
        <span class="device-status-label" :class="displacementDiagnostic?.state">{{ deviceState(displacementDiagnostic) }}</span>
      </div>
    </div>
    <div class="backend-action">
      <button class="btn" :disabled="runtime.checking" @click="void recheckRuntime()">重新检测全部设备</button>
      <button class="btn" @click="openRuntimeDiagnostics()">打开运行诊断</button>
    </div>

    <!-- 区块 B：设备驱动 DLL 路径管理 -->
    <div class="settings-section-title"><h3>设备驱动 DLL 路径管理</h3></div>
    <div class="dll-config-list">
      <div class="dll-config-row">
        <div class="dll-config-label">位移平台驱动（dfjzh9030dll.dll）</div>
        <div class="input-with-action">
          <input v-model="state.dllPath" type="text" placeholder="留空自动检测 dfjzh9030dll.dll" aria-label="位移平台 DLL 路径" />
          <button type="button" class="field-action-btn" title="选择 DLL 文件" aria-label="选择位移平台 DLL" :disabled="!desktopHost" @click="chooseDll('stage')"><AppIcon name="file" :size="16" /></button>
        </div>
        <div class="dll-config-actions">
          <button class="btn sm" :disabled="state.busy" @click="saveStageDll">保存并连接</button>
          <button class="btn sm" @click="clearStageDll">清空</button>
        </div>
      </div>
      <div class="dll-config-row">
        <div class="dll-config-label">光谱仪驱动（avaspecx64.dll / avaspec.dll）</div>
        <div class="input-with-action">
          <input v-model="state.spectrometerDllPath" type="text" placeholder="留空自动检测 avaspecx64.dll / avaspec.dll（AvaSoft 8 / SDK）" aria-label="光谱仪 DLL 路径" />
          <button type="button" class="field-action-btn" title="选择 DLL 文件" aria-label="选择光谱仪 DLL" :disabled="!desktopHost" @click="chooseDll('spectrometer')"><AppIcon name="file" :size="16" /></button>
        </div>
        <div class="dll-config-actions">
          <button class="btn sm" :disabled="state.busy" @click="saveSpectrometerDll">保存并检测</button>
          <button class="btn sm" @click="clearSpectrometerDll">清空</button>
        </div>
      </div>
      <div class="dll-config-row">
          <div class="dll-config-label">能量计驱动（TLPMX_64.dll / TLPM_64.dll / TLPMX_32.dll / TLPM_32.dll）</div>
        <div class="input-with-action">
            <input v-model="state.energymeterDllPath" type="text" placeholder="留空自动检测 TLPMX_64.dll / TLPM_64.dll / TLPMX_32.dll / TLPM_32.dll（Thorlabs OPM）" aria-label="能量计 DLL 路径" />
          <button type="button" class="field-action-btn" title="选择 DLL 文件" aria-label="选择能量计 DLL" :disabled="!desktopHost" @click="chooseDll('energymeter')"><AppIcon name="file" :size="16" /></button>
        </div>
        <div class="dll-config-actions">
          <button class="btn sm" :disabled="state.busy" @click="saveEnergymeterDll">保存并检测</button>
          <button class="btn sm" @click="clearEnergymeterDll">清空</button>
        </div>
      </div>
      <div class="dll-config-row">
        <div class="dll-config-label">位移传感器默认串口（USB DAQ-280G）</div>
        <div class="input-with-action">
          <input v-model="displacementDraft.port" type="text" placeholder="留空自动检测 COM 端口" aria-label="位移传感器默认串口" />
        </div>
        <div class="dll-config-actions">
          <button class="btn sm" :disabled="state.busy" @click="saveDisplacementPort">保存并检测</button>
          <button class="btn sm" @click="clearDisplacementPort">清空</button>
        </div>
      </div>
    </div>

    <!-- 区块 C：设备 INI 与用户配置文件管理 -->
    <div class="settings-section-title"><h3>设备 INI 与用户配置文件管理</h3></div>
    <label class="field">Avantes 用户配置 / INI 目录
      <div class="input-with-action">
        <input v-model="avantesIniDir" type="text" placeholder="留空自动扫描 C:\Users\<用户>\Avantes、AvaSoft8 等目录" aria-label="Avantes INI 目录" />
        <button type="button" class="field-action-btn" title="选择 Avantes INI 目录" aria-label="选择 Avantes INI 目录" :disabled="!desktopHost" @click="chooseAvantesDir"><AppIcon name="folder" :size="16" /></button>
      </div>
    </label>
    <div class="backend-action">
      <button class="btn sm" :disabled="scanning" @click="saveAvantesDir">保存并重新扫描</button>
      <button class="btn sm" @click="resetAvantesDir">恢复自动扫描</button>
    </div>
    <label class="field">Thorlabs 配置目录（可选）
      <div class="input-with-action">
        <input v-model="thorlabsConfigDir" type="text" placeholder="留空自动扫描 Thorlabs 默认目录" aria-label="Thorlabs 配置目录" />
        <button type="button" class="field-action-btn" title="选择 Thorlabs 配置目录" aria-label="选择 Thorlabs 配置目录" :disabled="!desktopHost" @click="chooseThorlabsDir"><AppIcon name="folder" :size="16" /></button>
      </div>
    </label>
    <div class="backend-action">
      <button class="btn sm" :disabled="scanning" @click="saveThorlabsDir">保存并重新扫描</button>
    </div>

    <div v-if="scanning" class="hint">正在扫描配置目录…</div>
    <div v-if="scanResult && !scanning" class="scan-results">
      <div v-if="avantesFiles.length" class="file-group">
        <div class="file-group-title">Avantes INI（{{ avantesFiles.length }}）</div>
        <div v-for="file in avantesFiles" :key="file.id" class="file-item" @click="openPreview(file)">
          <span class="file-name">{{ file.name }}</span>
          <span class="file-path">{{ file.path }}</span>
          <span class="file-meta">{{ formatSize(file.size) }} · {{ file.mtime.slice(0, 19) }}</span>
        </div>
      </div>
      <div v-if="thorlabsFiles.length" class="file-group">
        <div class="file-group-title">Thorlabs（{{ thorlabsFiles.length }}）</div>
        <div v-for="file in thorlabsFiles" :key="file.id" class="file-item" @click="openPreview(file)">
          <span class="file-name">{{ file.name }}</span>
          <span class="file-path">{{ file.path }}</span>
          <span class="file-meta">{{ formatSize(file.size) }} · {{ file.mtime.slice(0, 19) }}</span>
        </div>
      </div>
      <div v-if="simlibsFiles.length" class="file-group">
        <div class="file-group-title">SimLIBS 本机配置（{{ simlibsFiles.length }}）</div>
        <div v-for="file in simlibsFiles" :key="file.id" class="file-item" @click="openPreview(file)">
          <span class="file-name">{{ file.name }}</span>
          <span class="file-path">{{ file.path }}</span>
          <span class="file-meta">{{ formatSize(file.size) }} · {{ file.mtime.slice(0, 19) }}</span>
        </div>
      </div>
      <div v-if="!hasAvantesIni" class="hint" role="status">未在 C:\Users\<用户>\Avantes 等默认目录发现 .ini 文件，可在上方手动指定目录。</div>
    </div>

    <div v-if="previewContent" class="preview-box">
      <div class="preview-header">
        <strong>{{ previewContent.name }}</strong>
        <span class="hint">{{ previewContent.path }}{{ previewContent.truncated ? '（已截断）' : '' }}</span>
        <button class="btn sm" @click="closePreview">关闭预览</button>
      </div>
      <pre class="preview-content">{{ previewContent.content }}</pre>
    </div>
  </section>
</template>

<style scoped>
.device-settings { margin-top: 16px }
.settings-section-title { margin: 16px 0 8px }
.settings-section-title h3 { font-size: var(--text-body); font-weight: 600; margin: 0 }
.device-status-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin-bottom: 12px }
.device-status-card { display: flex; flex-direction: column; gap: 4px; padding: 10px 12px; border-radius: 8px; border: 1px solid var(--border); background: var(--panel) }
.device-status-card[data-state="ok"] { border-color: color-mix(in srgb, var(--good) 40%, var(--border)) }
.device-status-card[data-state="error"] { border-color: color-mix(in srgb, var(--bad) 40%, var(--border)) }
.device-status-card[data-state="warning"] { border-color: color-mix(in srgb, var(--runtime-warning, #94600d) 40%, var(--border)) }
.device-status-name { font-size: var(--text-meta); color: var(--muted) }
.device-status-label { font-size: var(--text-body); font-weight: 600 }
.device-status-label.ok { color: var(--good) }
.device-status-label.error { color: var(--bad) }
.device-status-label.warning { color: var(--runtime-warning, #94600d) }
.device-status-label.unknown { color: var(--muted) }
.dll-config-list { display: flex; flex-direction: column; gap: 12px }
.dll-config-row { display: flex; flex-direction: column; gap: 6px }
.dll-config-label { font-size: var(--text-meta); color: var(--muted) }
.dll-config-actions { display: flex; gap: 8px }
.scan-results { margin-top: 12px }
.file-group { margin-bottom: 12px }
.file-group-title { font-size: var(--text-meta); font-weight: 600; color: var(--muted); margin-bottom: 6px }
.file-item { display: flex; flex-direction: column; gap: 2px; padding: 8px 10px; border-radius: 6px; border: 1px solid var(--border); cursor: pointer; transition: background .15s ease }
.file-item:hover { background: var(--panel-soft) }
.file-name { font-size: var(--text-body); font-weight: 500 }
.file-path { font-size: var(--text-meta); color: var(--muted); word-break: break-all }
.file-meta { font-size: var(--text-meta); color: var(--muted) }
.preview-box { margin-top: 12px; border: 1px solid var(--border); border-radius: 8px; overflow: hidden }
.preview-header { display: flex; align-items: center; gap: 8px; padding: 8px 12px; border-bottom: 1px solid var(--border); background: var(--panel-soft) }
.preview-header strong { font-size: var(--text-body) }
.preview-header .hint { flex: 1; font-size: var(--text-meta) }
.preview-content { margin: 0; padding: 12px; font-family: var(--mono, monospace); font-size: var(--text-meta); white-space: pre-wrap; word-break: break-all; max-height: 400px; overflow: auto; background: var(--panel) }
</style>
