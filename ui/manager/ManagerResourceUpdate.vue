<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import ResourceActivityTimes from '@/components/ResourceActivityTimes.vue'
import { managerCall } from './bridge'

const props = defineProps({ api: { type: Object, required: true }, disabled: Boolean })
const info = ref(null)
const job = ref({ status: 'idle' })
const busy = ref(false)
const error = ref('')
const running = computed(() => job.value.status === 'running')
const blocked = computed(() => busy.value || running.value || props.disabled)
const canInstall = computed(
  () => !blocked.value && info.value?.update_available === true && !info.value.error
)
let timer
let deadline
let disposed = false

async function run(action) {
  if (busy.value || disposed) return
  busy.value = true
  error.value = ''
  try {
    await action()
  } catch (failure) {
    if (!disposed) error.value = failure?.message || '资源更新操作失败，请刷新状态后重试'
  } finally {
    busy.value = false
  }
}

function schedulePoll() {
  if (!running.value || disposed) return
  if (performance.now() >= deadline) throw new Error('资源更新仍在进行，请刷新状态')
  timer = setTimeout(() => run(() => refresh(true)), 1000)
}

async function refresh(polling = false) {
  clearTimeout(timer)
  if (!polling) deadline = performance.now() + 1800000
  const snapshot = await managerCall(() => props.api.get_resource_update_status())
  if (disposed) return
  job.value = snapshot
  if (!polling || !running.value) {
    info.value = await managerCall(() => props.api.get_resource_version(true))
  }
  schedulePoll()
}

function check() {
  if (blocked.value) return
  return run(async () => {
    job.value = { status: 'idle' }
    info.value = {
      ...info.value,
      update_available: null,
      remote_version: '',
      remote_display: '',
      error: null
    }
    info.value = await managerCall(() => props.api.get_resource_version(false), 180000)
  })
}

function install(local = false) {
  if (blocked.value || (!local && !canInstall.value)) return
  return run(async () => {
    const snapshot = local
      ? await props.api.install_local_resource()
      : await managerCall(() => props.api.start_resource_update())
    if (!snapshot || disposed) return
    deadline = performance.now() + 1800000
    job.value = snapshot
    info.value = { ...info.value, update_available: null }
    if (running.value) schedulePoll()
    else await refresh()
  })
}

onMounted(() => run(refresh))
onUnmounted(() => {
  disposed = true
  clearTimeout(timer)
})
</script>

<template>
  <div class="resource-update" :aria-busy="busy">
    <n-text depth="3"
      >同一数据目录下的实例共用 Mower 资源包。运行中的实例会在任务间歇加载新资源，无需重启。</n-text
    >
    <div class="version">
      <span
        >当前版本：<strong>{{
          info?.current_display || info?.current_version || '—'
        }}</strong></span
      >
      <n-text v-if="info?.current_display && info.current_version" depth="3">
        {{ info.current_version }}</n-text
      >
    </div>
    <resource-activity-times :metadata="info?.current_metadata" />
    <n-alert v-if="error" type="error" role="alert">{{ error }}</n-alert>
    <n-alert
      v-if="job.status !== 'idle'"
      :type="job.status === 'error' ? 'error' : running ? 'info' : 'success'"
      role="status"
    >
      {{ job.message }}
      <n-progress
        v-if="running"
        type="line"
        :percentage="job.progress ?? 100"
        :show-indicator="job.progress != null"
        processing
      />
    </n-alert>
    <n-alert v-else-if="info?.error" type="error" role="alert">{{ info.error }}</n-alert>
    <n-alert
      v-else-if="info?.update_available != null"
      :type="info.update_available ? 'info' : 'success'"
      role="status"
    >
      {{ info.update_available ? '可更新至' : '已是最新版本' }}
      {{ info.remote_display }} {{ info.remote_version }}
    </n-alert>
    <div class="actions">
      <n-button :disabled="busy" @click="run(refresh)">刷新状态</n-button>
      <n-button :disabled="blocked" @click="check">检查更新</n-button>
      <n-button type="primary" :disabled="!canInstall" @click="install()">下载并安装</n-button>
    </div>
    <div class="local">
      <n-text depth="3">已有完整资源包或 OTA 增量包？可直接安装本地 ZIP 文件。</n-text>
      <n-button :disabled="blocked" @click="install(true)">选择并安装本地资源包</n-button>
    </div>
  </div>
</template>

<style scoped>
.resource-update {
  display: grid;
  gap: 14px;
  overflow-wrap: anywhere;
}
.version,
.actions,
.local {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 8px;
}
.actions,
.local {
  justify-content: flex-end;
  row-gap: 8px;
}
.local {
  border-top: 1px solid var(--mower-divider);
  padding-top: 14px;
}
.local > :first-child {
  margin-right: auto;
}
</style>
