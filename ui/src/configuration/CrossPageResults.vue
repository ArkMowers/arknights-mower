<script setup>
import { configurationIcons } from './icons'
import { setSearchFocus } from './searchFocus'

// 搜索时列出另一个页面中的匹配项，点击直接前往；指向某一项设置时，打开后标出这一行。
defineProps({
  title: { type: String, required: true },
  results: { type: Array, default: () => [] }
})
</script>

<template>
  <section v-if="results.length" class="cross-results" :aria-label="title">
    <h2 class="cross-results-title">{{ title }}</h2>
    <ul>
      <li v-for="result in results" :key="result.id">
        <SessionLink
          :to="result.to"
          match-hash
          class="cross-result"
          @click.exact="setSearchFocus(result)"
        >
          <n-icon
            :component="configurationIcons[result.icon ?? result.id]"
            :size="16"
            aria-hidden="true"
          />
          <span class="cross-result-text">
            <span>{{ result.title }}</span>
            <span class="cross-result-place">{{ result.place }}</span>
          </span>
        </SessionLink>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.cross-results {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--mower-divider);
}

.cross-results-title {
  margin: 0 0 4px;
  padding: 0 10px;
  color: var(--mower-text-muted);
  font-size: 12px;
  font-weight: 600;
  line-height: 24px;
}

.cross-results ul {
  margin: 0;
  padding: 0;
  list-style: none;
}

.cross-result {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 44px;
  padding: 4px 10px;
  border-radius: calc(10px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  color: inherit;
  text-decoration: none;
}

.cross-result:hover {
  background: var(--mower-control-hover);
}

.cross-result:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: -2px;
}

.cross-result .n-icon {
  flex: none;
  color: var(--mower-text-muted);
}

.cross-result-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
  font-size: 14px;
  line-height: 20px;
}

.cross-result-place {
  color: var(--mower-text-muted);
  font-size: 12px;
  line-height: 18px;
}
</style>
