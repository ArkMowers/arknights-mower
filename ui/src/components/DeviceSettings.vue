<script setup>
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
import { useDialog, useMessage } from 'naive-ui'
import { useConfigStore } from '@/stores/config'
import { deviceConnectionNavigationKey } from '@/composables/deviceConnectionNavigation'
import PerformanceSettings from './PerformanceSettings.vue'
import MumuAdSettings from './MumuAdSettings.vue'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsNote from '@/configuration/kit/SettingsNote.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'
import {
  deviceSettingsState,
  localMumuSettings,
  sameDeviceProfile,
  devicePreflightRequest,
  deviceStartupRequest,
  deviceDetectionDraft,
  savePreflightDevice,
  saveDiscoveredDevice,
  deviceStatusResult,
  editDeviceDraft,
  manualDeviceDraft,
  startPhysicalPreparation,
  editedDevicePatch,
  isImmediateDeviceField
} from '@/utils/deviceSettings'

import { file_dialog, folder_dialog } from '@/utils/dialog'

const props = defineProps({ expanded: { type: Boolean, default: false } })
const pathFields = ['installation_path', 'manager_path', 'config_path', 'adb_path']
const config = useConfigStore()
const axios = inject('axios')
const connectionNavigation = inject(deviceConnectionNavigationKey, null)
const dialog = useDialog()
const message = useMessage()
const base = `${import.meta.env.VITE_HTTP_URL || ''}/device`
const draft = ref({ ...config.device_profile })
const metadata = ref({})
const managerOwned = computed(() => config.manager_owned_device || metadata.value.manager_owned)
const result = ref(null)
const performanceObservation = ref(null)
const busy = ref(false)
const advanced = ref(false)
const showMumuAds = computed(() =>
  localMumuSettings(draft.value, metadata.value.host_platform || config.runtime_platform)
)
const showAdvanced = computed(() => props.expanded || advanced.value)
const manual = ref(false)
const selectedKey = ref(null)
const dirty = ref(false)
const confirmedPackage = ref(null)
const requestError = ref('')
const statusError = ref('')
const preparationNotice = ref('')
const bindingIdentityKeys = [
  'preset_id',
  'installation_path',
  'manager_path',
  'config_path',
  'instance_id',
  'instance_name'
]
const sameBinding = (left, right) =>
  [
    ...bindingIdentityKeys,
    'mumu_created_timestamp',
    'mumu_manual_serial',
    'last_serial',
    'mumu_app_index'
  ].every((key) => (left?.[key] ?? '') === (right?.[key] ?? ''))
const matchingSavedBinding = computed(() => sameBinding(draft.value, config.device_profile))
const state = computed(() =>
  deviceSettingsState({
    profile: draft.value,
    metadata: matchingSavedBinding.value ? metadata.value : { ...metadata.value, error: null },
    result: result.value,
    busy: busy.value,
    advanced: showAdvanced.value,
    manual: manual.value,
    selectedKey: selectedKey.value,
    confirmedPackage: confirmedPackage.value
  })
)
const startupWait = computed({
  get: () => config.simulator.wait_time ?? 30,
  set: (value) => {
    if (state.value.locked || !Number.isInteger(value) || value < 0) return
    config.simulator.wait_time = value
  }
})

async function browsePath(key) {
  if (state.value.locked) return
  try {
    const selected = key === 'installation_path' ? await folder_dialog() : await file_dialog()
    if (selected) {
      edit(key, selected)
    }
  } catch {
    // ignore dialog cancel
  }
}
let timer
let disposed = false
let readingStatus = false
let detectionRevision = 0
let savedHintTimer

const savedHint = ref(false)

watch(
  () => config.device_profile,
  (profile) => {
    if (!dirty.value && !busy.value) {
      if (!sameBinding(draft.value, profile)) {
        detectionRevision += 1
        result.value = null
        manual.value = false
        selectedKey.value = null
        confirmedPackage.value = null
      }
      draft.value = { ...profile }
    }
  },
  { deep: true }
)

watch(
  () =>
    JSON.stringify(
      [
        'preset_id',
        'installation_path',
        'manager_path',
        'config_path',
        'adb_path',
        'instance_id',
        'instance_name',
        'instance_uuid',
        'topology_fingerprint',
        'last_serial',
        'mumu_manual_serial',
        'mumu_app_index',
        'game_package'
      ].map((key) => draft.value[key])
    ),
  () => {
    performanceObservation.value = null
  },
  { flush: 'sync' }
)

