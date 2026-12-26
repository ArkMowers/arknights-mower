<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import SettingsChoice from '@/components/SettingsChoice.vue'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'
import { managerCall } from './bridge'
import ManagerResourceUpdate from './ManagerResourceUpdate.vue'
import ManagerSoftwareUpdate from './ManagerSoftwareUpdate.vue'

const props = defineProps({ api: { type: Object, required: true } })
const tab = ref('network')
const busy = ref(false)
const error = ref('')
const notice = ref('')
const network = ref({ http_proxy: '', github_proxy: '', github_token: '' })
const originalNetwork = ref(null)
const networkDisabled = computed(() => busy.value || !originalNetwork.value)
const networkDirty = computed(
  () =>
    !!originalNetwork.value &&
    Object.keys(network.value).some((key) => network.value[key] !== originalNetwork.value[key])
)
const updatePanel = ref(null)
const pending = computed(() => busy.value || !!updatePanel.value?.busy)
defineExpose({ busy: pending, networkDirty })
const groups = ref([])
const groupErrors = ref([])
const selectedTarget = ref(null)
const maaChannels = [
  { label: '正式版', value: 'stable' },
  { label: '公测版', value: 'beta' }
]
const channel = ref('stable')
const component = ref('core')
const job = ref({ status: 'idle' })
const storage = ref([])
const cleanup = ref(null)
const days = ref(7)
const categories = ref(['log', 'screenshot'])
const group = computed(() => groups.value.find((item) => item.target === selectedTarget.value))
const configuredChannels = computed(() =>
  group.value?.channels
    .map((value) => maaChannels.find((item) => item.value === value)?.label || value)
    .join('、')
)
const canUpdate = computed(
  () =>
    job.value.status === 'completed' &&
    job.value.action === 'check' &&
    job.value.result?.available &&
    job.value.target === selectedTarget.value &&
    job.value.channel === channel.value &&
    job.value.component === component.value &&
    !group.value?.running
)
let timer
let disposed = false
let jobDeadline = 0

const bytes = (value) => `${(value / 1024 / 1024).toFixed(1)} MiB`
async function run(action) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    return await managerCall(action)
  } catch (failure) {
    error.value = failure?.message || '操作失败，请重试'
  } finally {
    busy.value = false
  }
}
async function loadNetwork() {
  await run(async () => {
    const values = await props.api.get_network_settings()
    if (disposed) return
    network.value = { ...values }
    originalNetwork.value = { ...values }
  })
}
async function saveNetwork() {
  await run(async () => {
    const values = await props.api.save_network_settings(
      { ...network.value },
      originalNetwork.value
    )
    if (disposed) return
    network.value = { ...values }
    originalNetwork.value = { ...values }
    notice.value = '网络配置已保存，后续网络请求使用新设置。'
  })
}
async function loadMaa() {
  await run(async () => {
    const result = await props.api.get_maa_installations()
    if (disposed) return
    groups.value = result.groups
    groupErrors.value = result.errors
    if (!groups.value.some((item) => item.target === selectedTarget.value))
      selectedTarget.value = groups.value[0]?.target || null
    job.value = await props.api.get_maintenance_status()
    if (job.value.status === 'running') {
      jobDeadline = performance.now() + 1800000
      scheduleJob()
    }
  })
}
function scheduleJob() {
  clearTimeout(timer)
  if (!disposed) timer = setTimeout(pollJob, 1000)
}
async function pollJob() {
  try {
    const snapshot = await managerCall(() => props.api.get_maintenance_status())
    if (disposed) return
    job.value = snapshot
    if (snapshot.status === 'running') {
      if (performance.now() >= jobDeadline) throw new Error('维护仍在进行，请重新加载状态')
      scheduleJob()
    }
  } catch (failure) {
    if (!disposed) error.value = failure?.message || '无法读取维护状态，请重新加载'
  }
}
async function maintenance(action) {
  await run(async () => {
    const result = await props.api.start_maa_maintenance(
      selectedTarget.value,
      channel.value,
      component.value,
      action
    )
    if (result?.ok === false) throw new Error(result.message)
    jobDeadline = performance.now() + 1800000
    await pollJob()
  })
}
async function loadStorage() {
  await run(async () => {
    const result = await props.api.get_storage_usage()
    if (!disposed) storage.value = result.rows
  })
}
async function clean() {
  const target = cleanup.value
  cleanup.value = null
  if (!target) return
  await run(async () => {
    const result = await props.api.clean_instance_storage(
      target.idx,
      { name: target.name, path: target.path },
      [...categories.value],
      days.value
    )
    if (result?.ok === false) throw new Error(result.message)
    notice.value = `已删除 ${result.deleted} 个文件，释放 ${bytes(result.freed)}。${result.errors.join('；')}`
    const current = await props.api.get_storage_usage()
    if (!disposed) storage.value = current.rows
  })
}
function changeTab(value) {
  if (pending.value) return
  tab.value = value
  error.value = notice.value = ''
  if (value === 'maa') loadMaa()
  else if (value === 'storage') loadStorage()
  else if (value === 'network' && !networkDirty.value) loadNetwork()
}
onMounted(loadNetwork)
onUnmounted(() => {
  disposed = true
  clearTimeout(timer)
})
</script>

