<script setup>
import { computed, inject, onMounted, onUnmounted, ref } from 'vue'

import { useConfigStore } from '@/stores/config'
import { instanceToken } from '@/utils/instanceToken'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsNote from '@/configuration/kit/SettingsNote.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'

const config = useConfigStore()
const axios = inject('axios')
const base = `${import.meta.env.VITE_HTTP_URL || ''}/relay/settings`
const enabled = ref(false)
const origin = ref('')
const tokenReady = ref(false)
const username = ref('')
const credential = ref('')
const password = ref('')
const credentialSaved = ref(false)
const passwordSaved = ref(false)
const status = ref('尚未连接')
const busy = ref(false)
const ready = ref(false)
const error = ref('')
const canEnable = computed(
  () => tokenReady.value && !!config.webview.token && config.webview.token === instanceToken()
)
const url = computed(() => {
  if (!origin.value || !canEnable.value) return ''
  const link = new URL(origin.value)
  link.hash = new URLSearchParams({ token: config.webview.token }).toString()
  return link.href
})
let timer
let active = false
let disposed = false

function updateStatus(data) {
  status.value = data.message
  origin.value = data.url
  tokenReady.value = data.token_ready
}

function apply(data) {
  active = data.enabled
  enabled.value = data.enabled
  username.value = data.username
  credentialSaved.value = data.credential_saved
  passwordSaved.value = data.password_saved
  updateStatus(data)
}

async function load() {
  try {
    const { data } = await axios.get(base)
    if (!disposed) {
      apply(data)
      ready.value = true
    }
  } catch (err) {
    if (!disposed) error.value = err.response?.data?.message || '请在本机 Mower 中配置远程访问'
  }
}

async function refreshStatus() {
  try {
    const { data } = await axios.get(base)
    if (!disposed && !busy.value) updateStatus(data)
  } catch {
    // Configuration errors stay visible until the next explicit save.
  } finally {
    if (!disposed && active) timer = setTimeout(refreshStatus, 10000)
  }
}

async function toggle(value) {
  enabled.value = value
  if (!value) {
    credential.value = ''
    password.value = ''
    error.value = ''
    if (active) await save()
  }
}

async function save() {
  busy.value = true
  error.value = ''
  try {
    const { data } = await axios.post(
      base,
      enabled.value
        ? {
            enabled: true,
            username: username.value,
            credential: credential.value,
            password: password.value
          }
        : { enabled: false },
      { headers: { 'X-Mower-Settings': '1' } }
    )
    if (!disposed) {
      apply(data)
      credential.value = ''
      password.value = ''
      clearTimeout(timer)
      if (active) timer = setTimeout(refreshStatus, 1000)
    }
  } catch (err) {
    if (!disposed) {
      if (!enabled.value) enabled.value = active
      error.value = err.response?.data?.message || '中转设置保存失败'
    }
  } finally {
    busy.value = false
  }
}

onMounted(async () => {
  await load()
  if (!disposed && ready.value && active) timer = setTimeout(refreshStatus, 10000)
})
onUnmounted(() => {
  disposed = true
  clearTimeout(timer)
})
</script>

<template>
  <SettingsGroup
    anchor="relay"
    title="远程访问（中转）"
    description="没有公网地址时，可以通过中转服务从外网打开 Mower。中转凭据由中转服务的管理员发放。"
  >
    <SettingsRow label="启用中转">
      <template v-if="ready && !canEnable" #description>
        请先设置访问 Token，保存并重启实例后即可启用中转。
      </template>
      <n-switch
        :value="enabled"
        :disabled="!ready || busy || (!enabled && !canEnable)"
        aria-label="启用中转"
        @update:value="toggle"
      />
    </SettingsRow>
    <SettingsNote v-if="error" type="error">{{ error }}</SettingsNote>
    <template v-if="enabled">
      <SettingsRow label="中转凭据" description="管理员发放给你的独立凭据。">
        <n-input
          v-model:value="credential"
          type="password"
          show-password-on="click"
          :disabled="!ready || busy"
          :placeholder="credentialSaved ? '留空继续使用已保存的凭据' : '填写中转凭据'"
          :maxlength="256"
          :input-props="{ 'aria-label': '中转凭据', autocomplete: 'off' }"
        />
      </SettingsRow>
      <SettingsRow label="登录用户名" description="打开远程访问链接后用于登录。">
        <n-input
          v-model:value="username"
          :disabled="!ready || busy"
          :maxlength="64"
          :input-props="{ 'aria-label': '登录用户名', autocomplete: 'off' }"
        />
      </SettingsRow>
      <SettingsRow label="登录密码">
        <n-input
          v-model:value="password"
          type="password"
          show-password-on="click"
          :disabled="!ready || busy"
          :placeholder="passwordSaved ? '留空继续使用已保存的密码' : '设置登录密码'"
          :input-props="{ 'aria-label': '登录密码', autocomplete: 'new-password' }"
        />
      </SettingsRow>
      <SettingsRow label="连接状态" :description="status">
        <n-button
          type="primary"
          :loading="busy"
          :disabled="!ready || !canEnable || (!credentialSaved && !credential)"
          @click="save"
          >保存并应用</n-button
        >
      </SettingsRow>
      <SettingsRow
        v-if="url"
        label="远程访问链接"
        description="链接中包含实例 Token，请勿分享给他人。"
      >
        <a class="settings-link" :href="url" target="_blank" rel="noopener noreferrer">
          打开远程访问
        </a>
      </SettingsRow>
    </template>
    <template v-if="enabled" #footer>
      中转连接随 Mower 启动，退出 Mower 后关闭。导入大文件、安装更新和管理进程请在本机操作。
    </template>
  </SettingsGroup>
</template>
