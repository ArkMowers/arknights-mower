<script setup>
import { computed, inject, onBeforeUnmount, ref } from 'vue'
import { onFirstPanelVisit } from '@/composables/firstPanelVisit'
import { copyMowerTestText } from '../utils/copyMowerTestText'
import SkeletonField from './SkeletonField.vue'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsNote from '@/configuration/kit/SettingsNote.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'

const axios = inject('axios')
const base = `${import.meta.env.VITE_HTTP_URL || ''}/network`
const headers = { 'X-Mower-Settings': '1' }
const httpProxy = ref('')
const githubProxy = ref('')
const githubToken = ref('')
const savedSettings = ref({ http_proxy: '', github_proxy: '', github_token: '' })
const loading = ref(true)
const ready = ref(false)
const saving = ref(false)
const testing = ref(false)
const error = ref('')
const saved = ref(false)
const results = ref([])
const copyStatus = ref('')
const dirty = computed(
  () =>
    httpProxy.value !== savedSettings.value.http_proxy ||
    githubProxy.value !== savedSettings.value.github_proxy ||
    githubToken.value !== savedSettings.value.github_token
)
let timer
let saveRequest
let revision = 0

function errorMessage(err) {
  return err.response?.data?.message || err.message || '操作失败，请重试'
}

function values() {
  return {
    http_proxy: httpProxy.value,
    github_proxy: githubProxy.value,
    github_token: githubToken.value
  }
}

function apply(data) {
  httpProxy.value = data.http_proxy
  githubProxy.value = data.github_proxy
  githubToken.value = data.github_token || ''
  savedSettings.value = {
    http_proxy: data.http_proxy,
    github_proxy: data.github_proxy,
    github_token: data.github_token || ''
  }
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const { data } = await axios.get(`${base}/settings`)
    if (!data.ok) throw new Error(data.message)
    apply(data)
    ready.value = true
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    loading.value = false
  }
}

function changed() {
  revision += 1
  clearTimeout(timer)
  error.value = ''
  results.value = []
  copyStatus.value = ''
  saved.value = false
  timer = setTimeout(save, 600)
}

async function save() {
  clearTimeout(timer)
  if (!ready.value) return false
  if (saveRequest) {
    await saveRequest
    return dirty.value ? save() : true
  }
  if (!dirty.value) return true
  const submittedRevision = revision
  const submitted = values()
  const payload = { ...submitted }
  if (submitted.github_token === savedSettings.value.github_token) delete payload.github_token
  saving.value = true
  saveRequest = (async () => {
    try {
      const { data } = await axios.post(`${base}/settings`, payload, { headers })
      if (!data.ok) throw new Error(data.message)
      savedSettings.value = {
        http_proxy: data.http_proxy,
        github_proxy: data.github_proxy,
        github_token: data.github_token || ''
      }
      // A slower response must never overwrite text entered after it was sent.
      if (revision === submittedRevision) {
        apply(data)
        saved.value = true
        error.value = ''
      } else if (githubToken.value === submitted.github_token) {
        githubToken.value = savedSettings.value.github_token
      }
      return true
    } catch (err) {
      if (revision === submittedRevision) error.value = errorMessage(err)
      return false
    }
  })()
  const success = await saveRequest
  saveRequest = null
  saving.value = false
  if (revision !== submittedRevision && dirty.value) return save()
  return success
}

async function testConnection() {
  testing.value = true
  results.value = []
  copyStatus.value = ''
  let testedRevision = revision
  try {
    if (!(await save())) return
    testedRevision = revision
    // Direct GitHub and four stations each allow 10s to connect and 10s to read.
    const { data } = await axios.post(`${base}/test`, {}, { headers, timeout: 105000 })
    if (!data.ok) throw new Error(data.message)
    if (revision === testedRevision) {
      if (
        data.settings.http_proxy !== savedSettings.value.http_proxy ||
        data.settings.github_proxy !== savedSettings.value.github_proxy ||
        (data.settings.github_token || '') !== savedSettings.value.github_token
      ) {
        throw new Error('代理设置已被其他实例修改，请重新加载后测试')
      }
      results.value = data.results
    }
  } catch (err) {
    if (revision === testedRevision) error.value = errorMessage(err)
  } finally {
    testing.value = false
  }
}

async function copyResult() {
  const lines = [
    error.value,
    ...results.value.map((item) => `${item.label}：${item.message}（${item.elapsed_ms} ms）`)
  ].filter(Boolean)
  copyStatus.value = (await copyMowerTestText(lines.join('\n')))
    ? '已复制'
    : '复制失败，请手动选择文字'
}

const panel = ref(null)
onFirstPanelVisit(panel, load)
defineExpose({ save })
onBeforeUnmount(() => {
  clearTimeout(timer)
  void save()
})
</script>

