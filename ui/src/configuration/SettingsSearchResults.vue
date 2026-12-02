<script setup>
import { computed } from 'vue'
import ChevronForwardOutline from '@vicons/ionicons5/es/ChevronForwardOutline'
import { configurationIcons } from './icons'

// 搜索结果：设置中的分类和分组在前，任务配置中的任务在后；选择后直接打开到对应位置。
const props = defineProps({
  query: { type: String, default: '' },
  results: { type: Array, default: () => [] }
})
const emit = defineEmits(['select'])

const sections = computed(() =>
  [
    { id: 'settings', title: '设置', items: props.results.filter((item) => item.kind !== 'task') },
    { id: 'tasks', title: '任务配置', items: props.results.filter((item) => item.kind === 'task') }
  ].filter((section) => section.items.length)
)
</script>

<template>
  <section class="settings-search-results" aria-label="搜索结果">
    <p class="settings-search-summary" role="status">
      <template v-if="results.length"
        >找到 {{ results.length }} 项与“{{ query.trim() }}”相关的内容</template
      >
      <template v-else>
        没有找到与“{{ query.trim() }}”相关的设置或任务。可以换个说法，例如“托盘”“代理”“邮件”“截图”。
      </template>
    </p>
    <div v-for="section in sections" :key="section.id" class="settings-search-section">
      <h2 class="settings-search-heading">{{ section.title }}</h2>
      <ul class="settings-search-list">
        <li v-for="result in section.items" :key="result.id">
          <SessionLink
            :to="result.to"
            class="settings-search-result"
            @click.exact="emit('select', result)"
          >
            <span class="settings-search-icon" aria-hidden="true">
              <n-icon :component="configurationIcons[result.icon]" :size="18" />
            </span>
            <span class="settings-search-text">
              <span class="settings-search-title">{{ result.title }}</span>
              <span class="settings-search-place">{{ result.place }}</span>
            </span>
            <n-icon
              :component="ChevronForwardOutline"
              :size="16"
              class="settings-search-chevron"
              aria-hidden="true"
            />
          </SessionLink>
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.settings-search-results {
  display: grid;
  gap: 20px;
}

.settings-search-summary {
  margin: 0 2px;
  color: var(--mower-text-muted);
  font-size: 13px;
  line-height: 1.6;
}

.settings-search-heading {
  margin: 0 2px 8px;
  color: var(--mower-text-muted);
  font-size: 13px;
  font-weight: 600;
  line-height: 20px;
}

.settings-search-list {
  margin: 0;
  padding: 0;
  overflow: hidden;
  border: 1px solid var(--settings-border);
  border-radius: var(--settings-radius);
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-surface);
  list-style: none;
}

.settings-search-list > li + li {
  border-top: 1px solid var(--settings-border);
}

.settings-search-result {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 56px;
  padding: 8px 14px;
  color: inherit;
  text-decoration: none;
}

.settings-search-result:hover {
  background: var(--mower-control-hover);
}

.settings-search-result:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: -2px;
}

.settings-search-icon {
  display: inline-grid;
  flex: none;
  place-items: center;
  width: 32px;
  height: 32px;
  border-radius: calc(9px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-control-surface);
  color: var(--mower-text-muted);
}

.settings-search-text {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-width: 0;
}

.settings-search-title {
  font-size: 14px;
  font-weight: 500;
  line-height: 21px;
}

.settings-search-place {
  color: var(--mower-text-muted);
  font-size: 12.5px;
  line-height: 18px;
}

.settings-search-chevron {
  flex: none;
  color: var(--mower-text-muted);
  opacity: 0.6;
}
</style>
