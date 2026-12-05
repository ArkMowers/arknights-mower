<script setup>
import { inject, ref, computed } from 'vue'
import { copyMowerTestText } from '../utils/copyMowerTestText'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'
const axios = inject('axios')

import { useConfigStore } from '@/stores/config'
const store = useConfigStore()

import { storeToRefs } from 'pinia'
const { skland_info } = storeToRefs(store)

// 设置 → 账号与服务中的森空岛账号；森空岛签到和仓库物品混合读取在任务里直接显示同一组。
// 只有设置页传入定位点（anchor），任务页中的两份不写 id，一页中不会出现两个相同的 id。
defineProps({ anchor: { type: String, default: '' } })

function add_account() {
  return {
    arknights_isCheck: true,
    endfield_isCheck: true,
    account: '',
    password: '',
    sign_in_official: true,
    sign_in_bilibili: true,
    sign_in_endfield_official: true,
    sign_in_endfield_bilibili: true,
    cultivate_select: true
  }
}

const maa_msg = ref('')
const copying = ref(false)
const copy_status = ref('')
const testing = ref(false)

async function test_maa() {
  testing.value = true
  copy_status.value = ''
  maa_msg.value = '正在测试……'
  try {
    const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/check-skland`)
    maa_msg.value = Array.isArray(response.data)
      ? response.data.join('\n')
      : String(response.data ?? '')
  } catch (error) {
    maa_msg.value = `测试失败：${error.response?.data?.message || error.message || String(error)}`
  } finally {
    testing.value = false
  }
}

async function copy_result() {
  if (!maa_msg.value) return
  copying.value = true
  try {
    copy_status.value = (await copyMowerTestText(maa_msg.value))
      ? '已复制'
      : '复制失败，请手动选择文字'
  } catch {
    copy_status.value = '复制失败，请手动选择文字'
  } finally {
    copying.value = false
  }
}

const enable_test = computed(() => {
  return skland_info.value.some((item) => {
    return item.account?.trim() && item.password?.trim()
  })
})
</script>

<template>
  <SettingsGroup
    :anchor="anchor || undefined"
    title="森空岛账号"
    description="森空岛签到、仓库物品混合读取和公开招募的干员缓存会用到这些账号。"
  >
    <div class="settings-block skland-accounts">
      <n-dynamic-input v-model:value="skland_info" :on-create="add_account" show-sort-button>
        <template #create-button-default>添加森空岛账号</template>
        <template #default="{ value }">
          <div class="skland-account">
            <n-input
              v-model:value="value.account"
              placeholder="手机号"
              :input-props="{ 'aria-label': '森空岛账号', autocomplete: 'off' }"
            />
            <n-input
              v-model:value="value.password"
              type="password"
              show-password-on="click"
              placeholder="密码"
              :input-props="{ 'aria-label': '森空岛密码', autocomplete: 'new-password' }"
            />
          </div>
        </template>
      </n-dynamic-input>
    </div>
    <SettingsRow label="测试账号" description="逐个登录森空岛，确认账号和密码可用。">
      <n-button :disabled="!enable_test || testing" :loading="testing" @click="test_maa">
        测试账号
      </n-button>
      <n-button :disabled="!maa_msg || testing || copying" @click="copy_result">复制结果</n-button>
      <span class="settings-status" aria-live="polite">{{ copy_status }}</span>
      <template v-if="maa_msg" #extra>
        <p class="settings-output skland-test-result">{{ maa_msg }}</p>
      </template>
    </SettingsRow>
    <template #footer>
      连接失败时，可以依次尝试：同步系统时间，检查账号密码，关闭代理软件或设置分流规则，登录森空岛
      App 查看是否需要人机验证。
    </template>
  </SettingsGroup>
</template>

<style scoped>
.skland-account {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 8px;
  width: 100%;
}

.skland-accounts :deep(.n-dynamic-input-item + .n-dynamic-input-item) {
  margin-top: 8px;
}

.skland-test-result {
  max-height: 230px;
  overflow: auto;
}

@container settings-group (max-width: 480px) {
  .skland-account {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
