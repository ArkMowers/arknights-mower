<script setup>
import { useConfigStore } from '@/stores/config'
import TaskField from '../kit/TaskField.vue'
import TaskFields from '../kit/TaskFields.vue'

// MAA 领取奖励：六项奖励分别选择；任务开关在全部关闭时关闭，打开时选择全部六项。
const config = useConfigStore()
const rewards = [
  { key: 'maa_mail', label: '领取所有邮件奖励' },
  { key: 'maa_recruit', label: '进行每日免费单抽', help: '使用限定寻访赠送的每日免费单抽。' },
  { key: 'maa_orundum', label: '领取幸运墙合成玉' },
  { key: 'maa_mining', label: '领取限时开采许可合成玉' },
  { key: 'maa_specialaccess', label: '领取赠送月卡奖励' },
  {
    key: 'maa_signinevent',
    label: '领取限时签到活动奖励',
    help: '仅支持常见横向签到版型，不含新春等特殊版型；没有活动时自动跳过。'
  }
]
</script>

<template>
  <TaskFields>
    <TaskField
      v-for="reward in rewards"
      :key="reward.key"
      :label="reward.label"
      :help="reward.help ?? ''"
      inline
    >
      <n-switch v-model:value="config[reward.key]" :aria-label="reward.label" />
    </TaskField>
  </TaskFields>
</template>
