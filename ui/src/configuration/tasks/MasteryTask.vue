<script setup>
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import TaskField from '../kit/TaskField.vue'
import TaskFields from '../kit/TaskFields.vue'

// 技能专精：专精计划在养成规划中设置，这里只保留专精过程的记录方式。
const { save_mastery_screenshots } = storeToRefs(useConfigStore())
</script>

<template>
  <TaskFields>
    <TaskField
      label="保存专精收取截图"
      inline
      help="保存首次等待、按钮出现和专精完成的画面到 screenshot/mastery，单次最多 3 张，保留最近 100 张；关闭日常截图保存时仍会保存。"
    >
      <n-switch v-model:value="save_mastery_screenshots" aria-label="保存专精收取截图" />
    </TaskField>
  </TaskFields>
</template>
