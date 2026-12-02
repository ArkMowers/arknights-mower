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
    description="每次扫描仓库都会留下一条记录，仓库页用它绘制趋势和对比。每 3 小时扫描一次时，默认的 3000 条约可查看一年。"
  >
    <SettingsRow
      label="读取条数"
      description="仓库趋势、环比与快照对比最多读取多少条记录。条数越多，仓库页加载越慢；不影响本地保留的记录。"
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
      description="本地最多保留多少条记录，超出后从最早的开始删除。填 0 表示一直保留；改小后在下一次扫描仓库时生效。"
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
