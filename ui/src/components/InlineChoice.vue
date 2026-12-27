<script setup>
import { computed } from 'vue'
import { useChoiceFocus } from '@/composables/choiceFocus'

// 纯文本选项使用原生选择器。设置行可以通过 descriptionId 说明当前选择的效果。
const props = defineProps({
  label: { type: String, required: true },
  descriptionId: String,
  value: { type: String, default: '' },
  options: { type: Array, required: true },
  disabled: Boolean,
  busy: Boolean
})
const emit = defineEmits(['update:value'])
const choiceRoot = useChoiceFocus(() => props.busy && props.disabled)
const controlLabel = computed(() => props.label?.trim() || undefined)
const savingLabel = computed(() => {
  if (!props.busy) return undefined
  return controlLabel.value ? `${controlLabel.value}，正在保存` : '正在保存'
})
const choices = computed(() => props.options.flatMap((option) => option.children ?? option))
const selected = computed(() => choices.value.find((option) => option.value === props.value))

function change(event) {
  const control = event.target
  const next = choices.value.find((option) => option.value === control.value)
  // 需要确认或异步保存的设置由调用方决定何时采用新值。
  control.value = props.value ?? ''
  if (props.disabled || !next || next.disabled || next.value === props.value) return
  emit('update:value', next.value)
}
</script>

<template>
  <span
    ref="choiceRoot"
    class="mower-inline-choice"
    tabindex="-1"
    :role="busy ? 'group' : undefined"
    :aria-label="savingLabel"
    :aria-busy="busy || undefined"
  >
    <select
      :aria-label="controlLabel"
      :aria-describedby="descriptionId"
      :aria-busy="busy"
      :value="value ?? ''"
      :disabled="disabled || !choices.length"
      @change="change"
    >
      <option v-if="!selected" hidden disabled :value="value ?? ''">{{ value || '请选择' }}</option>
      <template v-for="item in options" :key="item.key ?? item.value ?? item.label">
        <optgroup v-if="item.children" :label="item.label">
          <option
            v-for="option in item.children"
            :key="option.value"
            :value="option.value"
            :disabled="option.disabled"
          >
            {{ option.label }}
          </option>
        </optgroup>
        <option v-else :value="item.value" :disabled="item.disabled">{{ item.label }}</option>
      </template>
    </select>
    <svg aria-hidden="true" class="choice-indicator" viewBox="0 0 16 16">
      <circle v-if="busy" cx="8" cy="8" r="5.5" stroke-dasharray="25 10" />
      <path v-else d="m4.5 6 3.5-3.5L11.5 6m-7 4L8 13.5l3.5-3.5" />
    </svg>
  </span>
</template>

<style scoped>
.mower-inline-choice {
  position: relative;
  display: inline-flex;
  align-items: center;
  width: fit-content;
  max-width: 100%;
  min-width: 0;
  font-size: 13px;
}
select {
  appearance: none;
  field-sizing: content;
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
  min-height: 34px;
  padding: 4px 32px 4px 11px;
  border: 1px solid var(--mower-choice-border);
  border-radius: calc(var(--radius-md) * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-choice-surface);
  color: var(--mower-text);
  font: inherit;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
}
@media (hover: hover) {
  select:enabled:hover {
    background: var(--mower-choice-hover);
    border-color: var(--mower-border);
  }
}
select:enabled:is(:active, :open, :focus-visible) {
  background: var(--mower-primary-block);
  border-color: var(--mower-primary);
}
select:focus-visible,
.mower-inline-choice:focus-visible {
  border-radius: calc(var(--radius-md) * var(--mower-corner-scale));
  outline: 2px solid var(--mower-primary-ink);
  outline-offset: -1px;
}
select:disabled,
select:disabled + .choice-indicator {
  opacity: 0.55;
  cursor: not-allowed;
}
.choice-indicator {
  position: absolute;
  right: 10px;
  width: 16px;
  height: 16px;
  color: var(--mower-supporting-ink);
  fill: none;
  stroke: currentColor;
  stroke-width: 1.6;
  stroke-linecap: round;
  stroke-linejoin: round;
  pointer-events: none;
}
@container main-content (max-width: 400px) {
  select {
    padding-inline: 7px 23px;
  }
  .choice-indicator {
    right: 5px;
    width: 14px;
  }
}
select:is(:enabled:hover, :open, :focus-visible, [aria-busy='true']) + .choice-indicator {
  color: var(--mower-primary-ink);
}
@media (prefers-reduced-motion: no-preference) {
  select {
    transition:
      background-color 120ms ease,
      border-color 120ms ease;
  }
  select:enabled:active {
    transition-duration: 55ms;
  }
  select[aria-busy='true'] + .choice-indicator {
    animation: choice-spin 800ms linear infinite;
  }
}
@keyframes choice-spin {
  to {
    transform: rotate(1turn);
  }
}
@supports (appearance: base-select) {
  select,
  select::picker(select) {
    appearance: base-select;
  }
  select {
    align-items: center;
  }
  select::picker-icon {
    display: none;
  }
  select::picker(select) {
    margin-block: 4px;
    box-sizing: border-box;
    width: max-content;
    min-width: anchor-size(width);
    max-width: calc(100vw / var(--mower-zoom, 1) - 24px);
    padding: 4px;
    border: 1px solid var(--mower-border);
    border-radius: calc(10px * var(--mower-corner-scale));
    corner-shape: var(--mower-corner-shape);
    background: var(--mower-surface-raised);
    color: var(--mower-text);
    box-shadow: var(--mower-shadow-3);
  }
  optgroup {
    color: var(--mower-supporting-ink);
    font-size: 12px;
  }
  optgroup option {
    font-size: 14px;
    color: var(--mower-text);
  }
  option {
    box-sizing: border-box;
    min-height: 34px;
    padding: 6px 10px;
    border-radius: calc(6px * var(--mower-corner-scale));
    corner-shape: var(--mower-corner-shape);
    white-space: normal;
    overflow-wrap: anywhere;
    font-weight: 400;
  }
  option:checked {
    color: var(--mower-primary-ink);
    background: var(--mower-primary-block);
    font-weight: 600;
  }
  option:enabled:not(:checked):is(:hover, :focus-visible) {
    background: var(--mower-control-hover);
  }
  option:focus-visible {
    outline: 2px solid var(--mower-primary-ink);
    outline-offset: -2px;
  }
  @media (prefers-reduced-motion: no-preference) {
    select:open::picker(select) {
      animation: choice-open 120ms ease-out;
    }
    @keyframes choice-open {
      from {
        opacity: 0.65;
        translate: 0 -2px;
      }
    }
  }
}
@media (forced-colors: active) {
  select {
    border-color: ButtonText;
  }
}
</style>
