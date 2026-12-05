<script setup>
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
import ScreenshotPreviewImage from '@/components/ScreenshotPreviewImage.vue'
import { useConfigStore } from '@/stores/config'
import { sameDeviceProfile } from '@/utils/deviceSettings'
import { createScreenshotPreview } from '@/utils/screenshotPreview'
import { windowMinimizedKey } from '@/window-shell/context.js'

const props = defineProps({ disabled: { type: Boolean, default: false } })
const emit = defineEmits(['running'])
const config = useConfigStore()
const axios = inject('axios')
const windowMinimized = inject(windowMinimizedKey, ref(false))
const base = `${import.meta.env.VITE_HTTP_URL || ''}/device/performance-test`
const labels = { xhigh: '极高', high: '高', medium: '中', low: '低' }
const job = ref({ status: 'idle' })
const pending = ref(false)
const statusError = ref('')
const actionError = ref('')
const error = computed(() => actionError.value || statusError.value)
const screenshot = ref('')
const running = computed(() => job.value.status === 'running')
const recommendation = computed(() => {
  const result = job.value
  if (
    result.status !== 'passed' ||
    !labels[result.recommended_mode] ||
    !result.device ||
    !config.device_profile ||
    !sameDeviceProfile(result.device, config.device_profile) ||
    !result.timing ||
    Object.entries(result.timing).some(([key, value]) => config[key] !== value)
  )
    return null
  return result.recommended_mode
})
const progress = computed(() => {
  const result = job.value
  if (running.value && result.phase === 'cleanup') return '正在取消暂选并退出选人页…'
  if (running.value && result.mode) {
    return `${labels[result.mode]}档 · 第 ${result.round}/3 次选人测试 · ${result.phase === 'preparing' ? '准备目标' : '连续滑动后选人及校验'}`
  }
  return result.message || ''
})
let timer
let disposed = false
let latestReadId = 0
let handledReadId = 0
let mounted = false
let previewJobId = null
const screenshotPreview = createScreenshotPreview({
  fetchSnapshot: (options) =>
    axios.get(`${base}/screenshot`, { ...options, params: { id: previewJobId } }),
  onChange: (url) => {
    screenshot.value = url
  }
})

function updateScreenshotPreview() {
  if (!mounted) return
  const id = running.value && !document.hidden ? job.value.id : null
  if (!id || id !== previewJobId) screenshotPreview.stop()
  previewJobId = id
  if (!id) return
  if (windowMinimized.value) screenshotPreview.pause()
  else screenshotPreview.start()
}

watch(running, (value) => emit('running', value), { immediate: true })
watch([running, () => job.value.id, windowMinimized], updateScreenshotPreview)

async function readStatus() {
  if (pending.value) return
  const readId = ++latestReadId
  let nextJob
  let message = ''
  try {
    nextJob = (await axios.get(base)).data
  } catch (reason) {
    message = reason.response?.data?.message || '读取性能测试状态失败'
  }
  if (disposed || readId <= handledReadId) return
  handledReadId = readId
  statusError.value = message
  if (!message) job.value = nextJob
}

function beginAction() {
  pending.value = true
  handledReadId = latestReadId
  actionError.value = ''
  statusError.value = ''
}

async function start() {
  if (props.disabled || pending.value || running.value) return
  beginAction()
  try {
    // Save completion precedes device input, including a recently edited timing value.
    await config.save_config()
    if (disposed) return
    const response = await axios.post(base, {})
    if (!disposed) job.value = response.data
  } catch (reason) {
    if (!disposed)
      actionError.value =
        reason.response?.data?.message || reason.message || '游戏内性能测试启动失败'
  } finally {
    pending.value = false
  }
}

async function cancel() {
  if (pending.value || !running.value) return
  beginAction()
  try {
    const response = await axios.delete(base, { data: { id: job.value.id } })
    if (!disposed) job.value = response.data
  } catch (reason) {
    if (!disposed) actionError.value = reason.response?.data?.message || '取消性能测试失败'
  } finally {
    pending.value = false
  }
}

function adopt() {
  if (config.manager_owned_device || props.disabled || running.value || !recommendation.value)
    return
  config.performance_mode = recommendation.value
}

onMounted(() => {
  mounted = true
  document.addEventListener('visibilitychange', updateScreenshotPreview)
  updateScreenshotPreview()
  void readStatus()
  timer = setInterval(readStatus, 1500)
})
onUnmounted(() => {
  if (mounted) document.removeEventListener('visibilitychange', updateScreenshotPreview)
  mounted = false
  disposed = true
  clearInterval(timer)
  screenshotPreview.stop()
})
</script>

<template>
  <n-space vertical :size="8">
    <n-space align="center">
      <n-button
        v-if="!running"
        secondary
        size="small"
        :disabled="disabled || pending"
        :loading="pending"
        @click="start"
      >
        游戏内性能测试
      </n-button>
      <n-button
        v-else
        secondary
        size="small"
        :disabled="pending || job.phase === 'cleanup'"
        @click="cancel"
      >
        取消测试
      </n-button>
      <help-text>
        停止任务后测试，连接设备、启动游戏并进入宿舍一；登录验证、协议确认需手动完成。
        从极高开始，每轮先选三人，连续滑动三次后补至五人。
        核对五人倒序后的床位编号，再清空暂选。按原顺序选回前两人并核对床位，补选同页的第三人后再核对三人的顺序。
        连续三轮通过才推荐，一次失败立即降档。
        测试不确认换人，可随时取消。期间请勿操作游戏，采用建议需手动确认。
      </help-text>
      <n-tag v-if="recommendation" size="small" :bordered="false"
        >实测建议：{{ labels[recommendation] }}</n-tag
      >
      <n-button
        v-if="
          !config.manager_owned_device &&
          recommendation &&
          config.performance_mode !== recommendation
        "
        size="small"
        secondary
        :disabled="disabled || pending"
        @click="adopt"
      >
        采用建议
      </n-button>
      <n-text v-if="config.manager_owned_device && recommendation" depth="3"
        >请在多开管理器中设置建议档位。</n-text
      >
    </n-space>
    <n-text v-if="progress" depth="3" role="status" aria-live="polite">{{ progress }}</n-text>
    <div v-if="running" class="performance-test-preview">
      <ScreenshotPreviewImage
        v-if="screenshot"
        :src="screenshot"
        alt="本次游戏性能测试画面"
        object-fit="contain"
        class="performance-test-image"
      />
      <n-text v-else depth="3">等待本次测试画面…</n-text>
    </div>
    <n-text v-if="job.status === 'passed' && !recommendation" depth="3"
      >设备或时间参数已变化，请重新测试。</n-text
    >
    <n-text
      v-for="trial in job.trials || []"
      :key="`${trial.mode}-${trial.round}`"
      :type="trial.ok ? 'success' : 'warning'"
      depth="3"
    >
      {{ labels[trial.mode] }}档第 {{ trial.round }} 次选人：{{ trial.ok ? '通过' : trial.message }}
    </n-text>
    <n-text v-if="error" type="error" role="alert">{{ error }}</n-text>
  </n-space>
</template>

<style scoped>
.performance-test-preview {
  width: 100%;
  max-width: 720px;
}

.performance-test-image {
  display: block;
}

.performance-test-image :deep(img) {
  width: 100%;
  max-height: 405px;
}
</style>
