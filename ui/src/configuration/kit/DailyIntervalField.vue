<script setup>
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import TaskField from './TaskField.vue'

// 日常任务间隔：与设置 → 运行 → 执行频率是同一项。刷理智、活动商店兑换和仓库物品混合读取
// 都按这个间隔执行，在任务里直接修改，不必跳到设置。
const { maa_gap } = storeToRefs(useConfigStore())
</script>

<template>
  <TaskField
    label="日常任务间隔"
    hint="MAA 日常、刷理智、活动商店兑换和仓库读取共用"
    help="与设置 → 运行中的日常任务间隔是同一项，在任一处修改都会同时改变。可以填小数。"
  >
    <mower-input-number
      v-model:value="maa_gap"
      :min="0"
      :step="0.5"
      :input-props="{ 'aria-label': '日常任务间隔' }"
    >
      <template #suffix>小时</template>
    </mower-input-number>
  </TaskField>
</template>
