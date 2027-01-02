<script setup>
// 一周中的某一天：圆形按钮，选中时用这段时段的任务颜色填充，有冲突时标红。
defineProps({
  selected: Boolean,
  conflict: Boolean,
  label: { type: String, required: true }
})
defineEmits(['toggle'])
</script>

<template>
  <button
    type="button"
    class="weekday-toggle"
    :class="{ 'weekday-toggle--selected': selected, 'weekday-toggle--conflict': conflict }"
    :aria-pressed="selected"
    :aria-label="label"
    @click="$emit('toggle')"
  >
    <slot />
  </button>
</template>

<style scoped>
.weekday-toggle {
  --toggle-color: var(--weekday-color, var(--mower-primary));
  display: inline-grid;
  flex: none;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 1px solid var(--settings-border, var(--mower-border));
  border-radius: 50%;
  background: transparent;
  color: var(--mower-text-muted);
  font: inherit;
  font-size: 12px;
  line-height: 1;
  cursor: pointer;
  transition:
    background-color 120ms ease,
    border-color 120ms ease,
    color 120ms ease;
}

.weekday-toggle:hover {
  border-color: color-mix(in srgb, var(--toggle-color) 55%, var(--settings-border, transparent));
  color: var(--mower-text);
}

.weekday-toggle--selected {
  border-color: color-mix(in srgb, var(--toggle-color) 60%, transparent);
  background: color-mix(in srgb, var(--toggle-color) 18%, var(--mower-surface));
  color: color-mix(in srgb, var(--toggle-color) 72%, var(--mower-text));
  font-weight: 600;
}

.weekday-toggle--conflict {
  border-color: var(--mower-error);
  background: var(--mower-error-block);
  color: var(--mower-error-text);
}

.weekday-toggle:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: 1px;
}

@media (prefers-reduced-motion: reduce) {
  .weekday-toggle {
    transition: none;
  }
}
</style>
