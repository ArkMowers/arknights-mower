<script setup>
import { computed } from 'vue'

const props = defineProps({
  modelValue: { type: String, required: true },
  views: { type: Array, required: true },
  label: { type: String, required: true },
  panelId: { type: String, required: true },
  sticky: Boolean
})
const emit = defineEmits(['update:modelValue'])
// 已保存的视图可能被移除。保留键盘入口，实际选中项仍由调用方决定。
const tabStop = computed(() =>
  Math.max(
    0,
    props.views.findIndex((view) => view.key === props.modelValue)
  )
)

function move(event, index) {
  const count = props.views.length
  const target = {
    ArrowLeft: (index + count - 1) % count,
    ArrowRight: (index + 1) % count,
    Home: 0,
    End: count - 1
  }[event.key]
  if (!Number.isInteger(target) || event.altKey || event.ctrlKey || event.metaKey) return
  event.preventDefault()
  event.currentTarget.parentElement.children[target].focus()
  emit('update:modelValue', props.views[target].key)
}
</script>

<template>
  <nav class="workspace-view-nav" :class="{ 'is-sticky': sticky }" :aria-label="label">
    <div class="workspace-view-nav__tabs" role="tablist" :aria-label="label">
      <button
        v-for="(view, index) in views"
        :key="view.key"
        :id="panelId + '-tab-' + view.key"
        type="button"
        role="tab"
        :aria-controls="panelId"
        :aria-selected="modelValue === view.key"
        :tabindex="index === tabStop ? 0 : -1"
        @keydown="move($event, index)"
        @click="emit('update:modelValue', view.key)"
      >
        <slot name="tab" :view="view">{{ view.label }}</slot>
      </button>
    </div>
    <slot name="tools" />
  </nav>
</template>

<style scoped>
.workspace-view-nav {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--spacing-xs) var(--spacing-sm);
  box-shadow: inset 0 -1px var(--mower-divider);
}

.workspace-view-nav.is-sticky {
  position: sticky;
  top: 0;
  z-index: 20;
  background: var(--mower-page);
}

.workspace-view-nav__tabs {
  display: flex;
  align-items: center;
  gap: clamp(var(--spacing-xs), 2.3vw, var(--spacing-xl));
  max-width: 100%;
  overflow-x: auto;
  scrollbar-width: none;
}

.workspace-view-nav__tabs button {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 36px;
  min-height: 44px;
  border: 0;
  padding: 0 var(--spacing-xs);
  color: var(--mower-supporting-ink);
  background: transparent;
  font: inherit;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
}

.workspace-view-nav__tabs button:hover {
  color: var(--mower-text);
}

.workspace-view-nav__tabs button[aria-selected='true'] {
  color: var(--mower-primary-ink);
  font-weight: 600;
}

.workspace-view-nav__tabs button[aria-selected='true']::after {
  content: '';
  position: absolute;
  inset: auto 0 0;
  height: 3px;
  border-radius: 3px;
  background: var(--mower-primary);
}

.workspace-view-nav__tabs button:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: -3px;
}
@media (max-width: 360px) {
  .workspace-view-nav__tabs {
    gap: 0;
  }
}
</style>
