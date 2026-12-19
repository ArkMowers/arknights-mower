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
    description="设置 Token 后可以从手机或其他电脑打开 Mower。"
  >
    <SettingsNote v-if="isRelayPage()">
      端口在下次启动时生效。修改 Token 会断开中转；请在本机重启实例，再使用新 Token 登录。清空 Token
      会关闭中转。
    </SettingsNote>
    <SettingsRow
      label="端口"
      description="填 0 时每次启动自动分配。需要固定的访问地址时，填写 1–65535 之间的端口并设置 Token。"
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
      description="访问 Mower 时需要提供它，相当于访问密码。留空时每次启动自动分配端口和临时 Token。"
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
    <SettingsRow
      label="保存"
      description="当前连接继续使用原来的端口和 Token，重新启动后才会更换。"
    >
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
