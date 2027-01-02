<script setup>
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
const axios = inject('axios')

import { useConfigStore } from '@/stores/config'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsNote from '@/configuration/kit/SettingsNote.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'
const store = useConfigStore()

import { storeToRefs } from 'pinia'
const selectedApp = computed(() => device_profile.value?.mumu_app_index != null)
const managerOwned = computed(() => manager_owned_device.value === true)
const {
  device_profile,
  manager_owned_device,
  runtime_platform,
  maa_path,
  maa_restore_theme_enable,
  maa_restore_theme,
  maa_conn_preset,
  maa_touch_option
} = storeToRefs(store)

import { folder_dialog } from '@/utils/dialog'
import { getMaaThemeOptions } from '@/utils/maa_theme_options'

const maa_theme_options = computed(() => getMaaThemeOptions(maa_restore_theme.value))

async function select_maa_dir() {
  if (managerOwned.value) return
  const folder_path = await folder_dialog()
  if (folder_path && !managerOwned.value) {
    maa_path.value = folder_path
  }
}

const maa_msg = ref('')
const maa_testing = ref(false)

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

async function test_maa() {
  if (managerOwned.value || maa_testing.value) return
  maa_testing.value = true
  maa_msg.value = '正在测试……'
  try {
    let response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/check-maa`)
    let data = response.data
    if (typeof data === 'string') {
      maa_msg.value = data
      return
    }
    while (!managerOwned.value && data.status === 'running') {
      maa_msg.value = data.message || '正在测试……'
      await sleep(1000)
      if (managerOwned.value) return
      response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/check-maa/status`)
      data = response.data
      if (typeof data === 'string') {
        maa_msg.value = data
        return
      }
    }
    maa_msg.value = data.message || '测试失败，请检查 MAA 日志'
  } catch (error) {
    maa_msg.value = `测试失败：${error.message}`
  } finally {
    maa_testing.value = false
  }
}

const maa_conn_presets = ref([])

async function get_maa_conn_presets() {
  if (managerOwned.value || selectedApp.value || disposed) return
  try {
    const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/maa-conn-preset`)
    if (managerOwned.value || selectedApp.value || disposed) return
    if (Array.isArray(response.data)) {
      maa_conn_presets.value = response.data.map((x) => ({ label: x, value: x }))
    } else {
      maa_conn_presets.value = []
      maa_msg.value = response.data.message || '读取 MAA 连接配置失败'
    }
  } catch (error) {
    if (managerOwned.value || selectedApp.value || disposed) return
    maa_msg.value = `读取连接配置失败：${error.message}`
  }
}

const maa_touch_options = ['maatouch', 'minitouch', 'adb'].map((x) => {
  return { label: x, value: x }
})

let disposed = false
let maa_path_refresh_timer = null

watch(maa_path, (value, previous_value) => {
  if (managerOwned.value || value === previous_value) return
  if (maa_path_refresh_timer) window.clearTimeout(maa_path_refresh_timer)
  maa_path_refresh_timer = window.setTimeout(get_maa_conn_presets, 400)
})

watch(selectedApp, (selected) => {
  if (!selected) get_maa_conn_presets()
})
onMounted(get_maa_conn_presets)

onUnmounted(() => {
  disposed = true
  if (maa_path_refresh_timer) window.clearTimeout(maa_path_refresh_timer)
})
</script>

<template>
  <div class="maa-basic settings-stack">
    <SettingsGroup v-if="!managerOwned" anchor="maa-connection" title="MAA 位置与连接">
      <template v-if="runtime_platform === 'android'">
        <SettingsNote type="managed">
          设备连接与 MAA 路径由 Android 应用管理。
          <template #action>
            <SessionLink to="/settings/updates#software-update" class="settings-link">
              导入官方 Android MAA 核心 / 兼容 Python 接口包
            </SessionLink>
          </template>
        </SettingsNote>
      </template>
      <template v-else>
        <SettingsRow
          label="MAA 目录"
          description="默认目录 @app/MAA 位于全局数据目录，所有实例共用。更新 Mower 时保留。"
        >
          <n-input-group>
            <n-input
              v-model:value="maa_path"
              placeholder="@app/MAA"
              :input-props="{ 'aria-label': 'MAA 目录', spellcheck: false }"
            />
            <n-button @click="select_maa_dir">浏览</n-button>
          </n-input-group>
        </SettingsRow>
        <SettingsRow
          v-if="selectedApp"
          label="连接配置"
          description="指定 MuMu 应用时锁定，截图和触控使用 MuMu IPC。测试前请先启动所选游戏。取消指定后恢复原设置。"
        >
          <n-input value="MowerBridge" aria-label="连接配置" disabled />
        </SettingsRow>
        <template v-else>
          <SettingsRow
            label="连接配置"
            :description="
              maa_conn_preset === 'MowerBridge'
                ? '沿用设备的截图和触控方式。转发画面和操作会增加延迟。'
                : '建议选择与模拟器同名的预设。'
            "
          >
            <n-select
              v-model:value="maa_conn_preset"
              :options="maa_conn_presets"
              :consistent-menu-width="false"
              aria-label="连接配置"
            />
            <n-button aria-label="刷新连接配置" @click="get_maa_conn_presets">刷新</n-button>
          </SettingsRow>
          <SettingsRow
            v-if="maa_conn_preset !== 'MowerBridge'"
            label="触控模式"
            description="建议使用 maatouch。点击无响应时可切换模式。"
          >
            <n-select
              v-model:value="maa_touch_option"
              :options="maa_touch_options"
              :consistent-menu-width="false"
              aria-label="触控模式"
              class="maa-touch"
            />
          </SettingsRow>
        </template>
        <SettingsRow label="检查连接" description="按当前设置启动 MAA，测试与设备的连接。">
          <n-button :loading="maa_testing" :disabled="maa_testing" @click="test_maa">
            测试连接
          </n-button>
          <template v-if="maa_msg" #extra>
            <p class="settings-output" role="status">{{ maa_msg }}</p>
          </template>
        </SettingsRow>
      </template>
    </SettingsGroup>

    <SettingsGroup anchor="maa-theme" title="游戏主题">
      <SettingsRow>
        <template #label>
          日常任务结束后恢复主题
          <help-text label="恢复主题说明" :max-width="420">
            大型任务不切换主题。手动停止、异常退出或调度时间不足时跳过。
          </help-text>
        </template>
        <template #description>
          休息前切换至指定的游戏主界面主题。需要 MAA v6.17.3 或更高版本。
        </template>
        <n-switch v-model:value="maa_restore_theme_enable" aria-label="日常任务结束后恢复主题" />
      </SettingsRow>
      <SettingsRow
        v-if="maa_restore_theme_enable"
        label="目标主题"
        description="请选择账号已解锁的国服主题。留空时不恢复。"
      >
        <n-select
          :value="maa_restore_theme || null"
          :options="maa_theme_options"
          filterable
          clearable
          :consistent-menu-width="false"
          placeholder="请选择要恢复的主题"
          aria-label="目标主题"
          @update:value="maa_restore_theme = $event ?? ''"
        />
      </SettingsRow>
    </SettingsGroup>
  </div>
</template>

<style scoped>
.maa-basic {
  min-width: 0;
}

.maa-touch {
  width: 12rem;
}
</style>
