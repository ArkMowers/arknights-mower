<script setup>
import { computed, ref } from 'vue'
import { useConfigStore } from '@/stores/config'
import GamePerformanceTest from './GamePerformanceTest.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'

const props = defineProps({
  observation: { type: Object, default: null },
  disabled: { type: Boolean, default: false },
  testEnabled: { type: Boolean, default: false }
})
const config = useConfigStore()
const gameTestRunning = ref(false)
const labels = { auto: '自动', xhigh: '极高', high: '高', medium: '中', low: '低' }
const options = computed(() => Object.entries(labels).map(([value, label]) => ({ value, label })))
const resourceLabel = computed(() => {
  const info = props.observation
  return info?.status === 'available'
    ? `CPU ${info.cpu_cores} 核 · 内存 ${(info.memory_mb / 1024).toFixed(1)} GiB`
    : ''
})

function applyMode(mode) {
  if (
    config.manager_owned_device ||
    props.disabled ||
    gameTestRunning.value ||
    !options.value.some((item) => item.value === mode)
  )
    return
  config.performance_mode = mode
}
</script>

<template>
  <SettingsRow class="performance-settings" stacked>
    <template #label>
      设备性能适配
      <help-text>
        自动从极高开始，按选人反馈调整。切换档位不改时间参数；资源信息仅供参考。当前生效：{{
          labels[config.performance_effective_mode] || '待运行'
        }}。
      </help-text>
    </template>
    <template #description>
      “极高”和“高”优先保证速度。“中”和“低”增加画面确认次数，适合运行较慢的设备。
    </template>
    <n-radio-group
      v-if="!config.manager_owned_device"
      :value="config.performance_mode"
      :disabled="disabled || gameTestRunning"
      aria-label="设备性能适配"
      @update:value="applyMode"
    >
      <n-flex :size="12">
        <n-radio v-for="option in options" :key="option.value" :value="option.value">
          {{ option.label }}
        </n-radio>
      </n-flex>
    </n-radio-group>
    <n-text v-else>当前档位：{{ labels[config.performance_mode] }}；请在多开管理器中修改。</n-text>
    <template #extra>
      <div class="performance-extra">
        <n-text v-if="resourceLabel" depth="3" class="performance-resources" aria-live="polite">
          {{ resourceLabel }}
        </n-text>
        <n-text v-else-if="observation?.status === 'unavailable'" depth="3" role="status">
          {{ observation.message }}
        </n-text>
        <n-text v-else-if="config.runtime_platform !== 'android'" depth="3">
          测试连接后显示设备 CPU 与内存信息。
        </n-text>
        <GamePerformanceTest
          :disabled="disabled || !testEnabled"
          @running="gameTestRunning = $event"
        />
      </div>
    </template>
  </SettingsRow>
</template>

<style scoped>
.performance-extra {
  display: grid;
  justify-items: start;
  gap: 8px;
  font-size: 12.5px;
}

.performance-resources {
  font-variant-numeric: tabular-nums;
}
</style>
