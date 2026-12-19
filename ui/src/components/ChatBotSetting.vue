<script setup>
import { computed } from 'vue'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'
import { useConfigStore } from '@/stores/config'
import { storeToRefs } from 'pinia'
const store = useConfigStore()
const {
  ai_key,
  ai_custom_key,
  ai_type,
  ai_base_url,
  ai_model,
  ai_deepseek_model,
  ai_context_tokens,
  ai_deepseek_context_tokens,
  ai_api_protocol
} = storeToRefs(store)
const customModel = computed(() => ['custom-local', 'custom-online'].includes(ai_type.value))
const contextTokens = computed({
  get: () => (customModel.value ? ai_context_tokens.value : ai_deepseek_context_tokens.value),
  set: (value) => {
    if (!Number.isInteger(value) || value < 8192 || value > 4000000) return
    if (customModel.value) ai_context_tokens.value = value
    else ai_deepseek_context_tokens.value = value
  }
})
const modelKey = computed({
  get: () => (customModel.value ? ai_custom_key.value : ai_key.value),
  set: (value) => {
    if (customModel.value) ai_custom_key.value = value
    else ai_key.value = value
  }
})
const type_options = [
  { label: 'DeepSeek', value: 'deepseek' },
  { label: '本地模型（OpenAI 兼容）', value: 'custom-local' },
  { label: '在线模型 / 中转商（OpenAI 兼容）', value: 'custom-online' }
]
const deepseekModels = [
  { label: 'DeepSeek Flash（deepseek-flash）', value: 'deepseek-flash' },
  { label: 'DeepSeek V4 Pro（deepseek-v4-pro）', value: 'deepseek-v4-pro' }
]
// 自定义的模型 ID 可能很长：选择框和下拉选项都换行显示完整 ID，不在末尾截断，
// 以免看不到区分版本的后缀。
const modelMenuProps = { class: 'settings-select-menu' }
const protocolOptions = [
  { label: '自动（默认）', value: 'auto' },
  { label: 'OpenAI Chat Completions', value: 'chat-completions' },
  { label: 'OpenAI Responses', value: 'responses' }
]
const protocolDescription = computed(() => {
  if (ai_api_protocol.value === 'responses') {
    return '固定使用 Responses；请求失败时不切换协议。请确认服务商支持此接口。'
  }
  if (ai_api_protocol.value === 'chat-completions') {
    return '固定使用 Chat Completions；请求失败时不切换协议。'
  }
  return 'OpenAI 官方在线地址优先使用 Responses，遇到模型不支持等错误时尝试 Chat Completions；其他地址使用 Chat Completions。'
})
</script>
<template>
  <SettingsGroup
    anchor="ai"
    title="AI 模型服务"
    description="Mower AI 助手和报错分析使用的模型。分析报错时，所选报错的精简日志会发送到这里配置的服务。"
  >
    <SettingsRow
      label="模型服务"
      :description="
        ai_type === 'deepseek'
          ? '使用 DeepSeek 官方服务，选择预设或填写模型 ID。'
          : ai_type === 'custom-local'
            ? '连接本机或局域网中的 OpenAI 兼容服务。'
            : ai_type === 'custom-online'
              ? '使用服务商提供的 HTTPS 接口和模型 ID。'
              : '选择后即可使用 AI 助手。'
      "
    >
      <n-select
        v-model:value="ai_type"
        :options="type_options"
        :consistent-menu-width="false"
        placeholder="选择模型服务"
        aria-label="模型服务"
      />
    </SettingsRow>
    <SettingsRow v-if="ai_type === 'deepseek'" label="DeepSeek 模型">
      <n-select
        v-model:value="ai_deepseek_model"
        class="settings-select-wrap"
        :options="deepseekModels"
        :consistent-menu-width="false"
        :menu-props="modelMenuProps"
        :virtual-scroll="false"
        filterable
        tag
        placeholder="选择预设，或输入模型 ID 后回车"
        aria-label="DeepSeek 模型"
      />
    </SettingsRow>
    <template v-if="customModel">
      <SettingsRow label="接口地址" description="在线接口必须使用 HTTPS。">
        <n-input
          v-model:value="ai_base_url"
          :input-props="{ 'aria-label': '接口地址', spellcheck: false }"
          :placeholder="
            ai_type === 'custom-local' ? 'http://127.0.0.1:11434/v1' : 'https://api.example.com/v1'
          "
        />
      </SettingsRow>
      <SettingsRow label="API 协议" :description="protocolDescription">
        <n-select
          v-model:value="ai_api_protocol"
          :options="protocolOptions"
          :consistent-menu-width="false"
          aria-label="API 协议"
        />
      </SettingsRow>
      <SettingsRow label="模型名称">
        <n-input
          v-model:value="ai_model"
          :input-props="{ 'aria-label': '模型名称', spellcheck: false }"
          placeholder="服务商提供的模型 ID"
        />
      </SettingsRow>
    </template>
    <SettingsRow
      v-if="ai_type"
      label="上下文长度"
      :description="`${customModel ? '自定义服务默认 256,000' : 'DeepSeek 默认 1,000,000'} token，可按模型实际容量调整。接近上限时，助手会自动压缩较早的工具记录，这会增加模型调用。`"
    >
      <n-input-number
        v-model:value="contextTokens"
        :min="8192"
        :max="4000000"
        :precision="0"
        :step="1000"
        :input-props="{ 'aria-label': '上下文长度（token）' }"
      >
        <template #suffix>token</template>
      </n-input-number>
    </SettingsRow>
    <SettingsRow label="API 密钥">
      <template v-if="ai_type === 'deepseek'" #description>
        在
        <a
          class="settings-link"
          href="https://platform.deepseek.com/api_keys"
          target="_blank"
          rel="noopener noreferrer"
          >DeepSeek 开放平台</a
        >
        创建。
      </template>
      <template v-else-if="ai_type === 'custom-local'" #description
        >本地接口通常可以留空。</template
      >
      <n-input
        v-model:value="modelKey"
        type="password"
        show-password-on="click"
        :placeholder="ai_type === 'custom-local' ? '可留空' : '请输入 API 密钥'"
        :input-props="{ 'aria-label': 'API 密钥', autocomplete: 'off' }"
      />
    </SettingsRow>
  </SettingsGroup>
</template>
