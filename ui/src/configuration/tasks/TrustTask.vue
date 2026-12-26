<script setup>
import { computed } from 'vue'
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import TaskField from '../kit/TaskField.vue'
import TaskFields from '../kit/TaskFields.vue'

// 自动切换信赖：多久检查一次，以及什么时候换上信赖更低的干员。
const { trust_rotation_prefer_low, trust_rotation_threshold, trust_rotation_interval } =
  storeToRefs(useConfigStore())

const thresholdText = computed(() => `${trust_rotation_threshold.value ?? 100}%`)
</script>

<template>
  <TaskFields>
    <TaskField label="检查间隔" help="在基建空档中每隔这么久检查一次基建副手和已建造的活动室。">
      <n-input-number
        v-model:value="trust_rotation_interval"
        :min="1"
        :max="168"
        :input-props="{ 'aria-label': '信赖检查间隔' }"
      >
        <template #suffix>小时</template>
      </n-input-number>
    </TaskField>
    <TaskField
      label="优先信赖较低的干员"
      inline
      :hint="
        trust_rotation_prefer_low
          ? `现任达到 ${thresholdText} 且有更低的候选时更换`
          : '现任信赖达到 200% 后更换'
      "
    >
      <n-switch v-model:value="trust_rotation_prefer_low" aria-label="优先选择信赖较低的干员" />
      <template #help>
        <div>副手和活动室分别检查，同一干员可以同时担任两者，并保留原来的工作或休息状态。</div>
        <div>开启后，现任达到阈值且有低于阈值的合格候选时更换；没有这样的候选时保留到 200%。</div>
        <div>某一类的合格候选均满 200% 时，保留当前安排并跳过这一类。</div>
      </template>
    </TaskField>
    <TaskField label="信赖阈值" :disabled="!trust_rotation_prefer_low">
      <n-input-number
        v-model:value="trust_rotation_threshold"
        :disabled="!trust_rotation_prefer_low"
        :min="1"
        :max="200"
        :precision="0"
        :input-props="{ 'aria-label': '优先信赖阈值' }"
      >
        <template #suffix>%</template>
      </n-input-number>
    </TaskField>
  </TaskFields>
</template>
