<script setup>
import { computed, h, inject, onUnmounted, ref } from 'vue'
import { useDialog } from 'naive-ui'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsNote from '@/configuration/kit/SettingsNote.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'
import SettingsChoice from './SettingsChoice.vue'

const props = defineProps({
  disabled: Boolean,
  operate: Function,
  description: { type: String, default: '更改前请停止 Mower 任务。' }
})
const axios = inject('axios', null)
const dialog = useDialog()
const status = ref(null)
const pending = ref('')
const error = ref('')
const locked = computed(() => props.disabled || !!pending.value)
let disposed = false
onUnmounted(() => {
  disposed = true
})

const items = [
  {
    key: 'startup',
    title: '隐藏开屏图',
    description: '启动 MuMu 时不显示广告和活动图片。',
    apply: 'Mower 会备份开屏图片。当前 Windows 账户下的所有 MuMu 实例都将隐藏开屏图。',
    restoreTitle: '恢复开屏图',
    recovery: '恢复开屏目录',
    restore: '恢复备份的开屏图片。当前账户下的所有 MuMu 实例共用这些图片。'
  },
  {
    key: 'messages',
    title: '限制消息推送',
    domains: ['mumu.nie.netease.com', 'g.fp.ps.netease.com'],
    description: '减少 MuMu 消息中心的通知气泡，可能影响在线安装和更新。',
    apply: '限制 MuMu 接收新消息可能导致在线安装和更新失败，也可能影响其他网易软件。',
    restoreTitle: '恢复消息推送',
    restore: '移除 Mower 为限制消息推送添加的域名映射，保留数据上报设置。'
  },
  {
    key: 'telemetry',
    title: '限制数据上报',
    domains: ['report.mumu.nie.netease.com', 'shence-api.mumu.163.com', 'sentry.netease.com'],
    description: '拦截部分使用统计和错误报告，可能影响其他网易软件。',
    apply: '其他网易软件也可能无法发送错误报告。MuMu 仍可通过其他域名上报数据。',
    restoreTitle: '恢复数据上报',
    restore: '移除 Mower 为限制数据上报添加的域名映射，保留消息推送设置。'
  },
  {
    key: 'updates',
    title: '限制 MuMu 更新',
    description: '阻止更新器联网，手动检查更新也会受影响。',
    apply:
      'Windows 防火墙将阻止 MuMuNxUpdater.exe 联网。共用此安装目录的所有用户都将无法通过更新器手动检查更新或获取安全修复。需要管理员授权。',
    restoreTitle: '移除更新限制',
    recovery: '移除规则',
    restore: '仅移除 Mower 为 MuMuNxUpdater.exe 添加的防火墙规则。需要管理员授权。'
  }
]

const channels = [
  { label: '明日方舟', value: 'yxmrfz2', action: 'apply_channel_arknights' },
  { label: '阴阳师', value: 'yx-yys', action: 'apply_channel_onmyoji' }
]
const channel = computed(() => status.value?.channel)
function channelName(code) {
  if (code === 'gw-win') return '官网渠道'
  return channels.find((option) => option.value === code)?.label || code
}
const channelOptions = computed(() => {
  const { current, original, state } = channel.value
  const installed = { label: channelName(current), value: current }
  if (state === 'applied') {
    return [installed, { label: `恢复原渠道（${channelName(original)}）`, value: original }]
  }
  return [installed, ...channels.filter((option) => option.value !== current)]
})

async function requestLocal(action) {
  const { data } = await axios.post(`${import.meta.env.VITE_HTTP_URL || ''}/admin/mumu-ads`, {
    action
  })
  return data
}

async function run(action) {
  if (disposed || pending.value || (props.disabled && action !== 'status')) return
  pending.value = action
  error.value = ''
  try {
    status.value = await (props.operate || requestLocal)(action)
  } catch (e) {
    status.value = null
    error.value =
      e.response?.data?.message ||
      (props.operate && e.message) ||
      '无法确认操作结果，请在本机重新检测。'
  } finally {
    pending.value = ''
  }
}

function ask(action, title, detail, positiveText, domains) {
  if (locked.value || disposed) return
  const summary =
    domains || action.endsWith('_startup') ? '请先退出所有 MuMu 实例。' + detail : detail
  dialog.warning({
    title,
    content: domains
      ? () =>
          h('div', [
            summary,
            h(
              'ul',
              { style: { paddingLeft: '1.4em', overflowWrap: 'anywhere' } },
              domains.map((domain) => h('li', domain))
            ),
            'Mower 将通过 PowerShell 修改系统 hosts 文件。更改需要管理员授权，对整台电脑生效。'
          ])
      : summary,
    positiveText,
    negativeText: '取消',
    onPositiveClick: () => run(action)
  })
}

