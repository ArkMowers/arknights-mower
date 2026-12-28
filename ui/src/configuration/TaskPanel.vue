<script setup>
import { computed } from 'vue'
import ArrowForwardOutline from '@vicons/ionicons5/es/ArrowForwardOutline'
import ChevronForward from '@vicons/ionicons5/es/ChevronForward'
import TimeOutline from '@vicons/ionicons5/es/TimeOutline'
import { useConfigStore } from '@/stores/config'
import { findTask } from './catalog'
import { taskIssues, taskTiming } from './taskState'
import MaaPathField from './kit/MaaPathField.vue'
import SettingsNote from './kit/SettingsNote.vue'

// 当前任务的内容：一行说明它做什么、什么时候执行、由谁执行，缺少的前提条件和处理入口，
// 然后是任务自己的参数；主要配置在其他页面的任务先给出那个页面的入口。
const props = defineProps({
  task: { type: String, required: true },
  context: { type: Object, default: () => ({}) }
})

const config = useConfigStore()
const definition = computed(() => findTask(props.task))
const timing = computed(() => taskTiming(config, props.task))
const issues = computed(() => taskIssues(config, props.task, props.context))
const related = computed(() => definition.value.related ?? [])
const primary = computed(() => related.value.filter((item) => item.primary))
const secondary = computed(() => related.value.filter((item) => !item.primary))
</script>

<template>
  <div class="task-panel" :data-task-panel="definition.id">
    <p class="task-panel-meta">
      <span class="task-panel-description">{{ definition.description }}</span>
      <span class="task-panel-chip">
        <n-icon :component="TimeOutline" :size="13" aria-hidden="true" />
        {{ timing.cadence }}
        <SessionLink v-if="timing.to" :to="timing.to" class="task-panel-chip-link">{{
          timing.note
        }}</SessionLink>
        <span v-else-if="timing.note" class="task-panel-chip-note">{{ timing.note }}</span>
      </span>
      <span class="task-panel-chip">由 {{ timing.runner }} 执行</span>
    </p>

    <SettingsNote v-for="issue in issues" :key="issue.text" type="warning" class="task-panel-note">
      {{ issue.text }}
      <MaaPathField v-if="issue.fix === 'maa-path'" />
      <template v-if="issue.action" #action>
        <SessionLink :to="issue.action.to" class="settings-link task-panel-action">
          {{ issue.action.label }}
          <n-icon :component="ChevronForward" :size="13" aria-hidden="true" />
        </SessionLink>
      </template>
    </SettingsNote>

    <SessionLink v-for="item in primary" :key="item.to" :to="item.to" class="task-panel-primary">
      <n-button type="primary" secondary>
        打开{{ item.title }}
        <template #icon><n-icon :component="ArrowForwardOutline" /></template>
      </n-button>
      <span class="task-panel-primary-text">{{ item.description }}</span>
    </SessionLink>

    <div class="task-panel-body"><slot /></div>

    <nav v-if="secondary.length" class="task-panel-links" aria-label="相关页面">
      <SessionLink
        v-for="item in secondary"
        :key="item.to"
        :to="item.to"
        class="task-panel-link"
        :data-tip="item.description"
      >
        {{ item.title }}
        <n-icon :component="ChevronForward" :size="12" aria-hidden="true" />
      </SessionLink>
    </nav>
  </div>
</template>

<style scoped>
.task-panel {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 14px;
  min-width: 0;
}

.task-panel-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  margin: 0;
  color: var(--mower-supporting-ink);
  font-size: 13px;
  line-height: 20px;
}

.task-panel-description {
  margin-right: 4px;
}

.task-panel-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0 9px;
  border: 1px solid var(--settings-border);
  border-radius: 999px;
  background: var(--mower-surface);
  color: var(--mower-text);
  white-space: nowrap;
}

.task-panel-chip .n-icon {
  color: var(--mower-text-muted);
}

.task-panel-chip-link,
.task-panel-chip-note {
  margin-left: 2px;
}

.task-panel-chip-link {
  color: var(--mower-primary-ink);
  text-decoration: none;
}

.task-panel-chip-link:hover {
  text-decoration: underline;
}

.task-panel-chip-note {
  color: var(--mower-text-muted);
}

.task-panel-action {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  font-weight: 600;
  white-space: nowrap;
}

@container task-pages (max-width: 480px) {
  .task-panel-note {
    display: grid;
    grid-template-columns: 16px minmax(0, 1fr);
    gap: 6px 10px;
  }
  .task-panel-note :deep(.settings-note-action) {
    grid-column: 2;
  }
}

.task-panel-primary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 12px;
  color: var(--mower-text-muted);
  font-size: 12.5px;
  text-decoration: none;
}

.task-panel-primary :deep(.n-button__icon) {
  order: 1;
  margin: 0 0 0 6px;
}

.task-panel-body {
  min-width: 0;
}

.task-panel-body:empty {
  display: none;
}

.task-panel-links {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
  font-size: 12.5px;
}

.task-panel-link {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  color: var(--mower-primary);
  text-decoration: none;
}

.task-panel-link:hover {
  text-decoration: underline;
}
</style>
