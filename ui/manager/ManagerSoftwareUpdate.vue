<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import SettingsChoice from '@/components/SettingsChoice.vue'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'
import '@/styles/updates.css'
import { managerCall } from './bridge'

const props = defineProps({ api: { type: Object, required: true }, disabled: Boolean })
const info = ref(null)
const channel = ref('stable')
const background = ref(false)
const checked = ref(null)
const confirmation = ref(null)
const job = ref({ status: 'idle' })
const busy = ref(false)
defineExpose({ busy: computed(() => busy.value) })
const error = ref('')
const running = computed(() => job.value.status === 'running')
const blocked = computed(() => !info.value || info.value.blockers.length > 0)
const channels = computed(() =>
  (info.value?.channels || []).map((item) => ({
    ...item,
    disabled:
      item.value === 'dev' && info.value.deployment !== 'source' && info.value.platform !== 'win32'
  }))
)
let timer
let disposed = false
let deadline = 0
async function run(action, timeout = 15000) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    return await managerCall(action, timeout)
  } catch (failure) {
    if (!disposed) error.value = failure?.message || '操作失败，请重试'
  } finally {
    busy.value = false
  }
}
async function poll() {
  clearTimeout(timer)
  const result = await managerCall(() => props.api.get_mower_update_status())
  if (disposed) return
  job.value = result
  if (result.status === 'running') {
    if (performance.now() >= deadline) throw new Error('更新仍在进行，请刷新状态')
    timer = setTimeout(
      () =>
        poll().catch((failure) => {
          if (!disposed) error.value = failure.message
        }),
      2000
    )
  }
}
async function load() {
  await run(async () => {
    const result = await props.api.get_mower_update_info()
    if (disposed) return
    if (!info.value) {
      channel.value = result.settings.channel
      background.value = result.settings.background
    }
    info.value = result
    deadline = performance.now() + 2700000
    await poll()
  })
}
async function check() {
  checked.value = null
  await run(async () => {
    const result = await props.api.check_mower_update(channel.value)
    if (!disposed) checked.value = result
  }, 120000)
}
function requestInstall() {
  if (props.disabled || busy.value || running.value || blocked.value || !checked.value?.available)
    return
  confirmation.value = { ...checked.value, background: background.value }
}
async function install() {
  const target = confirmation.value
  confirmation.value = null
  if (!target || props.disabled) return
  await run(async () => {
    await props.api.start_mower_update(target.check_id, target.background)
    checked.value = null
    deadline = performance.now() + 2700000
    await poll()
  }, 120000)
}
async function cancel() {
  await run(async () => {
    await props.api.cancel_mower_update(job.value.id)
    await poll()
  })
}
watch(channel, () => {
  checked.value = null
})
onMounted(load)
onUnmounted(() => {
  disposed = true
  clearTimeout(timer)
})
</script>

<template>
  <div class="software-update" :aria-busy="busy">
    <n-alert v-if="error" type="error" role="alert">{{ error }}</n-alert>
    <n-alert v-for="message in info?.blockers || []" :key="message" type="warning">{{
      message
    }}</n-alert>
    <SettingsGroup>
      <div class="settings-block update-card">
        <div class="update-overview">
          <div class="update-installed">
            <span class="update-caption">当前版本</span>
            <strong class="update-version">{{ info?.version || '—' }}</strong>
            <span v-if="info" class="update-caption">{{
              info.deployment === 'source' ? '源码部署' : 'Release 独立包'
            }}</span>
          </div>
          <div class="update-actions">
            <n-button :disabled="busy" @click="load">刷新状态</n-button>
            <n-button
              :loading="busy"
              :disabled="busy || running || disabled || !info"
              @click="check"
              >检查更新</n-button
            >
            <n-button
              type="primary"
              :disabled="busy || running || disabled || blocked || !checked?.available"
              @click="requestInstall"
              >下载并安装</n-button
            >
            <n-button v-if="running && job.cancellable" :disabled="busy" @click="cancel"
              >取消更新</n-button
            >
          </div>
        </div>
        <div v-if="checked" class="update-status" role="status">
          <n-tag size="small" :bordered="false" :type="checked.available ? 'warning' : 'success'">
            {{ checked.available ? '可更新' : '已与渠道一致' }}
          </n-tag>
          <span>目标版本 {{ checked.version }}</span>
          <span v-if="checked.message" class="update-caption">{{ checked.message }}</span>
        </div>
      </div>
      <SettingsRow
        label="本次更新渠道"
        :description="channels.find((item) => item.value === channel)?.description"
      >
        <SettingsChoice
          label="本次更新渠道"
          v-model:value="channel"
          :options="channels"
          :disabled="busy || running || disabled || !info"
        />
      </SettingsRow>
      <SettingsRow
        label="更新后后台静默重启"
        description="安装更新后，管理器和此安装目录下原本运行的实例都会重启。"
      >
        <n-switch
          aria-label="更新后后台静默重启"
          v-model:value="background"
          :disabled="busy || running || disabled"
        />
      </SettingsRow>
    </SettingsGroup>
    <n-alert
      v-if="job.status !== 'idle'"
      :type="job.status === 'failed' ? 'error' : 'info'"
      role="status"
    >
      {{ job.message }}
      <p v-if="job.status === 'running'">
        更新程序会暂时关闭此窗口，完成后恢复管理器和原本运行的实例。
      </p>
    </n-alert>
    <n-modal
      :show="!!confirmation"
      preset="dialog"
      type="warning"
      title="确认安装并重启？"
      positive-text="确认安装"
      negative-text="取消"
      @positive-click="install"
      @negative-click="confirmation = null"
      @close="confirmation = null"
      @update:show="
        (show) => {
          if (!show) confirmation = null
        }
      "
    >
      将安装 {{ confirmation?.version }}，并重启管理器及同一安装目录下的
      {{ info?.instances.length || 0 }}
      个运行实例。原本运行中的实例保留已保存的心情、位置和任务队列继续运行。安装失败时尝试恢复原版本。
    </n-modal>
  </div>
</template>

<style scoped>
.software-update {
  min-width: 0;
  display: grid;
  gap: 12px;
}
</style>
