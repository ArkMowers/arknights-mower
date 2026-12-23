<script setup>
import { computed } from 'vue'
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import { useMowerStore } from '@/stores/mower'
import { isRelayPage } from '@/utils/instanceToken'
import ProcessControl from '@/components/ProcessControl.vue'
import SettingsChoice from '@/components/SettingsChoice.vue'
import SettingsGroup from '../kit/SettingsGroup.vue'
import SettingsNote from '../kit/SettingsNote.vue'
import SettingsRow from '../kit/SettingsRow.vue'

// 运行：什么时候开始、日常任务多久执行一次、两项任务之间做什么，以及重启或结束当前实例。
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
      idle: '停在当前画面，下一项任务开始得最快。',
      home: '即使空闲不足 5 分钟，也会按 Home 键返回设备桌面。指定 MuMu 应用编号时跳过此操作。',
      exit: '退出游戏，进一步降低功耗；下一项任务开始前重新打开游戏。',
      close: avd.value
        ? '关闭 Mower 启动的 AVD，下一项任务前再次启动时需要确认；普通退出 Mower 不会关闭 AVD。'
        : '关闭模拟器，空闲时几乎不占资源，也能避免模拟器长时间运行出问题；下一项任务前重新启动。'
    })[idleAction.value]
)
</script>

<template>
  <div class="run-section settings-stack">
    <SettingsNote v-if="managed" type="managed">
      启动后自动开始任务和任务之间的空闲动作由多开管理器统一管理。
    </SettingsNote>

    <SettingsGroup v-if="!managed" anchor="start" title="开始">
      <SettingsRow
        label="启动后自动开始任务"
        description="打开 Mower 后直接按计划运行，不需要点击“开始执行”。"
      >
        <n-switch v-model:value="start_automatically" aria-label="启动后自动开始任务" />
      </SettingsRow>
    </SettingsGroup>

    <SettingsGroup anchor="rhythm" title="执行频率">
      <SettingsRow
        label="日常任务间隔"
        description="MAA 日常、刷理智、仓库扫描和制造站补货每隔这么久执行一次，可以填小数。"
      >
        <mower-input-number
          v-model:value="maa_gap"
          :min="0"
          :step="0.5"
          :input-props="{ 'aria-label': '日常任务间隔' }"
        >
          <template #suffix>小时</template>
        </mower-input-number>
      </SettingsRow>
      <template #footer>
        领取邮件等每日任务按游戏日检查；公开招募和信赖检查使用各自的间隔，在任务配置中设置。
      </template>
    </SettingsGroup>

    <SettingsGroup v-if="!managed && desktop" anchor="idle" title="任务之间">
      <SettingsRow label="任务结束后" :description="idleDescription">
        <SettingsChoice
          :value="idleAction"
          :options="idleOptions"
          label="任务结束后"
          @update:value="idleAction = $event"
        />
      </SettingsRow>
      <SettingsRow
        v-if="simulator.name === 'MuMu12' && close_simulator_when_idle"
        label="关闭 MuMu 12 时断开该实例的 ADB 连接"
        description="只执行 adb disconnect 断开这个实例的地址，不结束 adb 进程，也不影响其他模拟器或工具。遇到 adb 断连问题时可以尝试开启。"
      >
        <n-switch
          v-model:value="fix_mumu12_adb_disconnect"
          aria-label="关闭MuMu模拟器12时断开该实例的adb连接"
        />
      </SettingsRow>
    </SettingsGroup>

    <ProcessControl
      v-if="desktop && !relay"
      :running="running"
      :resume-only="managed && config.extra_settings_visible !== true"
    />
  </div>
</template>

<style scoped>
.run-section {
  min-width: 0;
}
</style>
