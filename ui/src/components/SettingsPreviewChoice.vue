<script setup>
// 设置中切换显示方式的选择：每个选项是一张小卡片，上面是这种显示方式的缩略预览（骨架），
// 下面是名称；选中的卡片描主题色边。用于看图就能分出区别的显示方式，例如显示主题和任务列表显示；
// 决定行为的选项用 SettingsChoice（下拉选择），说明写在设置行里。
defineProps({
  value: { type: String, default: '' },
  options: { type: Array, default: () => [] },
  disabled: { type: Boolean, default: false },
  busy: { type: Boolean, default: false },
  // 再次点击已选的选项时也通知，例如重新应用“跟随系统”的主题。
  emitReselect: { type: Boolean, default: false },
  label: { type: String, default: '' }
})
const emit = defineEmits(['update:value'])
</script>

<template>
  <div
    class="settings-preview-choice"
    role="radiogroup"
    :aria-label="label"
    :aria-busy="busy"
    :aria-disabled="disabled"
  >
    <button
      v-for="option in options"
      :key="option.value"
      type="button"
      role="radio"
      class="settings-preview-option"
      :class="{ 'settings-preview-option--selected': option.value === value }"
      :aria-checked="option.value === value"
      :disabled="disabled || option.disabled"
      @click="(emitReselect || option.value !== value) && emit('update:value', option.value)"
    >
      <span class="settings-preview-frame" aria-hidden="true">
        <slot name="preview" :option="option" />
      </span>
      <span class="settings-preview-label">
        <n-icon v-if="option.icon" :component="option.icon" :size="14" aria-hidden="true" />
        {{ option.label }}
      </span>
    </button>
  </div>
</template>

<style scoped>
.settings-preview-choice {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 10px;
}

.settings-preview-option {
  display: grid;
  justify-items: center;
  gap: 6px;
  width: 96px;
  padding: 6px 6px 7px;
  border: 1px solid var(--settings-border, var(--mower-border));
  border-radius: calc(10px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-surface);
  color: var(--mower-text-muted);
  font: inherit;
  font-size: 12.5px;
  line-height: 18px;
  cursor: pointer;
  transition:
    border-color 0.12s ease,
    color 0.12s ease;
}

.settings-preview-option:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--mower-primary) 45%, var(--settings-border, transparent));
  color: var(--mower-text);
}

.settings-preview-option--selected,
.settings-preview-option--selected:hover:not(:disabled) {
  border-color: var(--mower-primary);
  box-shadow: inset 0 0 0 1px var(--mower-primary);
  color: var(--mower-text);
  font-weight: 600;
}

.settings-preview-option:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: 2px;
}

.settings-preview-option:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

/* 预览区：由使用处的插槽画出骨架，这里只给出尺寸、圆角和细边。 */
.settings-preview-frame {
  display: flex;
  width: 82px;
  height: 52px;
  overflow: hidden;
  border-radius: calc(6px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--mower-text) 10%, transparent);
}

.settings-preview-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

@media (prefers-reduced-motion: reduce) {
  .settings-preview-option {
    transition: none;
  }
}
</style>