function flashSaved() {
  savedHint.value = true
  clearTimeout(savedHintTimer)
  savedHintTimer = setTimeout(() => {
    savedHint.value = false
  }, 2400)
}

function edit(key, value) {
  if (state.value.locked || managerOwned.value) return
  const identityChanged = bindingIdentityKeys.includes(key) && draft.value[key] !== value
  if (key === 'game_package') confirmedPackage.value = value
  else if (
    isImmediateDeviceField(key) &&
    config.device_profile &&
    (!['screenshot_backend', 'touch_backend'].includes(key) ||
      draft.value.preset_id === config.device_profile.preset_id)
  ) {
    // Backend coupling uses the persisted pair. Pending identity edits remain
    // in the draft while this edit and its coupled backend are saved.
    const patch = editedDevicePatch(config.device_profile, key, value)
    draft.value = editDeviceDraft(draft.value, key, value)
    config.device_profile = { ...config.device_profile, ...patch }
    config
      .save_config()
      .then(flashSaved)
      .catch(() => {
        // The store reports the failure; the draft keeps the user's value.
      })
    return
  } else {
    draft.value = editDeviceDraft(draft.value, key, value)
    if (
      [
        'preset_id',
        'installation_path',
        'manager_path',
        'config_path',
        'instance_id',
        'instance_name',
        'last_serial',
        'mumu_app_index',
        'mumu_manual_serial'
      ].includes(key)
    ) {
      confirmedPackage.value = null
    }
  }
  dirty.value = true
  if (identityChanged || key === 'mumu_app_index') {
    result.value = null
    if (draft.value.preset_id === 'windows.mumu12') manual.value = false
  } else if (result.value?.ok) result.value = null
}

function enterManual(preset, showAdvanced = false) {
  if (state.value.locked) return
  const original = { ...draft.value }
  if (preset === 'windows.mumu12' && !draft.value.mumu_created_timestamp && !result.value) {
    requestError.value = '请先测试当前 MuMu 实例，再填写手动连接地址。'
    return
  }
  const observedMumuCreated = result.value?.error?.mumu_created_timestamp || ''
  const apply = () => {
    if (state.value.locked || !sameDeviceProfile(draft.value, original)) {
      requestError.value = '设备设置已变化，请重新确认手动连接。'
      return
    }
    draft.value = manualDeviceDraft(draft.value, preset, observedMumuCreated)
    confirmedPackage.value = null
    dirty.value = true
    manual.value = true
    advanced.value = showAdvanced
    result.value = null
    selectedKey.value = null
    requestError.value = ''
  }
  if (preset !== 'windows.mumu12') return apply()
  dialog.warning({
    title: '确认手动填写 MuMu 地址',
    content:
      'Mower 无法自动确认手动地址是否属于所选实例。地址错误或被其他实例复用时，任务可能操作其他账号；模拟器重启后也请检查端口。管理器未提供或复用创建时间时，无法识别同名实例被替换。启停仍按所选实例执行，手动地址不能使用 MuMu IPC。',
    positiveText: '我已了解',
    negativeText: '取消',
    onPositiveClick: apply
  })
}

const testingBossKey = ref(false)

async function testBossKey() {
  if (!draft.value.simulator_hotkey) return
  testingBossKey.value = true
  try {
    const response = await axios.post(`${base}/boss_key`, {
      hotkey: draft.value.simulator_hotkey
    })
    if (response.data?.ok) {
      message?.success(response.data.message || '已触发模拟器老板键')
    } else {
      message?.warning(response.data?.message || '未能触发模拟器老板键')
    }
  } catch (error) {
    message?.error(error.response?.data?.message || error.message || '触发模拟器老板键失败')
  } finally {
    testingBossKey.value = false
  }
}

async function readStatus() {
  if (disposed || readingStatus) return
  readingStatus = true
  const revision = detectionRevision
  const draftWasProtected = busy.value || dirty.value
  try {
    const response = await axios.get(`${base}/status`)
    if (!disposed) {
      result.value = deviceStatusResult(
        result.value,
        metadata.value.preflight,
        response.data.preflight,
        draftWasProtected || busy.value || dirty.value || revision !== detectionRevision
      )
      metadata.value = response.data
      statusError.value = ''
    }
  } catch (error) {
    if (!disposed)
      statusError.value = error.response?.data?.message || '无法读取设备会话状态，请重试'
  } finally {
    readingStatus = false
  }
}

