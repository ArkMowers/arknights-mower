<script setup>
// 设置行中的选择：几个选项决定 Mower 的行为时用一个紧凑的下拉选择，当前选项带来的结果写在
// 这一行的说明里。切换显示方式（例如显示主题、版本显示）的仍用 SettingsSegmented。
// 接口与 SettingsSegmented 相同，busy 时显示正在保存。
defineProps({
  value: { type: String, default: '' },
  options: { type: Array, default: () => [] },
  disabled: { type: Boolean, default: false },
  busy: { type: Boolean, default: false },
  label: { type: String, default: '' }
})
defineEmits(['update:value'])
</script>

<template>
  <n-select
    class="settings-choice"
    :value="value || null"
    :options="options"
    :disabled="disabled"
    :loading="busy"
    :consistent-menu-width="false"
    :aria-label="label"
    :aria-busy="busy"
    @update:value="$emit('update:value', $event)"
  />
</template>
