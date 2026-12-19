<script setup>
import { computed } from 'vue'
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import { squadNames } from '../taskState'
import TaskField from '../kit/TaskField.vue'
import TaskFields from '../kit/TaskFields.vue'

// 信用作战：MAA 借助战完成 OF-1 时使用的编队。
const { credit_fight } = storeToRefs(useConfigStore())
const options = [1, 2, 3, 4].map((value) => ({ value: String(value), label: squadNames[value] }))
const squad = computed({
  get: () => String(credit_fight.value?.squad ?? 1),
  set: (value) => {
    if (credit_fight.value) credit_fight.value.squad = Number(value)
    else credit_fight.value = { squad: Number(value) }
  }
})
</script>

<template>
  <TaskFields>
    <TaskField label="使用编队" :hint="`借助战打 OF-1，使用${squadNames[Number(squad)]}中的干员`">
      <n-select
        v-model:value="squad"
        class="credit-fight-squad"
        :options="options"
        :consistent-menu-width="false"
        aria-label="信用作战编队"
      />
    </TaskField>
  </TaskFields>
</template>

<style scoped>
.credit-fight-squad {
  width: 140px;
}
</style>
