<script setup>
import TaskRules from '../kit/TaskRules.vue'

// 活动签到：没有需要调整的参数。
const rules = [
  '识别签到活动的登录进度，补领已解锁且尚未领取的奖励。',
  '首页有多个签到活动时，按从上到下的顺序依次检查。',
  '暂不支持特殊登录活动和不同布局的十五日签到页面。',
  '与领取邮件、森空岛签到和 MAA 领取奖励相互独立。'
]
</script>

<template>
  <TaskRules :rules="rules" />
</template>
