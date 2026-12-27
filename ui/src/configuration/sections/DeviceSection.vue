<script setup>
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import DeviceSettings from '@/components/DeviceSettings.vue'
import PerformanceSettings from '@/components/PerformanceSettings.vue'
import SettingsChoice from '@/components/SettingsChoice.vue'
import SettingsGroup from '../kit/SettingsGroup.vue'
import SettingsRow from '../kit/SettingsRow.vue'

// 连接与启动：Mower 操作哪台设备、怎样截图和点击、怎样打开游戏。
// Android 应用自行管理设备连接，这里只保留服务器和性能档位。
const { package_type, runtime_platform, tap_to_launch_game } = storeToRefs(useConfigStore())

const serverOptions = [
  { value: 'official', label: '官服' },
  { value: 'bilibili', label: 'Bilibili 服' }
]
const launchOptions = [
  { label: '使用 adb 命令启动', value: 'adb' },
  { label: '点击屏幕启动', value: 'tap' },
  { label: '自定义命令启动', value: 'custom' }
]
const launchDescriptions = {
  adb: '适用于大多数模拟器。',
  tap: 'ADB 启动失败时，可改为点击桌面游戏图标。',
  custom: '使用自定义 Android shell 命令启动游戏。'
}
const defaultLaunchCommand =
  'input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard; am start -n {package}/{activity}'
</script>

<template>
  <div class="device-section settings-stack">
    <template v-if="runtime_platform === 'android'">
      <SettingsGroup anchor="target" title="游戏" description="设备连接由 Android 应用管理。">
        <SettingsRow
          v-slot="{ descriptionId }"
          label="服务器"
          description="选择设备上安装的游戏客户端。"
        >
          <SettingsChoice
            :description-id="descriptionId"
            :value="package_type"
            :options="serverOptions"
            label="服务器"
            @update:value="package_type = $event"
          />
        </SettingsRow>
      </SettingsGroup>
      <SettingsGroup anchor="performance" title="设备性能">
        <PerformanceSettings :test-enabled="true" />
      </SettingsGroup>
    </template>

    <DeviceSettings v-else :expanded="true">
      <template #launch>
        <SettingsGroup
          anchor="launch"
          title="启动游戏"
          description="游戏不在前台时按所选方式启动。"
        >
          <SettingsRow
            v-slot="{ descriptionId }"
            label="启动方式"
            :description="launchDescriptions[tap_to_launch_game.mode] ?? ''"
          >
            <SettingsChoice
              v-model:value="tap_to_launch_game.mode"
              :options="launchOptions"
              :description-id="descriptionId"
              label="启动游戏"
            />
          </SettingsRow>
          <SettingsRow
            v-if="tap_to_launch_game.mode === 'tap'"
            label="点击坐标"
            description="模拟器桌面上的游戏图标坐标。"
          >
            <label class="launch-coordinate">
              <span>X</span>
              <mower-input-number
                v-model:value="tap_to_launch_game.x"
                :show-button="false"
                :input-props="{ 'aria-label': '启动坐标 X' }"
              />
            </label>
            <label class="launch-coordinate">
              <span>Y</span>
              <mower-input-number
                v-model:value="tap_to_launch_game.y"
                :show-button="false"
                :input-props="{ 'aria-label': '启动坐标 Y' }"
              />
            </label>
          </SettingsRow>
          <SettingsRow v-if="tap_to_launch_game.mode === 'custom'" label="启动命令" stacked>
            <template #description>
              在 Android shell 中执行，可以使用 <code>{package}</code> 和 <code>{activity}</code>。
            </template>
            <n-input
              v-model:value="tap_to_launch_game.command"
              type="textarea"
              :autosize="{ minRows: 2 }"
              :input-props="{ 'aria-label': '启动命令', spellcheck: false }"
            />
            <n-button size="small" @click="tap_to_launch_game.command = defaultLaunchCommand">
              恢复预设命令
            </n-button>
          </SettingsRow>
        </SettingsGroup>
      </template>
    </DeviceSettings>
  </div>
</template>

<style scoped>
.device-section {
  min-width: 0;
}

.launch-coordinate {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--mower-text-muted);
  font-size: 13px;
}

.launch-coordinate :deep(.n-input-number) {
  width: 6.5rem;
}

code {
  padding: 0 4px;
  border-radius: 4px;
  background: var(--mower-control-surface);
  font-size: 12px;
}
</style>
