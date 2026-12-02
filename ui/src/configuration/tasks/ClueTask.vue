<script setup>
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import TaskField from '../kit/TaskField.vue'
import TaskFields from '../kit/TaskFields.vue'

// 线索搜集与交流：线索怎样赠送，以及是否领取信息板上的信用。
const { clue_message_board_enable, leifeng_mode } = storeToRefs(useConfigStore())
</script>

<template>
  <TaskFields>
    <TaskField
      label="雷锋模式"
      inline
      :hint="leifeng_mode ? '赠送多余的线索' : '超过 9 个线索才赠送'"
    >
      <n-switch v-model:value="leifeng_mode" aria-label="雷锋模式" />
    </TaskField>
    <TaskField
      label="领取信息板信用"
      inline
      help="在线索流程和购物中进入信息板，领取上周结算或本周信用。也决定信用商店购物能否领取信息板信用，关闭线索搜集时仍然生效。"
    >
      <n-switch v-model:value="clue_message_board_enable" aria-label="领取信息板信用" />
    </TaskField>
  </TaskFields>
</template>
