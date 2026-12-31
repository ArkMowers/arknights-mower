<script setup>
import { onMounted, ref } from 'vue'
import { NSwitch } from 'naive-ui'
import CloseOutline from '@vicons/ionicons5/es/CloseOutline'
import { useConfigStore } from '@/stores/config'
import { setTaskEnabled, taskState } from '@/configuration/taskState'
import RecruitTask from '@/configuration/tasks/RecruitTask.vue'

defineEmits(['close'])
const config = useConfigStore()
const close = ref()
onMounted(() => close.value?.focus({ preventScroll: true }))
</script>

<template>
  <section class="preferences" aria-label="公招设置" @keydown.esc.stop.prevent="$emit('close')">
    <header>
      <h3>公招设置</h3>
      <span>自动公招</span>
      <NSwitch
        aria-label="自动公招"
        :value="taskState(config, 'recruit').enabled"
        @update:value="setTaskEnabled(config, 'recruit', $event)"
      />
      <button type="button" ref="close" aria-label="关闭公招设置" @click="$emit('close')">
        <CloseOutline width="21" height="21" aria-hidden="true" />
      </button>
    </header>
    <div class="fields">
      <RecruitTask />
    </div>
  </section>
</template>
<style scoped>
.preferences {
  position: absolute;
  inset: 64px 0 0;
  background: var(--rc-panel);
  border-top: 1px solid var(--rc-line);
  display: flex;
  flex-direction: column;
  z-index: 4;
}
header,
header button,
.fields :deep(.task-field-label),
.fields :deep(.task-field-control) {
  display: flex;
  align-items: center;
  gap: 7px;
}
header {
  padding: 10px var(--rc-pad) 4px;
}
header span {
  font-size: 13px;
}
h3 {
  margin: 0 auto 0 0;
  font-size: 16px;
}
header button {
  color: var(--rc-muted);
  justify-content: center;
  border: 0;
  width: 32px;
  height: 32px;
  margin-left: 6px;
  background: none;
  border-radius: 6px;
  cursor: pointer;
}
header button:hover {
  background: var(--rc-fill);
}
.fields {
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 0 var(--rc-pad) 14px;
  display: grid;
  grid-template-columns: minmax(0, 1.1fr) minmax(0, 1fr);
  gap: 14px 5%;
  align-items: start;
}
.fields :deep(.task-fields-title) {
  margin: 8px 0 0;
  color: var(--rc-muted);
  font-size: 13px;
}
.fields :deep(.task-field) {
  display: grid;
  grid-template-columns: 1fr auto;
  align-items: center;
  gap: 3px 6px;
  padding: 8px 0;
}
.fields :deep(.task-field-hint) {
  grid-column: 1/-1;
  color: var(--rc-muted);
  font-size: 12px;
}
.fields :deep(.task-field:has(.task-choices) .task-field-control) {
  grid-column: 1/-1;
}
.fields :deep(.task-choices) {
  display: flex;
  gap: 4px 10px;
  flex-wrap: wrap;
}
.fields :deep(.n-input-number) {
  width: 134px;
}
@container recruit-live (max-width: 590px) {
  .fields {
    grid-template-columns: minmax(0, 1fr);
  }
}
@container recruit-live (max-width: 503px) {
  .preferences {
    top: 84px;
  }
}
</style>
