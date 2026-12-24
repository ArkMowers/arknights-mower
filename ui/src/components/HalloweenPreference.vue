<script setup>
import { onMounted } from 'vue'
import { storeToRefs } from 'pinia'
import SettingsChoice from '@/components/SettingsChoice.vue'
import { useGuiStore } from '@/stores/gui'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'

const gui = useGuiStore()
const { halloweenMode, halloweenDisabled, halloweenSaving, halloweenError } = storeToRefs(gui)
const options = [
  { value: 'auto', label: '自动' },
  { value: 'on', label: '开启' },
  { value: 'off', label: '关闭' }
]

onMounted(() => void gui.load())
</script>

<template>
  <SettingsRow
    class="halloween-preference"
    label="万圣节装饰"
    description="标题栏、侧栏和运行按钮上的节日装饰。自动模式在每年 10 月 24 日至 11 月 1 日显示。"
    data-settings-keywords="万圣节 装饰 巫异盛宴 节日 自动 开启 关闭"
  >
    <template #default="{ descriptionId }">
      <SettingsChoice
        :value="halloweenMode"
        :description-id="descriptionId"
        :options="options"
        :disabled="halloweenDisabled"
        :busy="halloweenSaving"
        label="万圣节装饰"
        @update:value="gui.setHalloweenMode"
      />
    </template>
    <template v-if="halloweenError" #extra>
      <n-alert type="error" :show-icon="false" role="alert">
        {{ halloweenError }}
        <n-button
          text
          :disabled="gui.loading || (gui.loaded && halloweenDisabled)"
          @click="gui.retryHalloweenMode"
          >重试</n-button
        >
      </n-alert>
    </template>
  </SettingsRow>
</template>
