<script setup>
import { tipProps } from '@/utils/hoverTips'
import { computed, inject, ref } from 'vue'
import { storeToRefs } from 'pinia'
import SKLand from '@/components/SKLand.vue'
import { useConfigStore } from '@/stores/config'
import {
  hasSklandCredentials,
  sklandGames as games,
  sklandServerSelected as serverSelected
} from '../taskState'

// 森空岛签到：账号列表与设置中的是同一组，在这里直接添加账号；然后为每个账号勾选
// 要签到的游戏和区服，并可以立即测试一次。
const axios = inject('axios')
const { skland_info } = storeToRefs(useConfigStore())

// 游戏开关关闭时，旧配置保存的区服不参加签到。编辑时只启用当前勾选的区服。
function setServer(account, game, key, checked) {
  for (const server of game.servers) {
    account[server.key] = server.key === key ? checked : serverSelected(account, game, server.key)
  }
  account[game.flag] = game.servers.some((server) => Boolean(account[server.key]))
}

function accountSummary(account) {
  const parts = games
    .filter((game) => game.servers.some((server) => serverSelected(account, game, server.key)))
    .map(
      (game) =>
        `${game.title} ${game.servers
          .filter((server) => serverSelected(account, game, server.key))
          .map((server) => server.label)
          .join('、')}`
    )
  return parts.length ? `签到：${parts.join('；')}` : '未选择区服，不会签到'
}

const message = ref('')
const testing = ref(false)
const failed = ref(false)
const testable = computed(() => skland_info.value.some(hasSklandCredentials))

async function testSign() {
  if (testing.value || !testable.value) return
  testing.value = true
  failed.value = false
  message.value = '正在测试签到……'
  try {
    const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/check-skland-sign`)
    message.value = Array.isArray(response.data)
      ? response.data.join('\n')
      : String(response.data ?? '')
  } catch {
    failed.value = true
    message.value = '测试签到失败，请检查连接后重试'
  } finally {
    testing.value = false
  }
}
</script>

<template>
  <div class="skland-task">
    <SKLand />
    <section
      v-if="skland_info.length"
      class="skland-sign-in"
      aria-labelledby="skland-sign-in-title"
    >
      <h4 id="skland-sign-in-title" class="skland-sign-in-title">签到的游戏和区服</h4>
      <table class="skland-table">
        <thead>
          <tr>
            <th scope="col">账号</th>
            <th v-for="game in games" :key="game.id" scope="col">{{ game.title }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="account in skland_info" :key="account.account">
            <th scope="row" v-bind="tipProps(accountSummary(account))">{{ account.account }}</th>
            <td v-for="game in games" :key="game.id">
              <span
                class="skland-servers"
                role="group"
                :aria-label="`${account.account} ${game.title}`"
              >
                <n-checkbox
                  v-for="server in game.servers"
                  :key="server.key"
                  :checked="serverSelected(account, game, server.key)"
                  @update:checked="(checked) => setServer(account, game, server.key, checked)"
                >
                  {{ server.label }}
                </n-checkbox>
              </span>
            </td>
          </tr>
        </tbody>
      </table>
      <div class="skland-actions">
        <n-button
          size="small"
          :disabled="!testable || testing"
          :loading="testing"
          @click="testSign"
        >
          测试签到
        </n-button>
        <help-text label="森空岛签到说明">
          <div>立即用勾选的账号签到一次并显示结果，签到详情记录在 tmp/skland.csv。</div>
          <div>失败时请检查森空岛连接，以及是否勾选了账号未绑定的游戏或区服。</div>
        </help-text>
      </div>
      <p
        v-if="message"
        class="settings-output"
        :class="{ 'settings-output--error': failed }"
        aria-live="polite"
      >
        {{ message }}
      </p>
    </section>
  </div>
</template>

<style scoped>
.skland-task {
  display: grid;
  gap: 20px;
  min-width: 0;
}

.skland-sign-in {
  display: grid;
  gap: 10px;
  min-width: 0;
}

.skland-sign-in-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
}

.skland-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.skland-table th,
.skland-table td {
  padding: 7px 8px;
  border-bottom: 1px solid var(--settings-border);
  text-align: left;
}

.skland-table thead th {
  color: var(--mower-text-muted);
  font-size: 12px;
  font-weight: 500;
}

.skland-table tbody th {
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.skland-servers {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 2px 14px;
}

.skland-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
</style>
