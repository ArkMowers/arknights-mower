<script setup>
import SearchOutline from '@vicons/ionicons5/es/SearchOutline'

// 列表顶部的搜索框；筛选当前页面的条目，另一页面的匹配由列表在下方列出。
defineProps({ placeholder: { type: String, default: '搜索' } })
const query = defineModel({ type: String, default: '' })
</script>

<template>
  <div class="configuration-search" role="search">
    <n-input
      v-model:value="query"
      :clearable="Boolean(query)"
      :placeholder="placeholder"
      :input-props="{ 'aria-label': placeholder, type: 'search' }"
    >
      <template #prefix>
        <n-icon :component="SearchOutline" :size="16" aria-hidden="true" />
      </template>
    </n-input>
  </div>
</template>

<style scoped>
.configuration-search {
  container: configuration-search / inline-size;
  min-width: 0;
}

@container configuration-search (max-width: 146px) {
  .configuration-search :deep(.n-input__prefix) {
    display: none;
  }
}

/* 输入框自带清除按钮；隐藏浏览器为搜索框另加的清除按钮，避免出现两个“×”。 */
.configuration-search :deep(input[type='search']::-webkit-search-cancel-button),
.configuration-search :deep(input[type='search']::-webkit-search-decoration) {
  appearance: none;
  display: none;
}
</style>
