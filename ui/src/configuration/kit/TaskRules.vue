<script setup>
// 没有参数的任务：只说明无需设置，运行规则放在“?”中，需要时再看。
defineProps({
  text: { type: String, default: '无需设置。' },
  rules: { type: Array, default: () => [] }
})
</script>

<template>
  <p class="task-rules">
    <span>{{ text }}</span>
    <help-text v-if="rules.length" label="运行规则">
      <ul class="task-rules-list">
        <li v-for="rule in rules" :key="rule">{{ rule }}</li>
      </ul>
    </help-text>
  </p>
</template>

<style scoped>
.task-rules {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  color: var(--mower-text-muted);
  font-size: 13px;
  line-height: 20px;
}

.task-rules-list {
  margin: 0;
  padding-inline-start: 18px;
}
</style>
