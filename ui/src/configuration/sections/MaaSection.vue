<script setup>
import { computed } from 'vue'
import DeferredSettingsPanel from '@/components/DeferredSettingsPanel.vue'
import { updateAvailability } from '../catalog'
import { useConfigurationContext } from '../context'
import SettingsGroup from '../kit/SettingsGroup.vue'
import SettingsNote from '../kit/SettingsNote.vue'

// MAA：MAA 的位置与连接、日常结束后恢复的游戏主题，以及 MAA 本体与资源的下载和更新。
// MAA 更新与“更新”分类使用同一可用条件；不能在这里更新时说明原因。
defineProps({ eagerUpdates: Boolean })
const context = useConfigurationContext()
const updates = computed(() => updateAvailability(context.value, 'MAA'))
const loadMaaBasic = () => import('@/components/MaaBasic.vue')
const loadMaaUpdates = () => import('@/components/MaaUpdates.vue')
</script>

<template>
  <div class="settings-stack">
    <DeferredSettingsPanel :load="loadMaaBasic" title="MAA 设置" />
    <DeferredSettingsPanel
      v-if="updates.editable"
      id="maa-update"
      title="MAA 更新"
      :load="loadMaaUpdates"
      :eager="eagerUpdates"
    />
    <SettingsGroup v-else anchor="maa-update" title="MAA 更新">
      <SettingsNote type="managed">{{ updates.note }}</SettingsNote>
    </SettingsGroup>
  </div>
</template>