async function acceptPreflight(data) {
  result.value = data
  if (managerOwned.value) {
    performanceObservation.value = data.observations?.performance || null
    return
  }
  if (data.host_platform) metadata.value.host_platform = data.host_platform
  if (data.preset_id && data.preset_id !== draft.value.preset_id) dirty.value = true
  draft.value = deviceDetectionDraft(draft.value, data)
  if (!data.ok) {
    performanceObservation.value = data.observations?.performance || null
    return
  }
  draft.value = await savePreflightDevice({ config, profile: draft.value, result: data })
  performanceObservation.value = data.observations?.performance || null
  dirty.value = false
  manual.value = false
  advanced.value = false
  confirmedPackage.value = null
}

async function acceptOrStart(data, autoStart) {
  if (
    autoStart &&
    state.value.actions.startBound.visible &&
    ['instance_stopped', 'start_confirmation_required'].includes(data?.error?.code)
  ) {
    const { endpoint, payload } = deviceStartupRequest(
      config.device_profile || {},
      draft.value,
      metadata.value,
      confirmedPackage.value
    )
    const response = await axios.post(`${base}/${endpoint}`, payload)
    await acceptPreflight(response.data)
  } else await acceptPreflight(data)
}

async function preflight(autoStart = false) {
  if (managerOwned.value) {
    const response = await axios.post(`${base}/preflight`, { device: {} })
    await acceptPreflight(response.data)
    return
  }
  const response = await axios.post(`${base}/preflight`, {
    ...devicePreflightRequest(config.device_profile || {}, draft.value, confirmedPackage.value),
    ...(autoStart &&
    state.value.actions.startBound.visible &&
    draft.value.preset_id === 'macos.mumu_pro'
      ? { start_manager: true }
      : {})
  })
  await acceptOrStart(response.data, autoStart)
}

async function bindInstance(key, autoStart = true) {
  const candidate =
    result.value?.kind === 'discovery' && result.value.candidates?.find((item) => item.key === key)
  if (!candidate?.binding) return
  selectedKey.value = key
  dirty.value = true
  draft.value = await saveDiscoveredDevice({
    config,
    profile: draft.value,
    result: result.value,
    key
  })
  dirty.value = false
  flashSaved()
  manual.value = false
  confirmedPackage.value = null
  result.value = null
  await preflight(autoStart)
}

async function detect(
  endpoint = state.value.actions.detect.endpoint,
  key = null,
  autoStart = true
) {
  if (state.value.locked) return
  detectionRevision += 1
  busy.value = true
  performanceObservation.value = null
  requestError.value = ''
  try {
    await config.flush_config_saves()
    if (managerOwned.value) {
      await preflight(false)
      return
    }
    if (key) await bindInstance(key, autoStart)
    else if (endpoint === 'discover') {
      const response = await axios.post(`${base}/discover`, {
        ...devicePreflightRequest(config.device_profile || {}, draft.value),
        ...(autoStart && draft.value.preset_id === 'macos.mumu_pro' ? { start_manager: true } : {})
      })
      result.value = response.data
      selectedKey.value = null
      manual.value = false
      confirmedPackage.value = null
      if (response.data.host_platform) metadata.value.host_platform = response.data.host_platform
      if (response.data.kind === 'preflight') await acceptOrStart(response.data, autoStart)
      else if (response.data.selected_key) await bindInstance(response.data.selected_key, autoStart)
    } else await preflight(autoStart)
  } catch (error) {
    const detail = error.response?.data
    if (detail?.error?.code) result.value = detail
    else requestError.value = detail?.message || error.message || '设备检测失败，请重试'
  } finally {
    busy.value = false
    void readStatus()
  }
}

function selectDetect(key) {
  if (key === 'start') return startBound()
  if (key === 'preflight') return detect('preflight', null, false)
  return detect()
}