<template>
  <SettingsGroup
    ref="panel"
    anchor="proxy"
    title="代理与下载"
    description="所有实例共用，适用于更新检查及 Mower、MAA 和资源下载。"
    :aria-busy="loading || null"
  >
    <template #actions>
      <span class="settings-status" role="status">
        <template v-if="saving">正在保存…</template>
        <template v-else-if="dirty && !error">等待保存…</template>
        <span v-else-if="saved && !dirty && !error" class="settings-status--success"
          >已保存，对新连接生效</span
        >
      </span>
    </template>
    <SettingsNote v-if="error" type="error">{{ error }}</SettingsNote>
    <!-- 读取中照常显示标签和说明，输入框的位置先画占位块，读完后在原处换成输入框。 -->
    <SettingsRow
      label="全局网络代理"
      description="支持 HTTP(S) 和 SOCKS5。留空时沿用启动环境的代理设置。"
    >
      <SkeletonField v-if="loading" class="network-input-placeholder" width="14em" />
      <n-input
        v-else
        v-model:value="httpProxy"
        :input-props="{ 'aria-label': '全局网络代理', spellcheck: false }"
        placeholder="例如 socks5h://127.0.0.1:7897"
        :disabled="loading || !ready"
        clearable
        @update:value="changed"
        @blur="save"
      />
    </SettingsRow>
    <SettingsRow
      label="GitHub 下载代理站点"
      description="填写后仅使用指定站点。留空时先直连，失败后自动尝试代理。设置 GitHub Token 后此项失效。"
    >
      <SkeletonField v-if="loading" class="network-input-placeholder" width="12em" />
      <n-input
        v-else
        v-model:value="githubProxy"
        :input-props="{ 'aria-label': 'GitHub 下载代理站点', spellcheck: false }"
        placeholder="留空时自动选择下载方式"
        :disabled="loading || !ready"
        clearable
        @update:value="changed"
        @blur="save"
      />
      <template #extra>
        <details class="settings-details">
          <summary>代理范围与尝试顺序</summary>
          <p>
            仅用于下载 GitHub 安装包、资源包和原始文件。站点地址示例为 https://ghfast.top/。
            自动模式依次尝试 ghfast.top、gh-proxy.com、gh-proxy.org、edgeone.gh-proxy.org。
          </p>
        </details>
      </template>
    </SettingsRow>
    <SettingsRow label="GitHub Token" stacked>
      <template #description>
        设置后，检查更新和下载时直连 GitHub，不经过下载代理站点或镜像。全局网络代理仍生效。 Token
        保存在本机共享网络配置中，请勿分享。
        <a
          class="settings-link"
          href="https://github.com/settings/personal-access-tokens/new"
          target="_blank"
          rel="noopener noreferrer"
          >创建 GitHub Token</a
        >
      </template>
      <SkeletonField v-if="loading" class="network-input-placeholder" width="10em" />
      <n-input
        v-else
        v-model:value="githubToken"
        type="password"
        show-password-on="click"
        :input-props="{ 'aria-label': 'GitHub Token', autocomplete: 'off', spellcheck: false }"
        placeholder="留空时按上述代理设置下载"
        :disabled="loading || !ready"
        clearable
        @update:value="changed"
        @blur="save"
      />
      <template #extra>
        <details class="settings-details">
          <summary>Token 权限设置</summary>
          <p>
            填写名称和有效期，Repository access 选择 Public repositories，不添加额外权限。 使用
            classic token 时，请勿勾选任何 scope。
          </p>
        </details>
      </template>
    </SettingsRow>
    <SettingsRow
      label="GitHub 连接"
      description="测试文件下载。已设置 Token 时一并验证 API 访问权限。"
    >
      <n-button v-if="!ready && !loading" @click="load">重新加载</n-button>
      <n-button v-if="error || results.length" :disabled="testing" @click="copyResult">
        复制结果
      </n-button>
      <n-button
        type="primary"
        :loading="testing"
        :disabled="loading || !ready || testing"
        @click="testConnection"
        >测试连接</n-button
      >
      <template v-if="testing || results.length || copyStatus" #extra>
        <p v-if="copyStatus" class="settings-status" role="status">{{ copyStatus }}</p>
        <p v-if="testing" class="settings-status" role="status">正在测试 GitHub 文件下载路径…</p>
        <section
          v-if="results.length"
          class="network-results"
          aria-label="连接测试结果"
          aria-live="polite"
        >
          <div v-for="result in results" :key="result.label" class="network-result">
            <div class="network-result-heading">
              <strong>{{ result.label }}</strong>
              <n-tag size="small" :bordered="false" :type="result.ok ? 'success' : 'error'">{{
                result.ok ? '连接成功' : '连接失败'
              }}</n-tag>
              <span class="network-latency">{{ result.elapsed_ms }} ms</span>
            </div>
            <p>{{ result.message }}</p>
          </div>
        </section>
      </template>
    </SettingsRow>
  </SettingsGroup>
</template>

<style scoped>
.network-results {
  display: grid;
  gap: 10px;
  padding: 12px 14px;
  border-radius: var(--settings-radius-small, 8px);
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-control-surface);
}

.network-result-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  margin-bottom: 4px;
  font-size: 13px;
}

.network-result-heading strong {
  font-weight: 500;
}

.network-result p {
  margin: 0;
  color: var(--mower-text-muted);
  font-size: 12.5px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.network-latency {
  margin-left: auto;
  color: var(--mower-text-muted);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
</style>
