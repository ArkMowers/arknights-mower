<script setup>
import { useConfigStore } from '@/stores/config'
import TaskField from '../kit/TaskField.vue'
import TaskFields from '../kit/TaskFields.vue'
import { maaRewards, ticketStores } from '../maaRewards'
import SettingsNote from '../kit/SettingsNote.vue'

const config = useConfigStore()
</script>

<template>
  <TaskFields>
    <TaskField
      v-for="reward in maaRewards"
      :key="reward.key"
      :label="reward.label"
      :help="reward.help ?? ''"
      inline
    >
      <n-switch v-model:value="config[reward.key]" :aria-label="reward.label" />
    </TaskField>
  </TaskFields>
  <TaskFields title="每月凭证兑换">
    <SettingsNote>
      兑换会消耗对应的凭证，需逐项勾选。请使用 MAA v6.24.0-beta.1 或更新版本及配套资源。
    </SettingsNote>
    <TaskField v-for="shop in ticketStores" :key="shop.label" :label="shop.label" :hint="shop.hint">
      <div class="task-choices">
        <n-checkbox
          v-for="item in shop.items"
          :key="item.key"
          v-model:checked="config[item.key]"
          :aria-label="shop.label + '兑换' + item.label"
          >{{ item.label }}</n-checkbox
        >
      </div>
    </TaskField>
  </TaskFields>
</template>
