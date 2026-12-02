<script setup>
import { inject, ref } from 'vue'
import { isRelayPage } from '@/utils/instanceToken'
import { useConfigStore } from '@/stores/config'
import { usePlanStore, useRescuePlanStore } from '@/stores/plan'
import { createSaveCoordinator } from '@/utils/configPersistence'
import { consumeImportResult, reloadImportedConfiguration } from '@/utils/configBackup'
import { downloadConfiguration } from '@/composables/configProfiles'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsNote from '@/configuration/kit/SettingsNote.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'

const axios = inject('axios')
const configStore = useConfigStore()
const planStore = usePlanStore()
const saves = createSaveCoordinator(configStore, planStore, [useRescuePlanStore()])
const savesPaused = saves.paused
const base = `${import.meta.env.VITE_HTTP_URL || ''}/config-backup`
const input = ref(null)
const busy = ref(false)
const error = ref('')
const selected = ref(null)
const filename = ref('')
const showConfirm = ref(false)
const savedResult = consumeImportResult()
const result = ref(savedResult?.recovery_path ? savedResult : null)
const pendingReload = ref(false)
const reloadRequired = ref(false)

async function message(err) {
  // Axios keeps JSON error responses as Blob when downloading a ZIP.
  if (err.response?.data instanceof Blob) {
    try {
      const body = JSON.parse(await err.response.data.text())
      if (body.message) return body.message
    } catch {
      /* Fall back to the transport error. */
    }
  }
  return err.response?.data?.message || err.message || '操作失败，请重试'
}

async function exportConfig() {
  busy.value = true
  error.value = ''
  try {
    await saves.drain()
    await downloadConfiguration(axios, `${base}/export`)
  } catch (err) {
    error.value = await message(err)
  } finally {
    busy.value = false
  }
}

async function selectFile(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file) return
  error.value = ''
  busy.value = true
  selected.value = null
  try {
    if (!/\.zip$/i.test(file.name)) throw new Error('请选择包含 config 文件夹的 ZIP 备份')
    selected.value = file
    filename.value = file.name
    showConfirm.value = true
  } catch (err) {
    error.value = await message(err)
  } finally {
    busy.value = false
  }
}

async function importConfig() {
  if (busy.value || reloadRequired.value || savesPaused.value) return
  busy.value = true
  error.value = ''
  let attempted = false
  try {
    await saves.pauseAndDrain()
    const form = new FormData()
    form.append('backup', selected.value)
    attempted = true
    const { data } = await axios.post(`${base}/import`, form, {
      headers: { 'X-Mower-Settings': '1' }
    })
    if (!data.ok) {
      attempted = false
      throw new Error(data.message)
    }
    result.value = data
    showConfirm.value = false
    pendingReload.value = true
    reloadRequired.value = true
    // Keep old stores paused until the page reloads with the imported values.
    reload()
  } catch (err) {
    error.value = pendingReload.value
      ? `配置已恢复，但自动刷新未完成，请重试刷新页面：${await message(err)}`
      : await message(err)
    showConfirm.value = false
    const detail = err.response?.data
    const changed = (detail?.code || detail?.error) === 'configuration_changed'
    const rejected = err.response?.status >= 400 && err.response.status < 500
    if (!pendingReload.value && !changed && (!attempted || rejected)) saves.resume()
    else reloadRequired.value = true
  } finally {
    busy.value = false
  }
}

function reload() {
  reloadImportedConfiguration(pendingReload.value ? result.value : null)
}
</script>

