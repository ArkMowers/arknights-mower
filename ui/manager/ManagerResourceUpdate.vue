<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import ResourceUpdatePanel from '@/components/ResourceUpdatePanel.vue'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'
import { managerCall } from './bridge'

const props = defineProps({ api: { type: Object, required: true }, disabled: Boolean })
const info = ref({})
const checking = ref(false)
const job = ref({ status: 'idle' })
const busy = ref(false)
defineExpose({ busy: computed(() => busy.value) })
const error = ref('')
const running = computed(() => job.value.status === 'running')
const blocked = computed(() => busy.value || running.value || props.disabled)
const canInstall = computed(
  () =>
    !blocked.value &&
    info.value.update_available === true &&
    !!info.value.remote_version &&
    !info.value.error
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
    checking.value = true
    try {
      info.value = await managerCall(() => props.api.get_resource_version(false), 180000)
    } finally {
      checking.value = false
    }
  })
}

function install(local = false) {
  if (blocked.value || (!local && !canInstall.value)) return
  return run(async () => {
    const snapshot = local
      ? await props.api.install_local_resource()
      : await managerCall(() => props.api.start_resource_update(info.value.remote_version))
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
  <SettingsGroup :aria-busy="busy">
    <div class="settings-block update-card">
      <n-alert v-if="error" type="error" role="alert">{{ error }}</n-alert>
      <ResourceUpdatePanel
        :info="info"
        :job="job.status === 'idle' ? null : job"
        :loading="checking"
        :installing="running"
        :can-install="canInstall"
        :disabled="blocked"
        @check="check"
        @install="install()"
      >
        <template #actions>
          <n-button :disabled="busy" @click="run(refresh)">刷新状态</n-button>
        </template>
      </ResourceUpdatePanel>
    </div>
    <SettingsRow label="本地安装" description="支持完整资源包和对应当前版本的 OTA 增量包（ZIP）。">
      <n-button :disabled="blocked" @click="install(true)">选择并安装本地资源包</n-button>
    </SettingsRow>
  </SettingsGroup>
</template>