async function startBound() {
  if (state.value.locked || !state.value.actions.startBound.visible) return
  detectionRevision += 1
  busy.value = true
  performanceObservation.value = null
  requestError.value = ''
  try {
    await config.flush_config_saves()
    const { endpoint, payload } = deviceStartupRequest(
      config.device_profile || {},
      draft.value,
      metadata.value,
      confirmedPackage.value
    )
    const response = await axios.post(`${base}/${endpoint}`, payload)
    await acceptPreflight(response.data)
  } catch (error) {
    const detail = error.response?.data
    if (detail?.error?.code) result.value = detail
    else {
      requestError.value = detail?.message || error.message || '启动并测试连接失败，请重试'
    }
  } finally {
    busy.value = false
    void readStatus()
  }
}

function prepare() {
  const action = state.value.actions.prepare
  if (!action.visible || action.disabled) return
  const profile = { ...draft.value }
  const packageChoice = confirmedPackage.value
  dialog.warning({
    title: '授权本次临时尺寸覆盖',
    content: `保存并启动实体设备 ${action.serial}。本次运行允许 mower 临时修改该设备的显示尺寸，并验证横屏 1920×1080。结束、取消或失败时恢复原尺寸；离线时保留恢复记录，重连后先恢复。若其他程序修改了尺寸，将停止并提示恢复冲突。此授权不会保存到下次运行。`,
    positiveText: '授权本次并启动',
    negativeText: '取消',
    onPositiveClick: async () => {
      if (
        state.value.locked ||
        !sameDeviceProfile(draft.value, profile) ||
        confirmedPackage.value !== packageChoice
      ) {
        requestError.value = '设备设置已变化，请重新确认本次授权。'
        return
      }
      busy.value = true
      requestError.value = ''
      preparationNotice.value = ''
      try {
        await startPhysicalPreparation({
          axios,
          config,
          profile,
          serial: action.serial,
          confirmedPackage: packageChoice,
          base: import.meta.env.VITE_HTTP_URL || ''
        })
        draft.value = { ...config.device_profile }
        dirty.value = false
        manual.value = false
        confirmedPackage.value = null
        preparationNotice.value = `已发起 ${action.serial} 的本次整备启动，请查看连接状态与运行日志。`
      } catch (error) {
        requestError.value = error.response?.data?.message || error.message || '临时整备启动失败'
      } finally {
        busy.value = false
        void readStatus()
      }
    }
  })
}

function updateStatusPolling() {
  clearInterval(timer)
  if (document.visibilityState === 'hidden' || disposed) return
  void readStatus()
  timer = setInterval(readStatus, 3000)
}

if (connectionNavigation) {
  watch(
    () => state.value.locked,
    (locked) => {
      connectionNavigation.locked.value = locked
    },
    { immediate: true, flush: 'sync' }
  )
  watch(
    connectionNavigation.request,
    (request) => {
      if (!request || !connectionNavigation.consume(request)) return
      if (request.action === 'settings') advanced.value = true
      else if (request.action === 'select') advanced.value = false
      else if (request.action === 'test') void selectDetect('preflight')
    },
    { immediate: true, flush: 'post' }
  )
}

onMounted(() => {
  updateStatusPolling()
  document.addEventListener('visibilitychange', updateStatusPolling)
})
onUnmounted(() => {
  disposed = true
  if (connectionNavigation) connectionNavigation.locked.value = false
  document.removeEventListener('visibilitychange', updateStatusPolling)
  clearInterval(timer)
  clearTimeout(savedHintTimer)
})
</script>

