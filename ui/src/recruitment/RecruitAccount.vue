<script setup>
import { computed, ref, watch } from 'vue'
import { NButton, NSelect } from 'naive-ui'

const props = defineProps({
  account: { type: Object, default: null },
  loading: Boolean,
  error: { type: String, default: '' }
})
const emit = defineEmits(['bind-account', 'clear-account'])
const binding = computed(() => props.account?.binding)
const options = computed(() =>
  (props.account?.accounts || []).map(({ account_key, label }) => ({
    value: account_key,
    label: label || account_key.slice(0, 8)
  }))
)
const selected = ref(null)
const confirming = ref(false)

watch(
  options,
  (rows) => {
    if (!rows.some((row) => row.value === selected.value)) {
      selected.value = rows.length === 1 ? rows[0].value : null
    }
  },
  { immediate: true }
)

watch(binding, () => {
  confirming.value = false
})

function bind() {
  if (!props.loading && selected.value) emit('bind-account', selected.value)
}

function unbind() {
  if (props.loading || !binding.value || !confirming.value) return
  confirming.value = false
  emit('clear-account')
}
</script>
<template>
  <div class="account">
    <template v-if="binding">
      <div class="account__row">
        <strong>{{ binding.label || '当前森空岛账号' }}</strong>
        <span class="rc-tone-accent">已绑定</span>
        <button
          v-if="!confirming"
          type="button"
          class="rc-link"
          :disabled="loading"
          @click="confirming = true"
        >
          解除绑定
        </button>
      </div>
      <div v-if="confirming" class="account__confirm">
        <p class="rc-note">解除绑定后，历史记录会保留。之后的公招不再计入此账号。</p>
        <n-button size="small" :disabled="loading" @click="confirming = false">保留绑定</n-button>
        <n-button size="small" type="error" secondary :disabled="loading" @click="unbind"
          >确认解除</n-button
        >
      </div>
      <p v-else class="rc-note">切换游戏账号后，请先解除绑定，再绑定新账号。</p>
    </template>
    <p v-else-if="loading && !options.length" class="rc-note" role="status">正在读取账号…</p>
    <template v-else>
      <p class="rc-note">绑定当前游戏账号后，Mower 会将新的公招记录计入该账号并估算凭证。</p>
      <div v-if="options.length" class="account__row">
        <n-select
          class="account__select"
          v-model:value="selected"
          size="small"
          :options="options"
          :consistent-menu-width="false"
          :disabled="loading"
          placeholder="选择当前游戏账号"
          aria-label="选择当前游戏账号"
        />
        <n-button size="small" type="primary" :disabled="loading || !selected" @click="bind">
          {{ loading ? '绑定中' : '绑定账号' }}
        </n-button>
      </div>
      <p v-else-if="!error" class="rc-note">请先前往「养成规划」同步森空岛数据。</p>
    </template>
    <p v-if="error" class="rc-tone-error" role="alert">{{ error }}</p>
  </div>
</template>
<style scoped>
.account {
  display: grid;
  gap: 10px;
  min-width: 0;
}
.account p {
  margin: 0;
  text-wrap: pretty;
  line-height: 1.6;
}
.account__row {
  display: flex;
  align-items: center;
  gap: 6px 12px;
  flex-wrap: wrap;
  min-width: 0;
  font-size: 13px;
}
.account__row strong {
  font-weight: 600;
  overflow-wrap: anywhere;
}
.account__row .rc-link {
  margin-left: auto;
}
.account__select {
  flex: 1 1 150px;
  min-width: 0;
}
.account__confirm .n-button {
  margin: 10px 8px 0 0;
}
</style>
