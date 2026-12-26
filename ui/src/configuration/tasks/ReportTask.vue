<script setup>
import TaskRules from '../kit/TaskRules.vue'

// 读取基报：没有需要调整的参数。
const rules = [
  '每个游戏日读取一次基建报告，记录当天的基建产出。',
  '基建报表按日合并基报、合成玉与贸易订单记录，计算折算收益。'
]
</script>

<template>
  <TaskRules :rules="rules" />
</template>
