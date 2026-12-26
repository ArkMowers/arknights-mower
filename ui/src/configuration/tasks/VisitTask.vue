<script setup>
import TaskRules from '../kit/TaskRules.vue'

// 访问好友：没有需要调整的参数。
const rules = [
  '每个游戏日访问好友基建一次，收取当天的信用。',
  '同时开启线索中的“领取信息板信用”时，信用商店购物缺少信用才领取信息板信用。'
]
</script>

<template>
  <TaskRules :rules="rules" />
</template>
