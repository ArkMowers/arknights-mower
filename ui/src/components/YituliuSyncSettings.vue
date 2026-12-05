<script setup>
import { inject, onMounted, ref } from 'vue'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'

const axios = inject('axios')
const token = ref('')
const status = ref({ configured: false })
const busy = ref(false)
const feedback = ref('')
const failed = ref(false)
const base = import.meta.env.VITE_HTTP_URL

async function loadStatus() {
  try {
    status.value = (await axios.get(`${base}/growth-sync-token`)).data
  } catch {
    failed.value = true
    feedback.value = '一图流同步设置读取失败，请刷新后重试'
  }
}

async function act(action) {
  if (busy.value) return
  busy.value = true
  failed.value = false
  feedback.value = ''
  try {
    if (action === 'save') {
      status.value = (
        await axios.put(`${base}/growth-sync-token`, { token: token.value.trim() })
      ).data
      token.value = ''
      feedback.value = '一图流令牌已保存，下次森空岛刷新成功后自动同步'
    } else if (action === 'clear') {
      status.value = (await axios.delete(`${base}/growth-sync-token`)).data
      token.value = ''
      feedback.value = '已清除本地令牌，自动同步已停止'
    } else if (action === 'sync') {
      feedback.value = '正在同步森空岛并更新一图流…'
      const { data } = await axios.post(`${base}/growth-sync`, { confirmed: true })
      if (!data.success) throw new Error('同步结果未确认')
      status.value = {
        ...status.value,
        last_synced_at: data.synced_at,
        last_synced_count: data.count,
        last_sync_error: null,
        last_attempt_at: data.synced_at
      }
      feedback.value = data.message
    }
  } catch (error) {
    failed.value = true
    feedback.value = error.response?.data?.message || '操作未成功，请检查本地连接或一图流令牌'
  } finally {
    busy.value = false
  }
}

onMounted(loadStatus)
</script>

<template>
  <SettingsGroup
    anchor="yituliu"
    title="一图流干员同步"
    description="把干员练度同步到一图流，方便在一图流规划养成。仓库和登录凭据不会上传。"
  >
    <SettingsRow label="同步状态">
      <template #description>
        <template v-if="status.last_synced_at">
          最近同步：{{ new Date(status.last_synced_at * 1000).toLocaleString() }} ·
          {{ status.last_synced_count }} 名干员
        </template>
        <template v-else-if="status.configured">保存令牌后，森空岛刷新成功时自动同步。</template>
        <template v-else>填入一图流令牌后开启自动同步。</template>
      </template>
      <n-tag :bordered="false" round :type="status.configured ? 'success' : 'default'">
        {{ status.configured ? '自动同步已开启' : '未配置' }}
      </n-tag>
    </SettingsRow>
    <SettingsRow label="干员只写 PAT" stacked>
      <template #description>
        在一图流个人中心的“第三方 API PAT”中选择“生成干员只写
        PAT”，将令牌粘贴到下方。无前缀的旧令牌仍使用 OAuth 接口。
        <a
          class="settings-link"
          href="https://ark.yituliu.cn/account/home"
          target="_blank"
          rel="noopener noreferrer"
          >打开一图流个人中心</a
        >
      </template>
      <n-input
        v-model:value="token"
        type="password"
        show-password-on="click"
        :disabled="busy"
        :placeholder="status.configured ? '已保存，输入新令牌可替换' : '粘贴一图流干员只写 PAT'"
        :input-props="{ 'aria-label': '一图流干员只写 PAT', autocomplete: 'new-password' }"
      />
      <n-button :disabled="busy || !token.trim()" @click="act('save')">保存令牌</n-button>
      <n-button :disabled="busy || !status.configured" @click="act('clear')">
        清除本地令牌
      </n-button>
    </SettingsRow>
    <SettingsRow
      label="立即同步"
      description="先刷新森空岛，再上传游戏 UID 和干员练度；内容没有变化时跳过上传。"
    >
      <n-button
        type="primary"
        :disabled="busy || !status.configured || !!token.trim()"
        :loading="busy"
        @click="act('sync')"
      >
        立即同步
      </n-button>
      <template v-if="feedback || status.last_sync_error" #extra>
        <p
          v-if="status.last_sync_error && !feedback"
          class="settings-output settings-output--error"
        >
          最近一次同步未完成：{{ status.last_sync_error }}
        </p>
        <p
          v-if="feedback"
          class="settings-output"
          :class="{ 'settings-output--error': failed }"
          aria-live="polite"
        >
          {{ feedback }}
        </p>
      </template>
    </SettingsRow>
  </SettingsGroup>
</template>
