<script setup>
import { computed, inject, onMounted, onUnmounted, ref } from 'vue'
import { useConfigStore } from '@/stores/config'
import { usePlanStore } from '@/stores/plan'
import { createSaveCoordinator } from '@/utils/configPersistence'
import { readProcessActionStatus, submitProcessAction } from '@/utils/processAction'

const props = defineProps({
  compact: { type: Boolean, default: false },
  resumeOnly: { type: Boolean, default: false },
  running: { default: null }
})

const axios = inject('axios')
const config = useConfigStore()
const plan = usePlanStore()
const saves = createSaveCoordinator(config, plan)
const savesPaused = saves.paused
const base = `${import.meta.env.VITE_HTTP_URL || ''}/process-control`
const info = ref(null)
const busy = ref(false)
const applyingSchedule = ref(false)
const message = ref('')
const failed = ref(false)
const pendingKey = `mower-process-control:${base}`
const effectiveRunning = computed(() => props.running ?? info.value?.running ?? false)
const canRunProcessAction = computed(
  () => !!(effectiveRunning.value && info.value?.supported && !busy.value && !savesPaused.value)
)
const canApplySchedule = computed(
  () => !!(effectiveRunning.value && !busy.value && !savesPaused.value)
)
let timer
let disposed = false

function errorMessage(error) {
  return error.response?.data?.message || error.message || '进程操作失败'
}

async function poll(pending) {
  if (disposed) return
  if (Date.now() - pending.startedAt > 240000) {
    busy.value = false
    failed.value = true
    message.value = '操作等待超时，请检查当前实例及进程操作日志'
    sessionStorage.removeItem(pendingKey)
    return
  }
  try {
    const data = await readProcessActionStatus({ axios, base, pending })
    message.value = data.message
    if (data.status !== 'running') {
      busy.value = false
      failed.value = data.status === 'failed'
      sessionStorage.removeItem(pendingKey)
      if (
        !failed.value &&
        ['restart', 'restart_resume', 'apply_schedule'].includes(pending.action)
      ) {
        window.location.reload()
      }
      return
    }
  } catch (error) {
    if (error.response) {
      busy.value = false
      failed.value = true
      message.value = errorMessage(error)
      sessionStorage.removeItem(pendingKey)
      return
    }
    if (pending.action === 'stop') {
      busy.value = false
      message.value = '当前实例连接已关闭，可关闭此页面'
      sessionStorage.removeItem(pendingKey)
      return
    }
    message.value = '当前实例正在重启，等待重新连接…'
  }
  if (!disposed) timer = setTimeout(() => poll(pending), 1000)
}

async function submit(action) {
  if (busy.value || savesPaused.value) return
  busy.value = true
  failed.value = false
  try {
    const { data, pending } = await submitProcessAction({
      axios,
      saves,
      action,
      base,
      pendingKey
    })
    message.value = data.message
    await poll(pending)
  } catch (error) {
    busy.value = false
    failed.value = true
    message.value = errorMessage(error)
  }
}

async function applySchedule() {
  if (!canApplySchedule.value) return
  busy.value = true
  applyingSchedule.value = true
  failed.value = false
  message.value = '正在停止任务并应用排班…'
  let submitted = false
  try {
    await saves.pauseAndDrain()
    submitted = true
    const { data } = await axios.post(`${import.meta.env.VITE_HTTP_URL || ''}/plan/apply`)
    if (!data.ok) {
      submitted = false
      throw new Error(data.message || '应用排班失败')
    }
    message.value = data.message
    saves.resume()
  } catch (error) {
    if (!submitted || error.response) saves.resume()
    failed.value = true
    message.value = errorMessage(error)
  } finally {
    applyingSchedule.value = false
    busy.value = false
  }
}

function restartResume() {
  if (canRunProcessAction.value) return submit('restart_resume')
}

defineExpose({ canRunProcessAction, canApplySchedule, applySchedule, restartResume })

function reload() {
  window.location.reload()
}

onMounted(async () => {
  try {
    const pending = JSON.parse(sessionStorage.getItem(pendingKey) || 'null')
    if (pending) {
      // Re-entering Settings attaches to the same persisted operation, even
      // while the old server is offline and /info is temporarily unavailable.
      saves.pause({ pendingOperation: true })
      busy.value = true
      await poll(pending)
      return
    }
    const { data } = await axios.get(`${base}/info`)
    if (!data.ok) throw new Error(data.message)
    info.value = data
    if (data.message) message.value = data.message
  } catch (error) {
    busy.value = false
    failed.value = true
    message.value = errorMessage(error)
  }
})
onUnmounted(() => {
  disposed = true
  clearTimeout(timer)
})
</script>

