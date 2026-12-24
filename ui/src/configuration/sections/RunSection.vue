<script setup>
import { computed } from 'vue'
import { storeToRefs } from 'pinia'
import PlayerPlay from '@vicons/tabler/es/PlayerPlay'
import Clock from '@vicons/tabler/es/Clock'
import Moon from '@vicons/tabler/es/Moon'
import { useConfigStore } from '@/stores/config'
import { useMowerStore } from '@/stores/mower'
import { isRelayPage } from '@/utils/instanceToken'
import ProcessControl from '@/components/ProcessControl.vue'
import SettingsChoice from '@/components/SettingsChoice.vue'
import SettingsGroup from '../kit/SettingsGroup.vue'
import SettingsNote from '../kit/SettingsNote.vue'
import SettingsRow from '../kit/SettingsRow.vue'

// 运行：启动方式、日常任务间隔、空闲操作和进程管理。
// 多开管理器启动的实例只保留日常任务间隔和重启续接，其余由管理器统一管理。
const config = useConfigStore()
const { running } = storeToRefs(useMowerStore())
const {
  start_automatically,
  maa_gap,
  runtime_platform,
  simulator,
  exit_game_when_idle,
  return_home_when_idle,
  close_simulator_when_idle,
  fix_mumu12_adb_disconnect
} = storeToRefs(config)

const relay = isRelayPage()
const managed = computed(() => Boolean(config.manager_owned_device))
const desktop = computed(() => runtime_platform.value !== 'android')
const simulatorLifecycleAllowed = computed(
  () => config.device_profile?.preset_id !== 'manual.physical'
)
const avd = computed(() => ['macos.avd', 'linux.avd'].includes(config.device_profile?.preset_id))
const idleAction = computed({
  get: () => {
    if (close_simulator_when_idle.value && simulatorLifecycleAllowed.value) return 'close'
    if (exit_game_when_idle.value) return 'exit'
    return return_home_when_idle.value ? 'home' : 'idle'
  },
  set: (value) => {
    return_home_when_idle.value = value === 'home'
    exit_game_when_idle.value = value === 'exit'
    close_simulator_when_idle.value = value === 'close'
  }
})
const idleOptions = computed(() => [
  { label: '不做处理', value: 'idle' },
  { label: '返回设备桌面', value: 'home' },
  { label: '退出游戏', value: 'exit' },
  ...(simulatorLifecycleAllowed.value ? [{ label: '关闭模拟器', value: 'close' }] : [])
])
// 说明当前选择带来的结果，而不是罗列全部选项。
const idleDescription = computed(
  () =>
    ({
      idle: '保持当前画面，等待下一项任务。',
      home: '即使空闲不足 5 分钟，也会按 Home 键返回设备桌面。指定 MuMu 应用编号时跳过此操作。',
      exit: '退出游戏，下一项任务开始前重新启动游戏。',
      close: avd.value
        ? '仅关闭由 Mower 启动的 AVD，再次启动时需确认。正常退出 Mower 时，AVD 仍会运行。'
        : '关闭模拟器以释放资源，下一项任务开始前重新启动。'
    })[idleAction.value]
)
</script>

