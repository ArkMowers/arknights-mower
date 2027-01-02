<script setup>
// 一组任务参数：按可用宽度排成网格；title 用于把同一任务的参数分成几组。
defineProps({ title: { type: String, default: '' } })
</script>

<template>
  <section class="task-fields">
    <h4 v-if="title" class="task-fields-title">{{ title }}</h4>
    <div class="task-fields-grid"><slot /></div>
  </section>
</template>
