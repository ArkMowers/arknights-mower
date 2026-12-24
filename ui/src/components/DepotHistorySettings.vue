<script setup>
import { useConfigStore } from '@/stores/config'
import { storeToRefs } from 'pinia'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'

const { depot_history_limit, depot_history_keep } = storeToRefs(useConfigStore())
</script>

<template>
  <SettingsGroup
    anchor="depot-history"
    title="仓库历史"
    description="每次扫描生成一条记录。按每 3 小时扫描一次计算，默认的 3000 条约覆盖一年。"
  >
    <SettingsRow
      label="读取条数"
      description="限制仓库趋势、环比和快照对比的读取量。减少条数可加快加载，不删除本地记录。"
    >
      <mower-input-number
        v-model:value="depot_history_limit"
        :min="1"
        :max="20000"
        :input-props="{ 'aria-label': '读取条数' }"
      >
        <template #suffix>条</template>
      </mower-input-number>
    </SettingsRow>
    <SettingsRow
      label="保留条数"
      description="超出上限时优先删除最早的记录。降低上限后，下次扫描时清理。设为 0 表示永久保留。"
    >
      <mower-input-number
        v-model:value="depot_history_keep"
        :min="0"
        :input-props="{ 'aria-label': '保留条数' }"
      >
        <template #suffix>条</template>
      </mower-input-number>
    </SettingsRow>
  </SettingsGroup>
</template>
