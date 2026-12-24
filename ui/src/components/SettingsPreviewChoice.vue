<script setup>
import { computed } from 'vue'
import Check from '@vicons/tabler/es/Check'
import { useChoiceFocus } from '@/composables/choiceFocus'

// 并排展示显示效果。外层决定何时接受选择，包括等待保存和恢复原值。
const props = defineProps({
  value: { type: String, default: '' },
  options: { type: Array, default: () => [] },
  disabled: { type: Boolean, default: false },
  busy: { type: Boolean, default: false },
  descriptionId: String,
  // 再次点击已选的选项时也通知，例如重新应用“跟随系统”的主题。
  emitReselect: { type: Boolean, default: false },
  label: { type: String, default: '' }
})
const emit = defineEmits(['update:value'])
const locked = computed(() => props.disabled || props.busy)
const choiceRoot = useChoiceFocus(() => props.busy)

const enabled = computed(() => props.options.filter((option) => !option.disabled))
const tabStop = computed(
  () => enabled.value.find((option) => option.value === props.value) ?? enabled.value[0]
)

function move(event, current) {
  if (locked.value || event.altKey || event.ctrlKey || event.metaKey) return
  const options = enabled.value
  const index = options.indexOf(current)
  if (index < 0) return
  const previous = (index + options.length - 1) % options.length
  const next = (index + 1) % options.length
  const target = {
    ArrowLeft: previous,
    ArrowUp: previous,
    ArrowRight: next,
    ArrowDown: next,
    Home: 0,
    End: options.length - 1
  }[event.key]
  if (!Number.isInteger(target)) return
  event.preventDefault()
  if (index === target) return
  const button = event.currentTarget.parentElement.children[props.options.indexOf(options[target])]
  button.focus()
  button.click()
}
</script>

<template>
  <div
    ref="choiceRoot"
    class="settings-preview-choice"
    role="radiogroup"
    tabindex="-1"
    :aria-label="label"
    :aria-describedby="descriptionId"
    :aria-busy="busy"
    :aria-disabled="locked"
  >
    <button
      v-for="option in options"
      :key="option.value"
      type="button"
      role="radio"
      class="settings-preview-option"
      :class="{ 'settings-preview-option--selected': option.value === value }"
      :aria-checked="option.value === value"
      :disabled="locked || option.disabled"
      :tabindex="option === tabStop ? 0 : -1"
      @keydown="move($event, option)"
      @click="(emitReselect || option.value !== value) && emit('update:value', option.value)"
    >
      <span class="settings-preview-frame" aria-hidden="true">
        <slot name="preview" :option="option" />
        <n-icon
          v-if="option.value === value"
          class="settings-preview-check"
          :component="Check"
          :size="13"
        />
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
  display: grid;
  grid-auto-flow: column;
  grid-auto-columns: minmax(0, 112px);
  max-width: 100%;
  min-width: 0;
  gap: 10px;
}

.settings-preview-option {
  position: relative;
  display: grid;
  justify-items: center;
  min-width: 0;
  gap: 7px;
  padding: 5px 5px 7px;
  border: 1px solid var(--settings-border, var(--mower-border));
  border-radius: calc(10px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-surface);
  color: var(--mower-supporting-ink);
  font: inherit;
  font-size: 13px;
  line-height: 18px;
  cursor: pointer;
}

.settings-preview-option:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--mower-primary) 45%, var(--settings-border, transparent));
  color: var(--mower-text);
}

.settings-preview-option--selected,
.settings-preview-option--selected:hover:not(:disabled) {
  border-color: var(--mower-primary);
  box-shadow: inset 0 0 0 1px var(--mower-primary);
  color: var(--mower-primary-ink);
  font-weight: 600;
}

.settings-preview-option:focus-visible,
.settings-preview-choice:focus-visible {
  outline: 2px solid var(--mower-primary-ink);
  outline-offset: 2px;
}

.settings-preview-option:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

/* 预览区：由使用处的插槽画出骨架，这里只给出尺寸、圆角和细边。 */
.settings-preview-frame {
  display: flex;
  position: relative;
  width: 100%;
  min-width: 0;
  height: 60px;
  overflow: hidden;
  border-radius: calc(6px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--mower-text) 10%, transparent);
}

.settings-preview-frame .settings-preview-check {
  position: absolute;
  top: 4px;
  right: 4px;
  padding: 2px;
  color: var(--mower-primary-contrast);
  border-radius: 50%;
  background: var(--mower-primary-ink);
}

.settings-preview-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

@container settings-group (max-width: 560px) {
  .settings-preview-choice {
    flex: 1;
    gap: 8px;
  }
}

@container settings-group (max-width: 330px) {
  .settings-preview-frame {
    height: 50px;
  }
  .settings-preview-label {
    font-size: 12px;
    gap: 2px;
  }
  .settings-preview-label :deep(.n-icon) {
    display: none;
  }
}

@container settings-group (max-width: 245px) {
  .settings-preview-choice {
    grid-auto-flow: row;
    grid-auto-columns: 100%;
  }
  .settings-preview-option {
    grid-template-columns: minmax(0, 80px) 1fr;
    align-items: center;
  }
}

@media (prefers-reduced-motion: no-preference) {
  .settings-preview-option {
    transition:
      border-color 120ms ease,
      color 120ms ease;
  }
  .settings-preview-frame {
    transition: transform 140ms ease-out;
  }
  .settings-preview-option:enabled:active .settings-preview-frame {
    transition-duration: 60ms;
    transform: scale(0.96);
  }
}
</style>