<template>
  <div class="device-settings settings-stack">
    <template v-if="managerOwned">
      <SettingsGroup anchor="target" title="已配置的连接">
        <div class="device-status">
          <div class="device-status-text">
            <div class="device-status-title">
              <span>{{ state.presetTitle }}</span>
              <n-tag :type="state.statusTagType" size="small" round :bordered="false">
                {{ state.statusDisplayLabel }}
              </n-tag>
            </div>
            <div class="device-status-meta">
              <span
                v-if="config.device_profile?.instance_name || config.device_profile?.instance_id"
              >
                实例：{{
                  config.device_profile?.instance_name || config.device_profile?.instance_id
                }}
              </span>
              <span v-if="config.device_profile?.mumu_app_index != null">
                {{
                  config.device_profile.mumu_app_index === 0
                    ? '主应用'
                    : '分身 N' + config.device_profile.mumu_app_index
                }}
              </span>
              <span>{{ config.device_profile?.last_serial || '尚无连接地址' }}</span>
            </div>
          </div>
          <div class="device-status-actions">
            <n-button
              :disabled="busy || state.locked"
              :loading="busy"
              @click="detect('preflight', null, false)"
            >
              测试已配置连接
            </n-button>
          </div>
        </div>
        <SettingsNote v-if="requestError || statusError" type="error">
          {{ requestError || statusError }}
        </SettingsNote>
        <SettingsNote v-if="result?.error" type="warning">{{ result.error.message }}</SettingsNote>
      </SettingsGroup>
      <SettingsGroup anchor="performance" title="设备性能">
        <PerformanceSettings :observation="performanceObservation" :test-enabled="!state.locked" />
      </SettingsGroup>
    </template>

    <template v-else>
      <SettingsGroup
        anchor="target"
        title="模拟器与设备"
        description="检测并绑定 Mower 要操作的模拟器实例或设备。"
      >
        <div class="device-status">
          <div class="device-status-text">
            <div class="device-status-title">
              <span>{{ state.presetTitle || '尚未绑定设备' }}</span>
              <n-tag :type="state.statusTagType" size="small" round :bordered="false">
                {{ state.statusDisplayLabel }}
              </n-tag>
              <help-text>{{ state.connectionHelp }}</help-text>
            </div>
            <div class="device-status-meta">
              <span
                v-if="
                  (draft.instance_name || draft.instance_id) &&
                  (draft.preset_id !== 'macos.mumu_pro' || draft.topology_fingerprint)
                "
              >
                实例：{{ draft.instance_name || draft.instance_id }}
              </span>
              <span v-if="draft.last_serial">ADB 地址：{{ draft.last_serial }}</span>
              <span>{{ state.hostLabel }}</span>
              <span v-if="dirty" class="device-status-dirty">已修改，测试连接后保存</span>
              <span v-else-if="savedHint" class="device-status-saved">设置已保存</span>
            </div>
            <div v-if="state.compatibilityLabel || state.discoveryLabel" class="device-status-meta">
              <span v-if="state.compatibilityLabel">兼容层级：{{ state.compatibilityLabel }}</span>
              <span v-if="state.discoveryLabel">发现能力：{{ state.discoveryLabel }}</span>
            </div>
            <p v-if="state.compatibilityNote" class="device-status-note">
              {{ state.compatibilityNote }}
            </p>
          </div>
          <div class="device-status-actions">
            <drop-down
              v-if="state.actions.detect.options.length > 1"
              :select="selectDetect"
              :options="state.actions.detect.options"
              type="primary"
            >
              <n-button
                type="primary"
                :loading="busy"
                :disabled="state.actions.detect.disabled"
                @click="detect()"
              >
                {{ state.actions.detect.label }}
              </n-button>
            </drop-down>
            <n-button
              v-else
              type="primary"
              :loading="busy"
              :disabled="state.actions.detect.disabled"
              @click="detect()"
            >
              {{ state.actions.detect.label }}
            </n-button>
            <n-button
              v-if="state.actions.discover.visible && state.actions.detect.endpoint !== 'discover'"
              :disabled="state.actions.discover.disabled"
              @click="detect('discover')"
            >
              {{ state.actions.discover.label }}
            </n-button>
            <n-button v-if="!expanded" quaternary @click="advanced = !advanced">
              {{ advanced ? '收起高级设置' : '高级设置' }}
            </n-button>
          </div>
        </div>

        <SettingsNote v-if="state.bindingHelp">{{ state.bindingHelp }}</SettingsNote>
        <SettingsNote v-if="metadata.active" type="managed">
          设备会话运行中，目标与后端设置已锁定。其他设置仍可保存。
        </SettingsNote>
        <SettingsNote v-if="state.message" type="warning">
          <span class="device-multiline">{{ state.message }}</span>
        </SettingsNote>
        <SettingsNote v-if="state.manualMumuWarning" type="warning">
          {{ state.manualMumuWarning }}
        </SettingsNote>
        <SettingsNote v-if="state.screenshotAlternativeMessage">
          {{ state.screenshotAlternativeMessage }}
        </SettingsNote>
        <SettingsNote v-if="state.touchAlternativeMessage">
          {{ state.touchAlternativeMessage }}
        </SettingsNote>
        <SettingsNote v-if="state.actions.manualFallback.visible" type="info">
          自动检测没有找到可用的目标时，可以手动填写连接地址。
          <template #action>
            <n-button
              size="small"
              :disabled="state.actions.manualFallback.disabled"
              @click="enterManual(state.actions.manualFallback.preset, true)"
            >
              {{ state.actions.manualFallback.label }}
            </n-button>
          </template>
        </SettingsNote>
        <SettingsNote v-if="state.guidance">{{ state.guidance }}</SettingsNote>
        <SettingsNote v-if="state.actions.prepare.visible">
          默认只检查显示尺寸。临时整备只授权本次运行，结束时确认尺寸仍为 mower 写入值后还原。
          请先将设备手动切到横屏；mower 不修改旋转、密度或导航栏。
          <template #action>
            <n-button size="small" :disabled="state.actions.prepare.disabled" @click="prepare">
              {{ state.actions.prepare.label }}
            </n-button>
          </template>
        </SettingsNote>
        <SettingsNote v-if="state.preparationMessage" type="warning">
          {{ state.preparationMessage }}
        </SettingsNote>
        <SettingsNote v-if="preparationNotice" type="success">
          <span role="status">{{ preparationNotice }}</span>
        </SettingsNote>
        <SettingsNote v-if="manual">
          当前截图：{{ draft.screenshot_backend }}；触控：{{
            draft.touch_backend
          }}。可在下方“截图与触控”修改。
        </SettingsNote>
        <SettingsNote v-if="requestError" type="error">{{ requestError }}</SettingsNote>
        <SettingsNote v-if="statusError" type="error">{{ statusError }}</SettingsNote>

        <SettingsRow
          v-if="state.instances?.options.length"
          label="选择实例"
          description="从当前主机上检测到的模拟器中，选择要绑定的实例。"
        >
          <n-select
            :value="state.instances.value"
            :options="state.instances.options"
            :disabled="state.instances.disabled"
            :consistent-menu-width="false"
            placeholder="请选择要绑定的模拟器实例"
            aria-label="选择实例"
            @update:value="(key) => detect('preflight', key)"
          />
        </SettingsRow>
        <template v-if="state.showMumuApp">
          <SettingsRow
            label="指定 MuMu 应用分身"
            description="先在 MuMu 开启后台保活并重启实例，再将截图与触控设为 MuMu IPC。测试连接成功后保存。"
          >
            <n-switch
              aria-label="指定 MuMu 应用分身"
              :value="draft.mumu_app_index != null"
              :disabled="state.locked || draft.screenshot_backend !== 'mumu_ipc'"
              @update:value="(enabled) => edit('mumu_app_index', enabled ? 1 : null)"
            />
          </SettingsRow>
          <SettingsRow
            v-if="draft.mumu_app_index != null"
            label="应用编号"
            description="0 代表主应用，1 对应 N1，2 对应 N2，依此类推。"
          >
            <n-input-number
              aria-label="应用编号"
              :value="draft.mumu_app_index"
              :min="0"
              :max="2147483638"
              :precision="0"
              :disabled="state.locked"
              @update:value="(value) => value != null && edit('mumu_app_index', value)"
            />
          </SettingsRow>
          <SettingsNote v-if="draft.mumu_app_index != null">
            指定应用后，Mower 按编号启动和退出游戏，空闲时不会返回桌面或关闭模拟器。请关闭 MAA
            任务。更换截图或触控方式前，请先关闭指定分身并测试连接。
            <br />预检只检查游戏安装、后台保活和实例画面。主应用和分身均在运行时检查独立显示屏。
          </SettingsNote>
        </template>
        <SettingsRow v-for="field in state.fields" :key="field.key" :description="field.source">
          <template #label>
            {{ field.label }}
            <help-text v-if="field.help">{{ field.help }}</help-text>
          </template>
          <n-select
            v-if="field.kind === 'select'"
            :value="field.value || null"
            :options="field.options"
            :disabled="field.disabled"
            :tag="field.tag"
            :filterable="field.tag"
            :consistent-menu-width="false"
            :placeholder="field.placeholder || '请选择明确目标'"
            :aria-label="field.label"
            @update:value="(value) => edit(field.key, value)"
          />
          <n-input-group v-else-if="pathFields.includes(field.key)">
            <n-input
              :value="field.value"
              :disabled="field.disabled"
              :placeholder="field.placeholder"
              :aria-label="field.label"
              @update:value="(value) => edit(field.key, value)"
            />
            <n-button
              :disabled="field.disabled"
              :aria-label="`选择${field.label}`"
              @click="browsePath(field.key)"
              >选择</n-button
            >
          </n-input-group>
          <n-input
            v-else
            :value="field.value"
            :disabled="field.disabled"
            :placeholder="field.placeholder"
            :aria-label="field.label"
            @update:value="(value) => edit(field.key, value)"
          />
        </SettingsRow>
      </SettingsGroup>

      <!-- 截图与触控后端不决定操作哪台设备，修改后立即保存，不放在高级设置中。 -->
      <SettingsGroup
        v-if="state.connectionVisible"
        anchor="capture"
        title="截图与触控"
        description="Mower 读取画面和点击屏幕的方式。画面异常或点击不准时再更换。"
      >
        <SettingsRow
          v-for="field in state.connectionFields"
          :key="field.key"
          :description="field.source"
        >
          <template #label>
            {{ field.label }}
            <help-text v-if="field.help">{{ field.help }}</help-text>
          </template>
          <n-select
            :value="field.value || null"
            :options="field.options"
            :disabled="
              field.disabled ||
              draft.mumu_app_index != null ||
              (config.device_profile?.mumu_app_index != null &&
                config.device_profile.preset_id === draft.preset_id)
            "
            :consistent-menu-width="false"
            :placeholder="field.placeholder || '请选择'"
            :aria-label="field.label"
            @update:value="(value) => edit(field.key, value)"
          />
        </SettingsRow>
        <SettingsRow
          v-if="draft.screenshot_backend === 'droidcast'"
          label="旋转截图"
          description="部分模拟器的横屏画面会上下颠倒，开启后自动纠正。"
        >
          <n-switch
            v-model:value="config.droidcast.rotate"
            :disabled="state.locked"
            aria-label="旋转截图"
          />
        </SettingsRow>
        <SettingsRow
          v-if="draft.screenshot_backend === 'custom'"
          label="截图命令"
          description="向标准输出打印图像原始数据的命令。"
          stacked
        >
          <n-input
            v-model:value="config.custom_screenshot.command"
            type="textarea"
            :disabled="state.locked"
            :autosize="{ minRows: 2 }"
            :input-props="{ 'aria-label': '截图命令', spellcheck: false }"
          />
        </SettingsRow>
      </SettingsGroup>

      <SettingsGroup v-if="draft.mumu_app_index != null" anchor="launch" title="启动游戏">
        <SettingsNote
          >指定应用后，Mower 通过 ADB 启动所选应用。点击启动和自定义启动命令暂不生效。</SettingsNote
        >
      </SettingsGroup>
      <slot v-else name="launch" />
      <MumuAdSettings v-if="showMumuAds" :disabled="state.locked || !metadata.host_platform" />

      <SettingsGroup anchor="performance" title="设备性能">
        <PerformanceSettings
          :observation="performanceObservation"
          :disabled="busy"
          :test-enabled="!dirty && !state.locked"
        />
      </SettingsGroup>

      <SettingsGroup
        v-if="showAdvanced"
        anchor="recovery"
        title="超时与重连"
        description="连接或掉线恢复时最多等多久、重试几次，用完后停止等待并报告问题。通常保持默认。"
      >
        <SettingsRow
          v-if="draft.preset_id !== 'manual.physical'"
          label="启动保护时间"
          description="模拟器启动后等待它就绪的时间，期间不会再次重启模拟器；提前就绪会立即继续。"
        >
          <n-input-number
            v-model:value="startupWait"
            :min="0"
            :precision="0"
            :disabled="state.locked"
            :input-props="{ 'aria-label': '启动保护时间' }"
          >
            <template #suffix>秒</template>
          </n-input-number>
        </SettingsRow>
        <SettingsRow
          label="连接超时"
          description="一次连接或掉线恢复（含启动模拟器、建立连接和重试）最多等待的总时间。"
        >
          <n-input-number
            :value="draft.recovery_timeout ?? 180"
            :min="10"
            :max="600"
            :step="10"
            :disabled="state.locked"
            :input-props="{ 'aria-label': '连接超时' }"
            @update:value="(v) => edit('recovery_timeout', v)"
          >
            <template #suffix>秒</template>
          </n-input-number>
        </SettingsRow>
        <SettingsRow label="最大重试次数" description="ADB 断连或设备异常时最多重试几轮。">
          <n-input-number
            :value="draft.recovery_attempts ?? 3"
            :min="1"
            :max="10"
            :disabled="state.locked"
            :input-props="{ 'aria-label': '最大重试次数' }"
            @update:value="(v) => edit('recovery_attempts', v)"
          >
            <template #suffix>次</template>
          </n-input-number>
        </SettingsRow>
        <SettingsRow label="重试间隔" description="每次发送重连指令后，等待设备重新响应的时间。">
          <n-input-number
            :value="draft.recovery_local_wait ?? 10"
            :min="1"
            :max="60"
            :disabled="state.locked"
            :input-props="{ 'aria-label': '重试间隔' }"
            @update:value="(v) => edit('recovery_local_wait', v)"
          >
            <template #suffix>秒</template>
          </n-input-number>
        </SettingsRow>
        <SettingsRow
          label="关停上限"
          description="完整重启模拟器时，等待它和多开实例完全退出的最长时间；超时则取消这次重启。"
        >
          <n-input-number
            :value="draft.recovery_shutdown_wait ?? 30"
            :min="5"
            :max="120"
            :step="5"
            :disabled="state.locked"
            :input-props="{ 'aria-label': '关停上限' }"
            @update:value="(v) => edit('recovery_shutdown_wait', v)"
          >
            <template #suffix>秒</template>
          </n-input-number>
        </SettingsRow>
        <SettingsRow
          label="状态检测超时"
          description="查询多开实例是否在运行时单次最多等待的时间。多开较多或模拟器卡顿导致误报时调大。"
        >
          <n-input-number
            :value="draft.manager_query_timeout ?? 10"
            :min="1"
            :max="30"
            :step="0.5"
            :disabled="state.locked"
            :input-props="{ 'aria-label': '状态检测超时' }"
            @update:value="(v) => edit('manager_query_timeout', v)"
          >
            <template #suffix>秒</template>
          </n-input-number>
        </SettingsRow>
        <SettingsRow
          label="模拟器老板键"
          description="启动模拟器后自动按下这个快捷键来隐藏窗口。请先在模拟器中设置相同的老板键，组合键用“+”连接；留空则不使用。"
        >
          <n-input
            :value="draft.simulator_hotkey ?? ''"
            placeholder="例如 alt+q"
            :disabled="state.locked"
            :input-props="{ 'aria-label': '模拟器老板键', spellcheck: false }"
            class="device-hotkey"
            @update:value="(v) => edit('simulator_hotkey', v)"
          />
          <n-button
            :disabled="state.locked || !draft.simulator_hotkey"
            :loading="testingBossKey"
            @click="testBossKey"
          >
            测试
          </n-button>
        </SettingsRow>
        <SettingsRow
          label="老板键延迟"
          description="模拟器启动后等待多久再按老板键。电脑较快可设 1~2 秒；按键没有生效时调大。"
        >
          <n-input-number
            :value="draft.simulator_hotkey_delay ?? 3"
            :min="0.5"
            :max="30"
            :step="0.5"
            :disabled="state.locked"
            :input-props="{ 'aria-label': '老板键延迟' }"
            @update:value="(v) => edit('simulator_hotkey_delay', v)"
          >
            <template #suffix>秒</template>
          </n-input-number>
        </SettingsRow>
      </SettingsGroup>
    </template>
  </div>
</template>

<style scoped>
.device-settings {
  min-width: 0;
}

.device-status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px 20px;
  padding: 16px var(--settings-row-inline);
}

.device-status-text {
  flex: 1 1 260px;
  min-width: 0;
}

.device-status-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  font-size: 16px;
  font-weight: 600;
  line-height: 24px;
}

.device-status-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 14px;
  margin-top: 4px;
  color: var(--mower-text-muted);
  font-size: 12.5px;
  line-height: 1.6;
  font-variant-numeric: tabular-nums;
}

.device-status-dirty {
  color: var(--mower-warning);
}

.device-status-saved {
  color: var(--mower-success);
}

.device-status-note {
  margin: 6px 0 0;
  color: var(--mower-text-muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.device-status-actions {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.device-multiline {
  white-space: pre-line;
}

.device-hotkey {
  width: 12rem;
}
</style>