<template>
  <div class="manager-tools" :aria-busy="pending">
    <n-alert v-if="error" type="error" role="alert">{{ error }}</n-alert>
    <n-alert v-if="notice" type="success" role="status">{{ notice }}</n-alert>
    <n-tabs
      :value="tab"
      type="line"
      :theme-overrides="{ tabGapMediumLine: '18px' }"
      @update:value="changeTab"
    >
      <n-tab-pane name="network" tab="网络代理" :disabled="pending">
        <SettingsGroup
          title="代理与下载"
          description="同一数据目录下的实例共用这些设置。保存后用于后续请求。"
        >
          <template #actions>
            <n-tag v-if="networkDirty" size="small" :bordered="false" type="warning">未保存</n-tag>
          </template>
          <SettingsRow
            label="全局网络代理"
            description="支持 HTTP(S) 和 SOCKS5。留空时沿用启动环境的设置。"
          >
            <n-input
              v-model:value="network.http_proxy"
              :input-props="{ 'aria-label': '全局网络代理', spellcheck: false }"
              placeholder="例如 http://127.0.0.1:7890"
              :disabled="networkDisabled"
            />
          </SettingsRow>
          <SettingsRow
            label="GitHub 下载代理"
            description="留空时先直连 GitHub，失败后自动尝试镜像站点。"
          >
            <n-input
              v-model:value="network.github_proxy"
              :input-props="{ 'aria-label': 'GitHub 下载代理', spellcheck: false }"
              placeholder="下载代理地址"
              :disabled="networkDisabled"
            />
          </SettingsRow>
          <SettingsRow
            label="GitHub Token"
            stacked
            description="填写后，检查和下载会绕过 GitHub 下载代理，全局网络代理仍生效。"
          >
            <n-input
              v-model:value="network.github_token"
              type="password"
              show-password-on="click"
              :input-props="{
                'aria-label': 'GitHub Token',
                autocomplete: 'off',
                spellcheck: false
              }"
              placeholder="可选"
              :disabled="networkDisabled"
              clearable
            />
          </SettingsRow>
          <template #footer>
            <a
              class="settings-link"
              href="https://github.com/settings/personal-access-tokens/new"
              target="_blank"
              rel="noopener noreferrer"
              >创建 GitHub Token</a
            >
            时设置名称和有效期，选择 Public repositories，无需添加额外权限。Token
            保存在本机共享配置中，请勿分享。
          </template>
        </SettingsGroup>
        <div class="actions">
          <n-button :disabled="busy" @click="loadNetwork">{{
            networkDirty ? '放弃修改并重新加载' : '重新加载'
          }}</n-button>
          <n-button type="primary" :loading="busy" :disabled="networkDisabled" @click="saveNetwork"
            >保存网络配置</n-button
          >
        </div>
      </n-tab-pane>
      <n-tab-pane name="mower" tab="Mower 更新" :disabled="pending">
        <manager-software-update
          ref="updatePanel"
          :api="api"
          :disabled="job.status === 'running'"
        />
      </n-tab-pane>
      <n-tab-pane name="resource" tab="资源更新" :disabled="pending">
        <manager-resource-update
          ref="updatePanel"
          :api="api"
          :disabled="job.status === 'running'"
        />
      </n-tab-pane>
      <n-tab-pane name="maa" tab="MAA 更新" :disabled="pending">
        <n-alert v-for="message in groupErrors" :key="message" type="warning">{{
          message
        }}</n-alert>
        <n-empty v-if="!groups.length" description="尚无配置了 MAA 安装目录的实例">
          <template #extra>
            <n-button :disabled="busy" @click="loadMaa">刷新状态</n-button>
          </template>
        </n-empty>
        <template v-else>
          <SettingsGroup
            title="本次更新"
            description="使用 GitHub 官方源。本次选择不会改写实例的更新偏好。"
          >
            <SettingsRow label="MAA 安装目录" stacked>
              <template #description>
                {{ group?.instances.join('、') }} 使用此目录。已配置的更新通道为
                {{ configuredChannels }}。
              </template>
              <n-select
                v-model:value="selectedTarget"
                aria-label="MAA 安装目录"
                :options="groups.map((item) => ({ label: item.target, value: item.target }))"
                :disabled="busy || job.status === 'running'"
                :consistent-menu-width="false"
              />
            </SettingsRow>
            <SettingsRow label="更新内容">
              <SettingsChoice
                label="更新内容"
                v-model:value="component"
                :options="[
                  { label: 'MAA 本体', value: 'core' },
                  { label: 'MAA 资源', value: 'resource' }
                ]"
                :disabled="busy || job.status === 'running'"
              />
            </SettingsRow>
            <SettingsRow v-if="component === 'core'" label="本次更新通道">
              <SettingsChoice
                label="本次更新通道"
                v-model:value="channel"
                :options="maaChannels"
                :disabled="busy || job.status === 'running'"
              />
            </SettingsRow>
            <template #footer
              >更新前请停止使用此目录的所有实例，无需开启实例的“更新与维护”。维护期间关闭窗口会将管理器收起到托盘。</template
            >
          </SettingsGroup>
          <n-alert
            v-if="job.status !== 'idle'"
            :type="job.status === 'failed' ? 'error' : 'info'"
            role="status"
          >
            {{ job.message }}
            <p v-if="job.result?.latest">
              当前版本 {{ job.result.current || '未安装或版本未知' }}，最新版本
              {{ job.result.latest }}。
              {{ job.result.available ? '可更新' : '未发现可更新版本' }}
            </p>
            <n-progress
              v-if="job.status === 'running' && job.progress != null"
              type="line"
              :percentage="Math.round(job.progress * 100)"
            />
          </n-alert>
          <div class="actions">
            <n-button :disabled="busy" @click="loadMaa">刷新状态</n-button>
            <n-button :disabled="busy || job.status === 'running'" @click="maintenance('check')"
              >检查更新</n-button
            >
            <n-button type="primary" :disabled="busy || !canUpdate" @click="maintenance('update')"
              >更新所选目录</n-button
            >
          </div>
          <p v-if="group?.running" class="description">有实例正在运行，停止后请刷新状态。</p>
        </template>
      </n-tab-pane>
      <n-tab-pane name="storage" tab="存储清理" :disabled="pending">
        <SettingsGroup
          title="清理范围"
          description="仅清理已停止实例的文件，保留配置、排班和数据库。"
        >
          <SettingsRow label="文件类型">
            <n-checkbox-group v-model:value="categories" :disabled="busy" aria-label="文件类型">
              <n-space>
                <n-checkbox value="log">日志</n-checkbox>
                <n-checkbox value="screenshot">截图与报错归档</n-checkbox>
              </n-space>
            </n-checkbox-group>
          </SettingsRow>
          <SettingsRow
            label="保留天数"
            description="删除更早的文件。填 0 会删除所选类型的全部文件。"
          >
            <n-input-number
              v-model:value="days"
              :min="0"
              :max="3650"
              :precision="0"
              :disabled="busy"
              :input-props="{ 'aria-label': '保留天数' }"
            >
              <template #suffix>天</template>
            </n-input-number>
          </SettingsRow>
        </SettingsGroup>
        <SettingsGroup title="实例占用">
          <template #actions>
            <n-button :loading="busy" :disabled="busy" @click="loadStorage">刷新占用</n-button>
          </template>
          <n-empty v-if="!storage.length" class="settings-block" description="暂无实例" />
          <SettingsRow v-for="row in storage" :key="row.idx" :label="row.name">
            <template #description>
              日志 {{ bytes(row.log) }} · 截图与报错归档 {{ bytes(row.screenshot) }}
              <div v-if="row.warning">
                <n-text type="warning">{{ row.warning }}</n-text>
              </div>
              <div v-if="row.clean_reason">{{ row.clean_reason }}</div>
            </template>
            <n-button
              :aria-label="row.name + ' 清理文件'"
              :disabled="
                busy ||
                !row.path ||
                !row.can_clean ||
                !!row.warning ||
                !categories.length ||
                days == null
              "
              @click="cleanup = row"
              >清理…</n-button
            >
          </SettingsRow>
        </SettingsGroup>
      </n-tab-pane>
    </n-tabs>
    <n-modal
      :show="!!cleanup"
      preset="dialog"
      type="warning"
      title="清理实例文件"
      positive-text="确认清理"
      negative-text="取消"
      @positive-click="clean"
      @negative-click="cleanup = null"
      @close="cleanup = null"
      @update:show="
        (show) => {
          if (!show) cleanup = null
        }
      "
    >
      将删除“{{ cleanup?.name }}”的{{ categories.includes('log') ? '日志' : ''
      }}{{ categories.length > 1 ? '及' : ''
      }}{{ categories.includes('screenshot') ? '截图与报错归档' : '' }}中{{
        days ? `${days} 天前` : '全部'
      }}的文件，删除后无法撤销。
    </n-modal>
  </div>
</template>

<style scoped>
.manager-tools {
  min-width: 0;
  display: grid;
  gap: 12px;
}
.manager-tools > :deep(.n-tabs) {
  min-width: 0;
}
.description {
  color: var(--mower-text-muted);
  line-height: 1.65;
  overflow-wrap: anywhere;
  text-wrap: pretty;
}
.manager-tools :deep(.n-tab-pane) {
  padding-top: 18px;
}
.manager-tools :deep(.n-tab-pane > .n-alert) {
  margin-block: 12px;
}
.actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: flex-end;
  margin: 12px 0;
}
</style>