<template>
  <SettingsGroup
    anchor="backup"
    title="完整备份与恢复"
    description="备份包含账号、密码和密钥，请妥善保管。"
    class="config-backup"
  >
    <SettingsRow
      label="导出完整备份"
      description="把当前实例的设置、排班与本地数据打包为 ZIP。"
      data-settings-label="导出完整备份"
    >
      <n-button :loading="busy" :disabled="busy || savesPaused" @click="exportConfig">
        导出完整备份
      </n-button>
    </SettingsRow>
    <SettingsRow
      v-if="!isRelayPage()"
      label="恢复当前配置"
      description="用 ZIP 备份覆盖当前档案的设置与对应数据，不新建档案；恢复前自动备份现有数据。"
      data-settings-label="恢复当前配置"
    >
      <n-button :disabled="busy || savesPaused" @click="input.click()">恢复当前配置</n-button>
      <input
        ref="input"
        type="file"
        accept=".zip,application/zip"
        aria-label="选择完整配置备份"
        hidden
        @change="selectFile"
      />
    </SettingsRow>
    <SettingsNote v-if="error" type="error">{{ error }}</SettingsNote>
    <SettingsNote v-if="reloadRequired && !pendingReload">
      恢复结果尚未确认，配置自动保存保持暂停。请重新加载页面后继续编辑。
      <template #action>
        <n-button size="small" @click="reload">重新加载页面</n-button>
      </template>
    </SettingsNote>
    <SettingsNote v-if="result" type="success">
      <strong>当前配置已恢复</strong>
      <div>{{ result.message }}</div>
      <div class="recovery-path">恢复前备份：{{ result.recovery_path }}</div>
      <template v-if="pendingReload" #action>
        <n-button size="small" @click="reload">重试刷新页面</n-button>
      </template>
    </SettingsNote>
    <template #footer>
      <details class="config-backup-details" data-settings-label="备份内容与恢复说明">
        <summary>备份包含什么、恢复时保留什么</summary>
        <dl>
          <div>
            <dt>备份内容</dt>
            <dd>
              当前实例的 config 配置文件与 tmp 数据表、库存和记录，不包含
              state.json。主排班和所有备用排班都在 plan.json
              中，数据库包含专精计划和历史数据。资源包、更新文件、其他实例及浏览器偏好不在备份中。
            </dd>
          </div>
          <div>
            <dt>恢复时保留</dt>
            <dd>
              当前管理页面端口、访问令牌和网络代理，以及需要重启才生效的托盘和窗口尺寸。其余设置与数据按备份恢复，备份中没有的数据文件保持不变。
            </dd>
          </div>
          <div>
            <dt>恢复后加载</dt>
            <dd>
              恢复前自动备份现有设置及 tmp
              数据，恢复后清空调度状态缓存。成功后自动刷新页面，无需重启
              Mower，且这次刷新不会自动开始任务。
            </dd>
          </div>
        </dl>
      </details>
    </template>
  </SettingsGroup>
  <n-modal
    v-model:show="showConfirm"
    preset="dialog"
    title="恢复当前配置"
    positive-text="确认恢复"
    negative-text="取消"
    :loading="busy"
    :closable="!busy"
    :mask-closable="!busy"
    :close-on-esc="!busy"
    :negative-button-props="{ disabled: busy }"
    :positive-button-props="{ disabled: busy }"
    @positive-click="importConfig"
  >
    将使用「{{ filename }}」恢复设置及备份内的 tmp 数据表、库存和记录，覆盖对应本机数据，
    未包含的数据文件保持不变。保留当前管理页面端口、访问令牌和网络代理。请先停止
    Mower；恢复前会自动生成备份。托盘和窗口尺寸保持不变，恢复成功后自动刷新页面加载当前档案，
    无需重启 Mower，且此次刷新不会自动开始任务。
  </n-modal>
</template>

<style scoped>
.recovery-path {
  color: var(--mower-text-muted);
  overflow-wrap: anywhere;
}

.config-backup-details summary {
  width: fit-content;
  cursor: pointer;
  color: var(--mower-text);
}

.config-backup-details summary:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: 2px;
}

.config-backup-details dl {
  display: grid;
  gap: 10px;
  margin: 10px 0 0;
}

.config-backup-details dt {
  margin-bottom: 2px;
  color: var(--mower-text);
  font-size: 13px;
}

.config-backup-details dd {
  margin: 0;
}
</style>
