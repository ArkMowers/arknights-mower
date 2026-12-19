<script setup>
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import { useGuiStore } from '@/stores/gui'
import { themeSelectionKey } from '@/composables/themeSelection'
import { interfaceZoomLimits } from '@/composables/interfaceZoom'
import { setSmoothScrollEnabled, smoothScrollEnabled } from '@/utils/smoothScroll'
import SettingsPreviewChoice from '@/components/SettingsPreviewChoice.vue'
import RunningLogLayoutPreference from '@/components/RunningLogLayoutPreference.vue'
import LogBackgroundPreference from '@/components/LogBackgroundPreference.vue'
import SoftwareVersionPreference from '@/components/SoftwareVersionPreference.vue'
import VersionWatermarkPreference from '@/components/VersionWatermarkPreference.vue'
import HalloweenPreference from '@/components/HalloweenPreference.vue'
import SettingsGroup from '../kit/SettingsGroup.vue'
import SettingsNote from '../kit/SettingsNote.vue'
import SettingsRow from '../kit/SettingsRow.vue'
import SunIcon from '@vicons/fluent/es/WeatherSunny24Regular'
import MoonIcon from '@vicons/fluent/es/WeatherMoon24Regular'
import SystemIcon from '@vicons/fluent/es/Desktop24Regular'

// 界面：主题与缩放、运行日志的样子、版本显示与节日装饰，以及桌面窗口的行为。
// 托盘图标保存在配置中；关闭和启动偏好由桌面窗口桥接保存，只在桌面窗口中可以修改。
const config = useConfigStore()
const gui = useGuiStore()
const { theme, webview, runtime_platform } = storeToRefs(config)
const {
  taskQueueDisplay,
  taskQueueDisplaySaving,
  taskQueueDisplayError,
  configurationLayout,
  configurationLayoutSaving,
  configurationLayoutError,
  displayDisabled
} = storeToRefs(gui)
const setTheme = inject(themeSelectionKey, (value) => (theme.value = value))
const android = computed(() => runtime_platform.value === 'android')
const macos = computed(() => runtime_platform.value === 'darwin')

// 平滑滚动只保存在这台电脑的浏览器中，规则见 utils/smoothScroll.js。
const smoothScrolling = ref(smoothScrollEnabled())
watch(smoothScrolling, setSmoothScrollEnabled)

const themeOptions = [
  { value: 'light', label: '亮色', icon: SunIcon },
  { value: 'dark', label: '暗色', icon: MoonIcon },
  { value: 'system', label: '跟随系统', icon: SystemIcon }
]
const taskQueueOptions = [
  { value: 'portraits', label: '头像' },
  { value: 'names', label: '干员名' }
]

const scaleMarks = {}
const labelledScales = [0.5, 1.0, 1.5, 2.0, 3.0]
for (let i = interfaceZoomLimits.min; i <= interfaceZoomLimits.max; i += interfaceZoomLimits.step) {
  scaleMarks[i] = labelledScales.includes(i) ? `${i * 100}%` : ''
}
// 拖动滑块只改草稿，点击应用后才写入配置；外部修改缩放时同步未改动的草稿。
const draftScale = ref(webview.value.scale)
watch(
  () => webview.value.scale,
  (scale, previous) => {
    if (draftScale.value === previous) draftScale.value = scale
  }
)

const hideMacosMenuBar = computed({
  get: () => !webview.value.tray,
  set: (hidden) => (webview.value.tray = !hidden)
})

// 关闭窗口与启动时窗口状态由桌面窗口桥接读取和保存。
const windowReady = ref(false)
const trayEnabled = ref(true)
const closeMode = ref('ask')
const launchMode = ref('last')
const windowBusy = ref(false)
const windowError = ref('')
const closeOptions = computed(() => [
  { label: '每次询问', value: 'ask' },
  ...(trayEnabled.value ? [{ label: '收起到托盘', value: 'tray' }] : []),
  { label: '彻底退出', value: 'exit' }
])
const launchOptions = [
  { label: '恢复上次状态', value: 'last' },
  { label: '普通窗口', value: 'normal' },
  { label: '最大化窗口', value: 'maximized' }
]

