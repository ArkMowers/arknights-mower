<script setup>
import { computed, inject, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import { useGuiStore } from '@/stores/gui'
import { themeSelectionKey } from '@/composables/themeSelection'
import { interfaceZoomLimits } from '@/composables/interfaceZoom'
import { setSmoothScrollEnabled, smoothScrollEnabled } from '@/utils/smoothScroll'
import SettingsPreviewChoice from '@/components/SettingsPreviewChoice.vue'
import SettingsChoice from '@/components/SettingsChoice.vue'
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
const labelledScales = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0]
for (let i = interfaceZoomLimits.min; i <= interfaceZoomLimits.max; i += interfaceZoomLimits.step) {
  scaleMarks[i] = labelledScales.includes(i) ? `${i * 100}%` : ''
}
// 拖动滑块只改草稿，点击应用后才写入配置；外部修改缩放时同步未改动的草稿。
const draftScale = ref(webview.value.scale)
const scaleControl = ref(null)

// n-slider 将普通属性放在外层，键盘实际操作的是内部滑块。
function vScaleHandle(element, { value: descriptionId }) {
  const handle = element.querySelector('[role="slider"]')
  if (!handle) return
  handle.setAttribute('aria-label', '界面缩放')
  if (descriptionId) handle.setAttribute('aria-describedby', descriptionId)
  else handle.removeAttribute('aria-describedby')
  handle.setAttribute('aria-valuetext', `${Math.round(draftScale.value * 100)}%`)
}

async function applyScale() {
  // 应用按钮随后禁用。等侧栏与底部导航切换完再把焦点交给滑块。
  webview.value.scale = draftScale.value
  await nextTick()
  scaleControl.value?.querySelector('[role="slider"]')?.focus({ preventScroll: true })
}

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
const savingWindowPreference = ref('')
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
  if (!api?.set_close_preference || savingWindowPreference.value) return
  savingWindowPreference.value = 'close'
  try {
    const choice = value === 'ask' ? (trayEnabled.value ? 'tray' : 'exit') : value
    const ok = await api.set_close_preference(choice, value !== 'ask')
    if (ok !== true) throw new Error('无法保存关闭设置')
    closeMode.value = value
    windowError.value = ''
  } catch (failure) {
    windowError.value = failure.message || '关闭设置保存失败'
  } finally {
    savingWindowPreference.value = ''
  }
}

