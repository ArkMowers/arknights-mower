<script setup>
import { computed, ref, watch } from 'vue'
import { useConfigStore } from '@/stores/config'
import { isRelayPage } from '@/utils/instanceToken'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsNote from '@/configuration/kit/SettingsNote.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'

const config = useConfigStore()
const port = ref(config.webview.port ?? 58000)
const token = ref(config.webview.token ?? '')
const saving = ref(false)
const error = ref('')
const saved = ref(false)
const dirty = computed(
  () =>
    port.value !== (config.webview.port ?? 58000) || token.value !== (config.webview.token ?? '')
)
const valid = computed(() => Number.isInteger(port.value) && port.value >= 0 && port.value <= 65535)

watch(
  () => [config.webview.port, config.webview.token],
  ([nextPort, nextToken], [previousPort, previousToken]) => {
    if (port.value === (previousPort ?? 58000)) port.value = nextPort ?? 58000
    if (token.value === (previousToken ?? '')) token.value = nextToken ?? ''
  }
)

async function save() {
  if (saving.value || !valid.value || !dirty.value) return
  saving.value = true
  error.value = ''
  saved.value = false
  try {
    await config.save_web_access({ port: port.value, token: token.value })
    saved.value = true
  } catch (err) {
    error.value = err.response?.data?.message || err.message || '保存失败，请重试'
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <SettingsGroup
    anchor="access"
    title="访问端口与 Token"
    description="桌面版设置 Token 后默认监听所有 IPv4 地址。只需本机直连或使用中转时，可在实例目录的 config/web-bind.txt 中写入 127.0.0.1，重启后生效。也可填写本机的局域网或 VPN 地址。"
  >
    <SettingsNote v-if="isRelayPage()">
      端口在下次启动时生效。修改 Token 会断开中转，请在本机重启实例后用新 Token 登录。清空 Token
      会关闭中转。
    </SettingsNote>
    <SettingsRow
      label="端口"
      description="设为 0 时每次启动自动分配。固定端口需填写 1–65535 并设置 Token。"
    >
      <n-input-number
        v-model:value="port"
        :min="0"
        :max="65535"
        :precision="0"
        :show-button="false"
        :disabled="saving"
        :input-props="{ 'aria-label': '访问端口' }"
      />
    </SettingsRow>
    <SettingsRow
      label="Token"
      description="用于验证访问身份。留空时仅允许本机访问，每次启动自动分配端口和临时 Token。"
    >
      <n-input
        v-model:value="token"
        type="password"
        show-password-on="click"
        :disabled="saving"
        placeholder="留空时仅允许本机访问"
        :input-props="{ 'aria-label': '访问 Token', autocomplete: 'off' }"
      />
    </SettingsRow>
    <SettingsRow label="保存" description="新端口和 Token 在重启 Mower 后生效。">
      <span v-if="error" class="settings-status settings-status--error" role="alert">{{
        error
      }}</span>
      <span
        v-else-if="saved && !dirty"
        class="settings-status settings-status--success"
        role="status"
      >
        已保存，重新启动 Mower 后生效
      </span>
      <n-button type="primary" :loading="saving" :disabled="!dirty || !valid" @click="save">
        保存端口与 Token
      </n-button>
    </SettingsRow>
  </SettingsGroup>
</template>
