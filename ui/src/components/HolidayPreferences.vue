<script setup>
import { computed } from 'vue'
import SettingsChoice from '@/components/SettingsChoice.vue'
import { useGuiStore } from '@/stores/gui'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'

const gui = useGuiStore()
const holidays = computed(() => [
  {
    label: '万圣节装饰',
    keywords: '巫异盛宴',
    dates: '10 月 24 日至 11 月 1 日',
    other: gui.christmasMode === 'on' ? '圣诞节装饰' : '',
    mode: gui.halloweenMode,
    saving: gui.halloweenSaving,
    error: gui.halloweenError,
    set: gui.setHalloweenMode,
    retry: gui.retryHalloweenMode
  },
  {
    label: '圣诞节装饰',
    keywords: '冰原信使 平安夜 圣诞主题 澄闪',
    dates: '12 月 24 日至 26 日',
    detail: '使用默认背景时，未开始的运行日志页会显示澄闪的圣诞贺卡。',
    other: gui.halloweenMode === 'on' ? '万圣节装饰' : '',
    mode: gui.christmasMode,
    saving: gui.christmasSaving,
    error: gui.christmasError,
    set: gui.setChristmasMode,
    retry: gui.retryChristmasMode
  }
])
const options = [
  { value: 'auto', label: '自动' },
  { value: 'on', label: '开启' },
  { value: 'off', label: '关闭' }
]
</script>

<template>
  <SettingsRow
    v-for="holiday in holidays"
    :key="holiday.label"
    :label="holiday.label"
    :data-settings-keywords="`${holiday.keywords} 节日 装饰 自动 开启 关闭`"
  >
    <template #description>
      自动显示时间为每年 {{ holiday.dates }}。{{ holiday.detail }}
      <template v-if="holiday.other">手动开启本项后，{{ holiday.other }}将恢复自动。</template>
    </template>
    <template #default="{ descriptionId }">
      <SettingsChoice
        :value="holiday.mode"
        :description-id="descriptionId"
        :options="options"
        :disabled="gui.displayDisabled"
        :busy="holiday.saving"
        :label="holiday.label"
        @update:value="holiday.set"
      />
    </template>
    <template v-if="holiday.error" #extra>
      <n-alert type="error" :show-icon="false" role="alert">
        {{ holiday.error }}
        <n-button
          text
          :disabled="gui.loading || (gui.loaded && gui.displayDisabled)"
          @click="holiday.retry"
          >重试</n-button
        >
      </n-alert>
    </template>
  </SettingsRow>
</template>