async function loadWindow() {
  const api = window.pywebview?.api
  if (!api?.get_close_preference || !api?.get_window_launch_mode) return
  try {
    const [close, launch] = await Promise.all([
      api.get_close_preference(),
      api.get_window_launch_mode()
    ])
    trayEnabled.value = close.tray_enabled !== false
    closeMode.value = close.remember ? close.choice : 'ask'
    launchMode.value = launch
    windowReady.value = true
    windowError.value = ''
  } catch (failure) {
    windowError.value = failure.message || '窗口设置读取失败'
  }
}

async function changeCloseMode(value) {
  const api = window.pywebview?.api
  if (!api?.set_close_preference || windowBusy.value) return
  windowBusy.value = true
  try {
    const choice = value === 'ask' ? (trayEnabled.value ? 'tray' : 'exit') : value
    const ok = await api.set_close_preference(choice, value !== 'ask')
    if (ok !== true) throw new Error('无法保存关闭设置')
    closeMode.value = value
    windowError.value = ''
  } catch (failure) {
    windowError.value = failure.message || '关闭设置保存失败'
  } finally {
    windowBusy.value = false
  }
}

async function changeLaunchMode(value) {
  const api = window.pywebview?.api
  if (!api?.set_window_launch_mode || windowBusy.value) return
  windowBusy.value = true
  try {
    const ok = await api.set_window_launch_mode(value)
    if (ok !== true) throw new Error('无法保存启动设置')
    launchMode.value = value
    windowError.value = ''
  } catch (failure) {
    windowError.value = failure.message || '启动设置保存失败'
  } finally {
    windowBusy.value = false
  }
}

onMounted(() => {
  void gui.load()
  if (android.value) return
  window.addEventListener('pywebviewready', loadWindow)
  void loadWindow()
})
onUnmounted(() => window.removeEventListener('pywebviewready', loadWindow))
</script>

