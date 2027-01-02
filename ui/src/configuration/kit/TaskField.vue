<script setup>
import { useId } from 'vue'

// 一项任务参数。放在 TaskFields 中时与设置行相同：左侧名称和提示，右侧控件；wide 时控件在下方占满一行。
// 单独使用时名称在上、控件在下，inline 时同行。较长的说明放进名称旁的“?”，hint 只放一行与当前取值有关的提示。
defineProps({
  label: { type: String, required: true },
  help: { type: String, default: '' },
  hint: { type: String, default: '' },
  inline: Boolean,
  wide: Boolean,
  disabled: Boolean
})
const labelId = useId()
</script>

<template>
  <div
    class="task-field"
    :class="{
      'task-field--inline': inline,
      'task-field--wide': wide,
      'task-field--disabled': disabled,
      'task-field--hinted': Boolean(hint || $slots.hint)
    }"
    role="group"
    :aria-labelledby="labelId"
  >
    <div class="task-field-label">
      <span :id="labelId">{{ label }}</span>
      <help-text v-if="help || $slots.help" :label="`${label}说明`">
        <slot name="help">{{ help }}</slot>
      </help-text>
    </div>
    <div class="task-field-control"><slot /></div>
    <div v-if="hint || $slots.hint" class="task-field-hint">
      <slot name="hint">{{ hint }}</slot>
    </div>
  </div>
</template>
