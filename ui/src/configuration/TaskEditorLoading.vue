<script setup>
import LoadingSkeleton from '@/components/LoadingSkeleton.vue'

// 任务参数或设置分类加载期间的骨架：一组参数的标题和带边框的表面，表面里几行“名称和说明、控件”
// 的占位，与加载后的参数组同一个形状，加载完成后内容在原位出现。占位块等 0.15 秒才淡入，
// 加载得快时不会出现（见 styles/skeleton.css）。
defineProps({ label: { type: String, default: '正在加载任务设置' } })

const rows = [
  { name: '6em', hint: '11em', control: '7.5rem' },
  { name: '5em', hint: '', control: '2.75rem' },
  { name: '7em', hint: '9em', control: '9rem' }
]
</script>

<template>
  <LoadingSkeleton class="task-editor-loading" :label="label">
    <span class="skeleton-bone skeleton-line task-editor-loading-title" />
    <div class="skeleton-card task-editor-loading-card">
      <div v-for="(row, index) in rows" :key="index" class="task-editor-loading-row">
        <span class="task-editor-loading-text">
          <span class="skeleton-bone skeleton-line" :style="{ '--skeleton-w': row.name }" />
          <span
            v-if="row.hint"
            class="skeleton-bone skeleton-line task-editor-loading-hint"
            :style="{ '--skeleton-w': row.hint }"
          />
        </span>
        <span class="skeleton-bone task-editor-loading-control" :style="{ width: row.control }" />
      </div>
    </div>
  </LoadingSkeleton>
</template>

<style scoped>
.task-editor-loading {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 10px;
  padding: 4px 0;
}

.task-editor-loading-title {
  --skeleton-w: 4.5em;
  height: 12px;
  margin-left: 2px;
}

.task-editor-loading-card {
  gap: 0;
  padding: 0;
  border-color: var(--settings-border);
}

.task-editor-loading-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
  min-height: 52px;
  padding: var(--settings-row-block) var(--settings-row-inline);
}

.task-editor-loading-row + .task-editor-loading-row {
  border-top: 1px solid var(--settings-divider);
}

.task-editor-loading-text {
  display: grid;
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
  gap: 7px;
}

.task-editor-loading-text .skeleton-line {
  max-width: 100%;
}

.task-editor-loading-hint {
  height: 8px;
}

.task-editor-loading-control {
  height: 28px;
  border-radius: calc(8px * var(--mower-corner-scale, 1));
}
</style>