function confirm(item) {
  const state = status.value?.[item.key]?.state
  if (!['available', 'applied', 'interrupted'].includes(state)) return
  const enable = state === 'available'
  const verb = enable ? 'apply' : 'restore'
  const detail = item.domains && enable ? item.apply + '以下域名将指向本机。' : item[verb]
  ask(
    verb + '_' + item.key,
    enable ? item.title : item.restoreTitle,
    detail,
    enable ? '开启' : '恢复',
    item.domains
  )
}

function selectChannel(value) {
  const entry = channel.value
  if (!entry || entry.state === 'blocked') return
  if (entry.original && value === entry.original) {
    ask(
      'restore_channel',
      '恢复模拟器渠道',
      `共用此安装目录的所有 MuMu 实例将在下次启动时恢复原渠道 ${entry.original}。`,
      '恢复'
    )
    return
  }
  const target = channels.find((option) => option.value === value)
  if (!target || entry.state !== 'available' || value === entry.current) return
  ask(
    target.action,
    '更改模拟器渠道',
    `共用此安装目录的所有 MuMu 实例将在下次启动时切换到${target.label}渠道（${target.value}）。Mower 会记录原渠道 ${entry.current}，方便恢复。`,
    '更改'
  )
}
</script>

<template>
  <SettingsGroup
    anchor="mumu-ads"
    class="mumu-ads"
    title="MuMu 广告设置"
    :description="status ? description : undefined"
  >
    <template v-if="status" #actions>
      <n-button
        secondary
        size="small"
        :loading="pending === 'status'"
        :disabled="!!pending"
        @click="run('status')"
      >
        重新检测
      </n-button>
    </template>
    <SettingsRow
      v-if="!status"
      label="本机设置"
      description="查看开屏图、消息推送、数据上报、更新和模拟器渠道的当前设置。"
    >
      <n-button
        secondary
        :loading="pending === 'status'"
        :disabled="!!pending"
        @click="run('status')"
      >
        检测状态
      </n-button>
    </SettingsRow>
    <template v-else>
      <SettingsRow
        v-for="item in items"
        :key="item.key"
        :label="item.title"
        :description="
          status[item.key]?.reason ||
          (status[item.key]?.state === 'interrupted'
            ? '上次操作中断，请先恢复开屏目录。'
            : item.description)
        "
      >
        <n-button
          v-if="status[item.key]?.state === 'interrupted'"
          :disabled="locked"
          @click="confirm(item)"
        >
          {{ item.recovery }}
        </n-button>
        <n-switch
          v-else-if="['available', 'applied'].includes(status[item.key]?.state)"
          :aria-label="item.title"
          :value="status[item.key].state === 'applied'"
          :loading="pending.endsWith('_' + item.key)"
          :disabled="locked"
          @update:value="confirm(item)"
        />
        <span v-else class="unavailable">不可用</span>
      </SettingsRow>
      <SettingsRow label="模拟器渠道">
        <template #description>
          <template v-if="channel?.reason">{{ channel.reason }}</template>
          <template v-else-if="channel?.state === 'interrupted'"
            >当前已是原渠道。点击恢复可清除切换记录。</template
          >
          <template v-else-if="channel?.state === 'applied'"
            >如需改用其他渠道，请先恢复原渠道。</template
          >
          <template v-else>切换渠道可减少桌面推荐，搜索栏仍会显示。不会安装游戏专版。</template>
        </template>
        <template #default="{ descriptionId }">
          <SettingsChoice
            v-if="['available', 'applied'].includes(channel?.state)"
            :value="channel.current"
            :options="channelOptions"
            :description-id="descriptionId"
            label="模拟器渠道"
            :disabled="locked"
            :busy="pending.includes('_channel')"
            @update:value="selectChannel"
          />
          <n-button
            v-else-if="channel?.state === 'interrupted'"
            :disabled="locked"
            @click="selectChannel(channel.original)"
          >
            恢复原渠道
          </n-button>
          <span v-else class="unavailable">不可用</span>
        </template>
      </SettingsRow>
    </template>
    <SettingsNote v-if="error" type="error">{{ error }}</SettingsNote>
  </SettingsGroup>
</template>

<style scoped>
.mumu-ads :deep(.settings-group-heading) {
  flex-basis: 11rem;
}

.unavailable {
  color: var(--mower-text-muted);
  font-size: 13px;
}
</style>
