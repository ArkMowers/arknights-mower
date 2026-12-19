<script setup>
import { computed } from 'vue'
import AlertCircleOutline from '@vicons/ionicons5/es/AlertCircleOutline'
import CheckmarkCircleOutline from '@vicons/ionicons5/es/CheckmarkCircleOutline'
import InformationCircleOutline from '@vicons/ionicons5/es/InformationCircleOutline'
import LockClosedOutline from '@vicons/ionicons5/es/LockClosedOutline'
import WarningOutline from '@vicons/ionicons5/es/WarningOutline'

// 设置中的提示：managed 说明这一项由谁管理（多开管理器、Android 应用、远程访问页），
// 其余类型说明需要注意的情况；action 插槽放处理入口。
const props = defineProps({
  type: {
    type: String,
    default: 'info',
    validator: (value) => ['info', 'managed', 'warning', 'error', 'success'].includes(value)
  }
})
const icons = {
  info: InformationCircleOutline,
  managed: LockClosedOutline,
  warning: WarningOutline,
  error: AlertCircleOutline,
  success: CheckmarkCircleOutline
}
const icon = computed(() => icons[props.type] ?? InformationCircleOutline)
</script>

<template>
  <div
    class="settings-note"
    :class="`settings-note--${type}`"
    :role="type === 'error' ? 'alert' : 'note'"
  >
    <n-icon :component="icon" :size="16" class="settings-note-icon" aria-hidden="true" />
    <div class="settings-note-body"><slot /></div>
    <div v-if="$slots.action" class="settings-note-action"><slot name="action" /></div>
  </div>
</template>
