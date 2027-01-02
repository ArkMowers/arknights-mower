<script setup>
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import TaskField from '../kit/TaskField.vue'
import TaskFields from '../kit/TaskFields.vue'

// 领取邮件：由 Mower 领取游戏内邮件，与 MAA 领取奖励中的邮件奖励相互独立。
const { mail_skip_clear_read } = storeToRefs(useConfigStore())
</script>

<template>
  <TaskFields>
    <TaskField
      label="跳过清除已读"
      inline
      help="只影响 Mower 领取邮件；MAA 领取奖励中的“领取所有邮件奖励”单独设置。"
      :hint="mail_skip_clear_read ? '保留已读邮件，之后可在游戏中查看' : '领取后清除已读邮件'"
    >
      <n-switch v-model:value="mail_skip_clear_read" aria-label="跳过清除已读" />
    </TaskField>
  </TaskFields>
</template>