async function changeLaunchMode(value) {
  const api = window.pywebview?.api
  if (!api?.set_window_launch_mode || savingWindowPreference.value) return
  savingWindowPreference.value = 'launch'
  try {
    const ok = await api.set_window_launch_mode(value)
    if (ok !== true) throw new Error('无法保存启动设置')
    launchMode.value = value
    windowError.value = ''
  } catch (failure) {
    windowError.value = failure.message || '启动设置保存失败'
  } finally {
    savingWindowPreference.value = ''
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
        v-slot="{ descriptionId }"
        label="显示主题"
        description="“跟随系统”会根据系统外观切换亮色和暗色主题。"
      >
        <SettingsPreviewChoice
          :value="theme"
          emit-reselect
          :options="themeOptions"
          :description-id="descriptionId"
          label="显示主题"
          @update:value="setTheme"
        >
          <!-- 跟随系统用两套配色拼成同一个窗口。 -->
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
                <span class="theme-preview-content">
                  <span class="theme-preview-row" />
                  <span class="theme-preview-row" />
                  <span class="theme-preview-row" />
                </span>
              </span>
            </span>
          </template>
        </SettingsPreviewChoice>
      </SettingsRow>
      <SettingsRow
        v-slot="{ descriptionId }"
        label="界面缩放"
        description="调整文字和控件大小，点击“应用”后生效。"
        stacked
      >
        <div ref="scaleControl" v-scale-handle="descriptionId" class="interface-scale">
          <div class="interface-scale-slider">
            <n-slider
              v-model:value="draftScale"
              :step="interfaceZoomLimits.step"
              :min="interfaceZoomLimits.min"
              :max="interfaceZoomLimits.max"
              :marks="scaleMarks"
              :tooltip="false"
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
              @click="applyScale"
            >
              应用
            </n-button>
          </div>
        </div>
      </SettingsRow>
      <SettingsRow
        v-slot="{ descriptionId }"
        label="平滑滚动"
        description="适用于滚轮滚动和页面定位。仅在当前浏览器生效。"
      >
        <n-switch
          v-model:value="smoothScrolling"
          aria-label="平滑滚动"
          :aria-describedby="descriptionId"
        />
      </SettingsRow>
      <SettingsRow
        label="任务配置与设置合为一页"
        description="设置显示在任务配置下方，两者共用页面导航。"
      >
        <template #default="{ descriptionId }">
          <n-switch
            :value="configurationLayout === 'combined'"
            :disabled="displayDisabled"
            :loading="configurationLayoutSaving"
            aria-label="任务配置与设置合为一页"
            :aria-describedby="descriptionId"
            @update:value="
              (combined) => gui.setConfigurationLayout(combined ? 'combined' : 'separate')
            "
          />
        </template>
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
      <SettingsRow label="任务列表显示" description="选择任务列表中干员的显示方式。">
        <template #default="{ descriptionId }">
          <SettingsPreviewChoice
            :value="taskQueueDisplay"
            :options="taskQueueOptions"
            :description-id="descriptionId"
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
        </template>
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

    <SettingsGroup anchor="version" title="版本显示">
      <SoftwareVersionPreference />
      <VersionWatermarkPreference />
    </SettingsGroup>

    <SettingsGroup anchor="decoration" title="节日装饰">
      <HalloweenPreference />
    </SettingsGroup>

    <SettingsGroup v-if="!android" anchor="window" title="桌面窗口">
      <SettingsRow v-if="macos" label="隐藏菜单栏图标">
        <template #description>
          重启后生效。独立运行时隐藏图标，关闭窗口后继续运行。多开管理器的共享图标在静默重启后保留。
        </template>
        <template #default="{ descriptionId }">
          <n-switch
            v-model:value="hideMacosMenuBar"
            aria-label="隐藏菜单栏图标"
            :aria-describedby="descriptionId"
          />
        </template>
      </SettingsRow>
      <SettingsRow
        v-else
        v-slot="{ descriptionId }"
        label="使用托盘图标"
        description="重启后可收起窗口并在后台运行。多开实例共用管理器的托盘图标。"
      >
        <n-switch
          v-model:value="webview.tray"
          aria-label="使用托盘图标"
          :aria-describedby="descriptionId"
        />
      </SettingsRow>
      <template v-if="windowReady">
        <SettingsRow
          v-slot="{ descriptionId }"
          label="点击关闭按钮时"
          description="收起到托盘时任务继续运行，彻底退出时任务停止。"
        >
          <SettingsChoice
            :value="closeMode"
            :options="closeOptions"
            :disabled="!!savingWindowPreference"
            :busy="savingWindowPreference === 'close'"
            :description-id="descriptionId"
            label="关闭窗口"
            @update:value="changeCloseMode"
          />
        </SettingsRow>
        <SettingsRow
          v-slot="{ descriptionId }"
          label="启动时窗口状态"
          description="“恢复上次状态”会在下次启动时沿用普通窗口或最大化状态。"
        >
          <SettingsChoice
            :value="launchMode"
            :options="launchOptions"
            :disabled="!!savingWindowPreference"
            :busy="savingWindowPreference === 'launch'"
            :description-id="descriptionId"
            label="启动时窗口状态"
            @update:value="changeLaunchMode"
          />
        </SettingsRow>
      </template>
      <SettingsNote v-if="windowError" type="error">{{ windowError }}</SettingsNote>
      <SettingsNote v-if="!windowReady && !windowError" type="managed">
        请在 Mower 桌面窗口中设置关闭方式和启动状态。
      </SettingsNote>
    </SettingsGroup>
  </div>
</template>

<style scoped>
/* 显示主题的缩略窗口：每种主题用自己的颜色画出侧栏、标题条和卡片，不随当前主题变化。 */
.theme-preview {
  position: absolute;
  inset: 0;
  display: flex;
  background: var(--tp-page);
  color: var(--tp-ink);
}
.theme-preview + .theme-preview {
  clip-path: inset(0 0 0 50%);
}

.theme-preview--light {
  --tp-page: #f4f4f6;
  --tp-side: #e3e4e7;
  --tp-ink: #373941;
  --tp-content: white;
  --tp-active: #168255;
}

.theme-preview--dark {
  --tp-page: #18181c;
  --tp-side: #0d0d10;
  --tp-ink: #e0e0e6;
  --tp-content: #2d2e34;
  --tp-active: #63e2b7;
}

.theme-preview-side {
  flex: 0 0 22%;
  background: var(--tp-side);
}

.theme-preview-side::before {
  content: '';
  display: block;
  height: 3px;
  margin: 8px 22%;
  border-radius: 3px;
  background: currentColor;
  opacity: 0.3;
  box-shadow:
    0 9px var(--tp-active),
    0 17px,
    0 25px;
}

.theme-preview-body {
  display: grid;
  flex: 1 1 auto;
  min-width: 0;
  grid-template-rows: 4px 1fr;
  gap: 5px;
  padding: 8px 7px 6px;
}

.theme-preview-bar {
  width: 44%;
  border-radius: 3px;
  background: currentColor;
  opacity: 0.45;
}

.theme-preview-content {
  display: grid;
  padding: 4px 6px;
  border-radius: 4px;
  background: var(--tp-content);
}
.theme-preview-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.theme-preview-row::before,
.theme-preview-row::after {
  content: '';
  width: 46%;
  height: 3px;
  border-radius: 2px;
  background: currentColor;
  opacity: 0.22;
}
.theme-preview-row::after {
  width: 22%;
  height: 5px;
}
.theme-preview-row:nth-child(2)::before {
  width: 60%;
}
.theme-preview-row:nth-child(2)::after {
  opacity: 1;
  background: var(--tp-active);
}

/* 任务列表的缩略图：时间条加干员头像（圆）或干员名（文字条），颜色跟随当前主题。 */
.queue-preview {
  display: grid;
  flex: 1 1 auto;
  min-width: 0;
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
  /* 为“待应用 125%”预留空间，拖动时滑轨不会缩短或换行。 */
  min-width: 6.5em;
  text-align: right;
  color: var(--mower-text-muted);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* 放大界面后可用高度很小时，保留滑轨、步进点、读数和应用按钮。 */
@container (max-height: 240px) {
  .interface-scale {
    flex-wrap: nowrap;
    gap: 8px;
  }
  .interface-scale-slider {
    padding: 0;
  }
  .interface-scale-slider :deep(.n-slider) {
    margin-block: 8px;
  }
  .interface-scale-slider :deep(.n-slider-marks) {
    display: none;
  }
}
</style>
