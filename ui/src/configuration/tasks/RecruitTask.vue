<script setup>
import { computed } from 'vue'
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import TaskField from '../kit/TaskField.vue'
import TaskFields from '../kit/TaskFields.vue'

// 公开招募：多久检查一次、招募哪些词条，以及怎样处理支援机械。
const {
  recruitment_permit,
  recruit_robot,
  recruit_auto_robot,
  recruit_gap,
  recruit_auto_5,
  recruit_auto_only5
} = storeToRefs(useConfigStore())

const fiveStarOptions = [
  { value: '1', label: '自动选择并招募' },
  { value: '2', label: '保留，等待手动选择' }
]
const fiveStar = computed({
  get: () => (Number(recruit_auto_5.value) === 1 ? '1' : '2'),
  set: (value) => (recruit_auto_5.value = Number(value))
})
const permitHint = computed(() => {
  const permit = Number(recruitment_permit.value)
  return Number.isFinite(permit) ? `招聘许可少于 ${permit} 张时跳过三星招募` : ''
})
</script>

<template>
  <TaskFields>
    <TaskField label="检查间隔" help="在基建空档中每隔这么久检查一次公开招募，可以填小数。">
      <mower-input-number
        v-model:value="recruit_gap"
        :min="0"
        :input-props="{ 'aria-label': '公开招募检查间隔' }"
      >
        <template #suffix>小时</template>
      </mower-input-number>
    </TaskField>
    <TaskField label="三星招募阈值" :hint="permitHint">
      <mower-input-number
        v-model:value="recruitment_permit"
        :min="0"
        :input-props="{ 'aria-label': '三星招募阈值' }"
      >
        <template #suffix>张</template>
      </mower-input-number>
    </TaskField>
    <TaskField label="五星词条">
      <n-radio-group
        v-model:value="fiveStar"
        class="task-choices"
        name="recruit-five-star"
        aria-label="五星招募策略"
      >
        <n-radio v-for="option in fiveStarOptions" :key="option.value" :value="option.value">
          {{ option.label }}
        </n-radio>
      </n-radio-group>
    </TaskField>
    <TaskField v-if="fiveStar === '2'" label="组合唯一时自动选择" inline>
      <n-switch v-model:value="recruit_auto_only5" aria-label="五星词条组合唯一时自动选择" />
    </TaskField>
  </TaskFields>
  <TaskFields title="支援机械">
    <TaskField label="保留支援机械标签" inline hint="出现支援机械词条时不自动招募">
      <n-switch v-model:value="recruit_robot" aria-label="保留支援机械标签" />
    </TaskField>
    <TaskField label="自动招募未满潜支援机械" inline>
      <n-switch v-model:value="recruit_auto_robot" aria-label="自动招募未满潜支援机械" />
      <template #help>
        需要森空岛干员及库存缓存。词条最高只有三星，且一星候选的潜能、对应信物和本轮已启动的招募合计仍不足满潜时，自动招募
        3 小时 50 分，不受三星招募阈值和保留标签限制；跨轮次未同步的结果仍可能影响判断。
      </template>
    </TaskField>
  </TaskFields>
</template>