<template>
  <div class="run-section settings-stack">
    <SettingsNote v-if="managed" type="managed">
      自动启动任务和空闲操作由多开管理器统一设置。
    </SettingsNote>

    <div class="run-sequence settings-group-surface">
      <SettingsGroup v-if="!managed" anchor="start" aria-label="开始" plain>
        <span class="run-step-icon" aria-hidden="true"><n-icon :component="PlayerPlay" /></span>
        <SettingsRow
          v-slot="{ descriptionId }"
          label="启动后自动开始任务"
          description="自动执行当前计划，无需点击“开始执行”。"
        >
          <n-switch
            v-model:value="start_automatically"
            aria-label="启动后自动开始任务"
            :aria-describedby="descriptionId"
          />
        </SettingsRow>
      </SettingsGroup>

      <SettingsGroup anchor="rhythm" aria-label="执行频率" plain>
        <span class="run-step-icon" aria-hidden="true"><n-icon :component="Clock" /></span>
        <SettingsRow description="适用于 MAA 日常、刷理智、活动商店兑换、仓库扫描和制造站补货。">
          <template #label>
            日常任务间隔
            <help-text label="日常任务间隔的适用范围">
              间隔支持小数。每日事项按游戏日检查。公开招募和信赖检查的间隔可在“任务配置”中单独设置。
            </help-text>
          </template>
          <template #default="{ descriptionId }">
            <mower-input-number
              class="settings-inline-number"
              v-model:value="maa_gap"
              :min="0"
              :step="0.5"
              :input-props="{ 'aria-label': '日常任务间隔', 'aria-describedby': descriptionId }"
            >
              <template #suffix>小时</template>
            </mower-input-number>
          </template>
        </SettingsRow>
      </SettingsGroup>

      <SettingsGroup v-if="!managed && desktop" anchor="idle" aria-label="任务之间" plain>
        <span class="run-step-icon" aria-hidden="true"><n-icon :component="Moon" /></span>
        <SettingsRow v-slot="{ descriptionId }" label="任务结束后" :description="idleDescription">
          <SettingsChoice
            :value="idleAction"
            :options="idleOptions"
            :description-id="descriptionId"
            label="任务结束后"
            @update:value="idleAction = $event"
          />
        </SettingsRow>
        <SettingsRow
          v-if="simulator.name === 'MuMu12' && close_simulator_when_idle"
          v-slot="{ descriptionId }"
          label="关闭 MuMu 12 时断开该实例的 ADB 连接"
          description="适用于 ADB 频繁断连的情况。仅对当前实例执行 adb disconnect，不结束 ADB 进程。"
        >
          <n-switch
            v-model:value="fix_mumu12_adb_disconnect"
            aria-label="关闭MuMu模拟器12时断开该实例的adb连接"
            :aria-describedby="descriptionId"
          />
        </SettingsRow>
      </SettingsGroup>
    </div>

    <ProcessControl
      v-if="desktop && !relay"
      :running="running"
      :resume-only="managed && config.extra_settings_visible !== true"
    />
  </div>
</template>

<style scoped>
/* 三段共用一条时间线，各自保留搜索锚点。 */
.run-section {
  container: run-section / inline-size;
}
.run-sequence {
  --step-size: 32px;
  --step-gap: 14px;
  --settings-row-block: 18px;
  --step-top: var(--settings-row-block);
}
.run-sequence > .settings-group {
  position: relative;
  margin: 0;
  border: 0;
}
.run-sequence .settings-row {
  padding-left: calc(var(--settings-row-inline) + var(--step-size) + var(--step-gap));
}
.run-step-icon {
  position: absolute;
  top: var(--step-top);
  left: var(--settings-row-inline);
  display: grid;
  place-items: center;
  width: var(--step-size);
  height: var(--step-size);
  background: var(--mower-primary-block);
  color: var(--mower-primary-ink);
  font-size: 18px;
  border-radius: 50%;
  pointer-events: none;
}
.run-sequence > .settings-group:not(:last-child)::after {
  content: '';
  position: absolute;
  left: calc(var(--settings-row-inline) + var(--step-size) / 2);
  top: calc(var(--step-top) + var(--step-size) + 5px);
  bottom: calc(5px - var(--step-top));
  width: 1px;
  background: var(--settings-border);
  pointer-events: none;
}
@container run-section (max-width: 560px) {
  .run-sequence {
    --step-size: 24px;
    --step-gap: 8px;
    --step-top: calc(var(--settings-row-block) + 4px);
    --settings-row-block: 14px;
    --settings-row-inline: 10px;
  }
  .run-sequence .settings-row {
    --settings-number-width: clamp(134px, 44cqw, 11rem);
    column-gap: 8px;
  }
  .run-sequence :deep(.settings-row-label) {
    min-height: 32px;
  }
  .run-step-icon {
    font-size: 15px;
  }
}
</style>
