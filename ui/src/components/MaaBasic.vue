<script setup>
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
const axios = inject('axios')

import { useConfigStore } from '@/stores/config'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsNote from '@/configuration/kit/SettingsNote.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'
const store = useConfigStore()

import { storeToRefs } from 'pinia'
const managerOwned = computed(() => manager_owned_device.value === true)
const {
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
    maa_msg.value = data.message || '测试失败，请检查MAA日志！'
  } catch (error) {
    maa_msg.value = `测试失败：${error.message}`
  } finally {
    maa_testing.value = false
  }
}

const maa_conn_presets = ref([])

async function get_maa_conn_presets() {
  if (managerOwned.value || disposed) return
  try {
    const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/maa-conn-preset`)
    if (managerOwned.value || disposed) return
    if (Array.isArray(response.data)) {
      maa_conn_presets.value = response.data.map((x) => ({ label: x, value: x }))
    } else {
      maa_conn_presets.value = []
      maa_msg.value = response.data.message || '读取 MAA 连接配置失败'
    }
  } catch (error) {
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
          description="@app/MAA 表示 Mower 全局数据目录中的 MAA，所有实例共用，更新 Mower 时保留；也可以选择自己安装的 MAA。"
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
          label="连接配置"
          description="MAA 连接模拟器时使用的预设，通常选择与模拟器同名的一项。"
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
          label="触控模式"
          description="MAA 点击屏幕的方式。maatouch 最常用；点击没有反应时再换其他方式。"
        >
          <n-select
            v-model:value="maa_touch_option"
            :options="maa_touch_options"
            :consistent-menu-width="false"
            aria-label="触控模式"
            class="maa-touch"
          />
        </SettingsRow>
        <SettingsRow label="检查连接" description="用当前设置启动一次 MAA，确认它能连上模拟器。">
          <n-button :loading="maa_testing" :disabled="maa_testing" @click="test_maa">
            测试连接
          </n-button>
          <template v-if="maa_msg" #extra>
            <p class="settings-output" role="status">{{ maa_msg }}</p>
          </template>
        </SettingsRow>
      </template>
    </SettingsGroup>

    <SettingsGroup anchor="maa-theme" title="日常结束后">
      <SettingsRow>
        <template #label>
          日常任务结束后恢复主题
          <help-text label="恢复主题说明" :max-width="420">
            大型任务结束后不切换主题；手动停止、异常退出或调度时间不足时跳过。
          </help-text>
        </template>
        <template #description>
          本轮 MAA 日常任务结束后、休息前，把游戏主界面切换回指定的主题。需要 MAA v6.17.3
          或更高版本。
        </template>
        <n-switch v-model:value="maa_restore_theme_enable" aria-label="日常任务结束后恢复主题" />
      </SettingsRow>
      <SettingsRow
        v-if="maa_restore_theme_enable"
        label="目标主题"
        description="列表包含国服游戏主题，请选择账号已解锁的主题；清空后不恢复。"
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
