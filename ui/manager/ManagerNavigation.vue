<script setup>
import AppsIcon from '@vicons/ionicons5/es/AppsOutline'
import OptionsIcon from '@vicons/ionicons5/es/OptionsOutline'
import LayersIcon from '@vicons/ionicons5/es/LayersOutline'
import BuildIcon from '@vicons/ionicons5/es/BuildOutline'

defineProps({
  page: { type: String, required: true },
  disabled: Boolean,
  unavailable: Boolean,
  toolsChanged: Boolean,
  commonChanged: Boolean,
  batchChanged: Boolean
})
defineEmits(['navigate'])
const entries = [
  { id: 'instances', label: '实例列表', icon: AppsIcon },
  { id: 'common', label: '通用设置', icon: OptionsIcon },
  { id: 'batch', label: '批量配置', icon: LayersIcon },
  { id: 'tools', label: '维护工具', icon: BuildIcon }
]
</script>

<template>
  <aside class="manager-sidebar">
    <div class="brand-row">
      <div class="manager-brand"><strong>Mower</strong><span>多开管理器</span></div>
      <slot name="appearance" />
    </div>
    <nav aria-label="多开管理器">
      <button
        v-for="entry in entries"
        :key="entry.id"
        type="button"
        :aria-current="page === entry.id ? 'page' : undefined"
        :disabled="disabled || (unavailable && entry.id !== 'instances')"
        @click="$emit('navigate', entry.id)"
      >
        <n-icon :size="18"><component :is="entry.icon" /></n-icon>
        <span>{{ entry.label }}</span>
        <span
          v-if="
            (entry.id === 'common' && commonChanged) ||
            (entry.id === 'batch' && batchChanged) ||
            (entry.id === 'tools' && toolsChanged)
          "
          class="draft-mark"
          aria-label="未保存"
          data-tip="未保存"
        ></span>
      </button>
    </nav>
  </aside>
</template>

<style scoped>
.manager-sidebar {
  padding: 26px 12px;
  background: var(--mower-sidebar-surface);
  border-right: 1px solid var(--mower-divider);
  display: flex;
  flex-direction: column;
  gap: 28px;
}
.brand-row,
.manager-brand,
nav,
button {
  display: flex;
  align-items: center;
}
.brand-row {
  justify-content: space-between;
  padding: 0 4px 0 10px;
}
.manager-brand {
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}
.manager-brand strong {
  font-size: 23px;
  font-weight: 700;
  line-height: 1.2;
  letter-spacing: -0.6px;
}
.manager-brand span {
  font-size: 13px;
  color: var(--mower-text-muted);
}
nav {
  flex-direction: column;
  align-items: stretch;
  gap: 5px;
}
button {
  gap: 11px;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
  padding: 11px 12px;
  border-radius: 10px;
  position: relative;
  white-space: nowrap;
}
button:disabled {
  opacity: 0.6;
  cursor: default;
}
button:enabled:hover {
  background: var(--mower-control-hover);
}
button[aria-current],
button[aria-current]:hover {
  background: var(--mower-primary-block);
  color: var(--mower-primary-text);
  font-weight: 600;
}
button:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: 1px;
}
.draft-mark {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--mower-warning);
  margin-left: auto;
}
@media (max-width: 1040px) {
  .manager-sidebar {
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
    border: 0;
    border-bottom: 1px solid var(--mower-divider);
    padding: 9px 16px;
    gap: 10px;
  }
  .brand-row {
    padding: 0;
    gap: 14px;
  }
  .manager-brand {
    flex-direction: row;
    align-items: baseline;
    gap: 8px;
  }
  .manager-brand strong {
    font-size: 20px;
  }
  nav {
    flex-direction: row;
    gap: 2px;
  }
  button {
    padding: 8px 11px;
    gap: 6px;
  }
  .draft-mark {
    position: absolute;
    top: 5px;
    right: 3px;
  }
}
@media (max-width: 750px) {
  .manager-sidebar {
    flex-direction: column;
    align-items: stretch;
    padding: 6px 12px 9px;
    gap: 4px;
  }
  .brand-row {
    justify-content: space-between;
  }
  nav {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }
  button {
    justify-content: center;
    padding: 7px 0;
    font-size: 13px;
  }
}
@media (max-width: 460px) {
  button :deep(.n-icon) {
    display: none;
  }
}
</style>
