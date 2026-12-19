<script setup>
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import { usePlanStore } from '@/stores/plan'
import WorkshopManualSettings from '@/components/WorkshopManualSettings.vue'

// 加工站合成：逐条管理加工干员和要合成的材料。
const { item_list, workshop_manual_settings, workshop_preset_warning } =
  storeToRefs(useConfigStore())
const { operators } = storeToRefs(usePlanStore())
</script>

<template>
  <WorkshopManualSettings
    v-model="workshop_manual_settings"
    :migration-warning="workshop_preset_warning"
    :operators="operators"
    :item_list="item_list"
  />
</template>