<template>
  <div class="settings-stack">
    <SettingsGroup anchor="theme" title="主题与缩放">
      <SettingsRow
        v-if="!android"
        label="显示主题"
        description="跟随系统时，随操作系统的深色模式自动切换。"
      >
        <SettingsPreviewChoice
          :value="theme"
          emit-reselect
          :options="themeOptions"
          label="显示主题"
          @update:value="setTheme"
        >
          <!-- 缩略的窗口：侧栏、标题条和一张卡片；跟随系统左半亮色、右半暗色。 -->
          <template #preview="{ option }">
            <span
              v-for="part in option.value === 'system' ? ['light', 'dark'] : [option.value]"
              :key="part"
              class="theme-preview"
              :class="`theme-preview--${part}`"
            >
              <span class="theme-preview-side" />
              <span class="theme-preview-body">
                <span class="theme-preview-bar" />
                <span class="theme-preview-card" />
              </span>
            </span>
          </template>
        </SettingsPreviewChoice>
      </SettingsRow>
      <SettingsRow
        label="界面缩放"
        description="调整文字和控件的大小。拖动滑块后点击“应用”生效。"
        stacked
      >
        <div class="interface-scale">
          <div class="interface-scale-slider">
            <n-slider
              v-model:value="draftScale"
              :step="interfaceZoomLimits.step"
              :min="interfaceZoomLimits.min"
              :max="interfaceZoomLimits.max"
              :marks="scaleMarks"
              :format-tooltip="(x) => `${x * 100}%`"
              aria-label="界面缩放"
            />
          </div>
          <div class="interface-scale-apply" role="group" aria-label="应用界面缩放">
            <output
              class="interface-scale-value"
              :aria-label="draftScale === webview.scale ? '当前界面缩放' : '待应用的界面缩放'"
              aria-live="polite"
              >{{ draftScale === webview.scale ? '当前' : '待应用' }}
              {{ Math.round(draftScale * 100) }}%</output
            >
            <n-button
              :type="draftScale === webview.scale ? 'default' : 'primary'"
              :disabled="draftScale === webview.scale"
              @click="webview.scale = draftScale"
            >
              应用
            </n-button>
          </div>
        </div>
      </SettingsRow>
      <SettingsRow
        label="平滑滚动"
        description="转动鼠标滚轮或页面定位时平滑滚动；关闭后直接跳到目标位置。只在这台电脑上生效。"
      >
        <n-switch v-model:value="smoothScrolling" aria-label="平滑滚动" />
      </SettingsRow>
      <SettingsRow
        label="任务配置与设置合为一页"
        description="开启后最后一项任务之后接着显示设置，可以从任务一直滑到设置；右侧导航同时列出任务和设置分类。"
      >
        <n-switch
          :value="configurationLayout === 'combined'"
          :disabled="displayDisabled"
          :loading="configurationLayoutSaving"
          aria-label="任务配置与设置合为一页"
          @update:value="
            (combined) => gui.setConfigurationLayout(combined ? 'combined' : 'separate')
          "
        />
        <template v-if="configurationLayoutError" #extra>
          <n-alert type="error" :show-icon="false" role="alert">
            {{ configurationLayoutError }}
            <n-button
              text
              :disabled="gui.loading || (gui.loaded && displayDisabled)"
              @click="gui.retryConfigurationLayout"
              >重试</n-button
            >
          </n-alert>
        </template>
      </SettingsRow>
    </SettingsGroup>

    <SettingsGroup anchor="log" title="运行日志">
      <SettingsRow
        label="任务列表显示"
        description="运行日志页的任务列表中，干员显示为头像还是名字。"
      >
        <SettingsPreviewChoice
          :value="taskQueueDisplay"
          :options="taskQueueOptions"
          :disabled="displayDisabled"
          :busy="taskQueueDisplaySaving"
          label="任务列表显示"
          @update:value="gui.setTaskQueueDisplay"
        >
          <!-- 缩略的任务列表：每行左边是时间，右边是干员头像或干员名。 -->
          <template #preview="{ option }">
            <span class="queue-preview">
              <span v-for="row in 3" :key="row" class="queue-preview-row">
                <span class="queue-preview-time" />
                <template v-if="option.value === 'portraits'">
                  <span v-for="avatar in 3" :key="avatar" class="queue-preview-avatar" />
                </template>
                <template v-else>
                  <span class="queue-preview-name" />
                  <span class="queue-preview-name queue-preview-name--short" />
                </template>
              </span>
            </span>
          </template>
        </SettingsPreviewChoice>
        <template v-if="taskQueueDisplayError" #extra>
          <n-alert type="error" :show-icon="false" role="alert">
            {{ taskQueueDisplayError }}
            <n-button
              text
              :disabled="gui.loading || (gui.loaded && displayDisabled)"
              @click="gui.retryTaskQueueDisplay"
              >重试</n-button
            >
          </n-alert>
        </template>
      </SettingsRow>
      <RunningLogLayoutPreference />
      <LogBackgroundPreference />
    </SettingsGroup>

    <SettingsGroup anchor="version" title="版本显示" description="反馈问题时需要说明具体版本。">
      <SoftwareVersionPreference />
      <VersionWatermarkPreference />
    </SettingsGroup>

    <SettingsGroup anchor="decoration" title="节日装饰">
      <HalloweenPreference />
    </SettingsGroup>

    <SettingsGroup
      v-if="!android"
      anchor="window"
      title="桌面窗口"
      description="Mower 桌面窗口的托盘图标、关闭按钮和启动方式。"
    >
      <SettingsRow v-if="macos" label="隐藏菜单栏图标">
        <template #description>
          重启后生效。独立启动时不创建菜单栏图标，关闭窗口后仍在后台运行；多开管理器统一提供菜单栏图标，静默重启后也会保留。
        </template>
        <n-switch v-model:value="hideMacosMenuBar" aria-label="隐藏菜单栏图标" />
      </SettingsRow>
      <SettingsRow
        v-else
        label="使用托盘图标"
        description="重启后生效。开启后可以把窗口收起到托盘继续运行；多开管理器启动的实例统一使用管理器的托盘。"
      >
        <n-switch v-model:value="webview.tray" aria-label="使用托盘图标" />
      </SettingsRow>
      <template v-if="windowReady">
        <SettingsRow label="点击关闭按钮时" description="关闭窗口不一定会停止任务。">
          <n-select
            :consistent-menu-width="false"
            :value="closeMode"
            :options="closeOptions"
            :disabled="windowBusy"
            :input-props="{ 'aria-label': '关闭窗口' }"
            @update:value="changeCloseMode"
          />
        </SettingsRow>
        <SettingsRow
          label="启动时窗口状态"
          description="下次打开 Mower 桌面窗口时生效。“恢复上次状态”沿用上次的普通或最大化窗口。"
        >
          <n-select
            :consistent-menu-width="false"
            :value="launchMode"
            :options="launchOptions"
            :disabled="windowBusy"
            :input-props="{ 'aria-label': '启动时窗口状态' }"
            @update:value="changeLaunchMode"
          />
        </SettingsRow>
      </template>
      <SettingsNote v-if="windowError" type="error">{{ windowError }}</SettingsNote>
      <SettingsNote v-if="!windowReady && !windowError" type="managed">
        关闭窗口的方式和启动时的窗口状态在 Mower 桌面窗口中设置。
      </SettingsNote>
    </SettingsGroup>
  </div>
