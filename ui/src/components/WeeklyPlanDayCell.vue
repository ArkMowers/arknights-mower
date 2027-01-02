<script setup>
defineProps({
  selected: Boolean,
  unavailable: Boolean,
  disabled: Boolean,
  label: { type: String, required: true }
})
defineEmits(['toggle'])
</script>

<template>
  <td class="weekly-plan-day-cell" :class="{ selected, unavailable }">
    <button
      type="button"
      :disabled="disabled"
      :aria-pressed="selected"
      :aria-label="label"
      @click="$emit('toggle')"
    >
      <span v-if="selected"><slot /></span>
      <span v-else-if="unavailable">—</span>
    </button>
  </td>
</template>

<style scoped lang="scss">
.weekly-plan-day-cell {
  position: relative;
  height: 40px;
}

.weekly-plan-day-cell.selected {
  background: color-mix(in srgb, var(--mower-primary) 16%, transparent);
  color: var(--mower-primary);
  font-weight: 600;
}

.weekly-plan-day-cell.unavailable:not(.selected) {
  background: var(--mower-control-surface);
  color: var(--mower-text-muted);
}

.weekly-plan-day-cell button {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  padding: 0;
  border: 0;
  color: inherit;
  background: transparent;
  cursor: pointer;
  transition-property: background-color;
  transition-duration: 120ms;
  transition-timing-function: cubic-bezier(0.2, 0, 0, 1);

  &:hover:not(:disabled) {
    background: var(--mower-control-hover);
  }

  &:focus-visible {
    outline: 2px solid var(--mower-primary);
    outline-offset: -2px;
  }

  &:disabled {
    cursor: not-allowed;
  }
}

@media (prefers-reduced-motion: reduce) {
  .weekly-plan-day-cell button {
    transition: none;
  }
}
</style>