<template>
  <template v-if="props.compact">
    <n-text v-if="busy" depth="3" aria-live="polite">{{
      applyingSchedule ? '正在应用排班…' : '正在重启…'
    }}</n-text>
    <n-space v-if="failed" align="center">
      <n-text type="error" aria-live="polite">{{ message }}</n-text>
      <n-button v-if="savesPaused" size="small" @click="reload">刷新页面</n-button>
    </n-space>
  </template>
  <!-- 设置中的“进程”分组：与设置分组使用同一套样式类。 -->
  <section
    v-else
    id="process"
    class="settings-group process-control"
    aria-labelledby="process-title"
  >
    <header class="settings-group-header">
      <div class="settings-group-heading">
        <h3 id="process-title" class="settings-group-title">进程</h3>
        <p class="settings-group-description">
          以下操作仅影响当前实例{{ info?.name ? `（${info.name}）` : '' }}。
        </p>
      </div>
    </header>
    <div class="settings-group-surface">
      <div v-if="effectiveRunning" class="settings-row" data-settings-label="重启续接">
        <div class="settings-row-text">
          <div class="settings-row-label">保留任务队列</div>
          <div class="settings-row-description">保存配置并重启，继续执行原队列中的任务。</div>
        </div>
        <div class="settings-row-control">
          <n-popconfirm
            style="max-width: min(360px, calc(100vw - 32px))"
            @positive-click="submit('restart_resume')"
          >
            <template #trigger>
              <n-button
                type="primary"
                secondary
                :disabled="busy || savesPaused || !info?.supported"
              >
                重启续接
              </n-button>
            </template>
            保存配置并重启当前实例，继续执行原队列中的任务。
          </n-popconfirm>
        </div>
      </div>
      <div v-if="!props.resumeOnly" class="settings-row" data-settings-label="重启 Mower 进程">
        <div class="settings-row-text">
          <div class="settings-row-label">重置运行缓存</div>
          <div class="settings-row-description">
            重启后，当前任务从头开始。实例名称、数据目录、端口和启动参数不变。
          </div>
        </div>
        <div class="settings-row-control">
          <n-popconfirm
            style="max-width: min(360px, calc(100vw - 32px))"
            @positive-click="submit('restart')"
          >
            <template #trigger>
              <n-button :disabled="busy || savesPaused || !info?.supported">
                重启 Mower 进程
              </n-button>
            </template>
            重启当前实例并重置运行缓存。当前任务从头开始，实例名称、数据目录、端口和启动参数不变。
          </n-popconfirm>
        </div>
      </div>
      <div v-if="!props.resumeOnly" class="settings-row" data-settings-label="结束 Mower 进程">
        <div class="settings-row-text">
          <div class="settings-row-label">关闭当前实例</div>
          <div class="settings-row-description">停止当前任务并结束进程，网页连接将断开。</div>
        </div>
        <div class="settings-row-control">
          <n-popconfirm
            style="max-width: min(360px, calc(100vw - 32px))"
            @positive-click="submit('stop')"
          >
            <template #trigger>
              <n-button type="error" secondary :disabled="busy || savesPaused || !info?.supported">
                结束 Mower 进程
              </n-button>
            </template>
            停止当前任务并结束进程，网页连接将断开。
          </n-popconfirm>
        </div>
      </div>
      <p v-if="props.resumeOnly && !effectiveRunning" class="settings-block process-control-idle">
        当前无运行中的任务，无需重启续接。
      </p>
      <div v-if="savesPaused" class="settings-note settings-note--warning" role="note">
        <div class="settings-note-body">
          自动保存已暂停。导入或进程操作完成后，请刷新页面再编辑。
        </div>
        <div v-if="!busy" class="settings-note-action">
          <n-button size="small" @click="reload">刷新页面</n-button>
        </div>
      </div>
      <div
        v-if="message"
        class="settings-note"
        :class="failed ? 'settings-note--error' : 'settings-note--info'"
        aria-live="polite"
      >
        <div class="settings-note-body">{{ message }}</div>
      </div>
    </div>
  </section>
</template>

<style>
.process-control .settings-row-control .n-button {
  width: 144px;
  max-width: 100%;
}

.process-control-idle {
  margin: 0;
  color: var(--mower-text-muted);
}
</style>