</template>

<style scoped>
/* 显示主题的缩略窗口：每种主题用自己的颜色画出侧栏、标题条和卡片，不随当前主题变化。 */
.theme-preview {
  display: flex;
  flex: 1 1 0;
  min-width: 0;
  background: var(--tp-page);
}

.theme-preview--light {
  --tp-page: #f4f4f6;
  --tp-side: #e4e4e8;
  --tp-bar: #cfcfd6;
  --tp-card: #ffffff;
}

.theme-preview--dark {
  --tp-page: #18181c;
  --tp-side: #0d0d10;
  --tp-bar: #3a3a42;
  --tp-card: #2a2a30;
}

.theme-preview-side {
  flex: 0 0 22%;
  background: var(--tp-side);
}

.theme-preview-body {
  display: grid;
  flex: 1 1 auto;
  grid-template-rows: 6px 1fr;
  gap: 5px;
  padding: 7px 6px;
}

.theme-preview-bar {
  width: 60%;
  border-radius: 3px;
  background: var(--tp-bar);
}

.theme-preview-card {
  border-radius: 4px;
  background: var(--tp-card);
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--tp-bar) 60%, transparent);
}

/* 任务列表的缩略图：时间条加干员头像（圆）或干员名（文字条），颜色跟随当前主题。 */
.queue-preview {
  display: grid;
  flex: 1 1 auto;
  align-content: center;
  gap: 6px;
  padding: 0 8px;
  background: color-mix(in srgb, var(--mower-text) 4%, var(--mower-surface));
}

.queue-preview-row {
  display: flex;
  align-items: center;
  gap: 3px;
}

.queue-preview-time {
  width: 14px;
  height: 4px;
  margin-right: 4px;
  border-radius: 2px;
  background: color-mix(in srgb, var(--mower-text) 22%, transparent);
}

.queue-preview-avatar {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: color-mix(in srgb, var(--mower-primary) 55%, transparent);
}

.queue-preview-name {
  width: 22px;
  height: 5px;
  border-radius: 3px;
  background: color-mix(in srgb, var(--mower-text) 38%, transparent);
}

.queue-preview-name--short {
  width: 14px;
}

.interface-scale {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px 24px;
  width: 100%;
}

.interface-scale-slider {
  box-sizing: border-box;
  flex: 1 1 280px;
  min-width: 0;
  max-width: 540px;
  padding: 4px 14px 0;
}

.interface-scale-apply {
  display: flex;
  flex: none;
  align-items: center;
  gap: 12px;
  margin-left: auto;
}

.interface-scale-value {
  color: var(--mower-text-muted);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
</style>
