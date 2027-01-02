<script setup>
import InlineChoice from './InlineChoice.vue'

// 用下拉框选择 Mower 的行为，在设置行中说明当前选择的结果。保存期间用 busy 显示进度。
defineProps({
  value: { type: String, default: '' },
  descriptionId: String,
  options: { type: Array, default: () => [] },
  disabled: { type: Boolean, default: false },
  busy: { type: Boolean, default: false },
  label: { type: String, default: '' }
})
defineEmits(['update:value'])
</script>

<template>
  <InlineChoice
    class="settings-choice"
    v-bind="$props"
    @update:value="$emit('update:value', $event)"
  />
</template>
