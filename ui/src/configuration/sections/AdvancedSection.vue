<script setup>
import { computed } from 'vue'
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import SettingsGroup from '../kit/SettingsGroup.vue'
import SettingsRow from '../kit/SettingsRow.vue'

// 高级：截图与页面等待的底层参数，通常保持默认。
// 多开管理器统一设置截图与等待参数，本实例只保留等待场景网络自适应。
const config = useConfigStore()
const {
  screenshot_interval,
  selection_poll_interval,
  selection_transition_timeout,
  waiting_scene,
  waiting_scene_network_adaptive
} = storeToRefs(config)
const managed = computed(() => Boolean(config.manager_owned_device))

const sceneNames = {
  CONNECTING: '正在提交反馈至神经',
  UNKNOWN: '未知',
  LOADING: '场景跳转时的等待界面',
  LOGIN_LOADING: '登录中',
  LOGIN_MAIN_NOENTRY: '登录页面（无按钮入口）',
  OPERATOR_ONGOING: '代理作战'
}
</script>

<template>
  <div class="settings-stack">
    <SettingsGroup v-if="!managed" anchor="capture-timing" title="截图与选人">
      <SettingsRow label="截图最短间隔" description="延长间隔可降低 CPU 占用。">
        <mower-input-number
          v-model:value="screenshot_interval"
          :precision="0"
          :input-props="{ 'aria-label': '截图最短间隔' }"
        >
          <template #suffix>毫秒</template>
        </mower-input-number>
      </SettingsRow>
      <SettingsRow label="选人采样间隔" description="按此间隔采集基建选人画面，判断画面是否稳定。">
        <mower-input-number
          v-model:value="selection_poll_interval"
          :min="0.1"
          :max="2"
          :input-props="{ 'aria-label': '选人采样间隔' }"
        >
          <template #suffix>秒</template>
        </mower-input-number>
      </SettingsRow>
      <SettingsRow
        label="操作反馈超时"
        description="基建操作后等待界面响应的时限。经常误判为无响应时可适当延长。"
      >
        <mower-input-number
          v-model:value="selection_transition_timeout"
          :min="1"
          :max="20"
          :input-props="{ 'aria-label': '操作反馈超时' }"
        >
          <template #suffix>秒</template>
        </mower-input-number>
      </SettingsRow>
    </SettingsGroup>

    <SettingsGroup
      anchor="waiting"
      title="页面等待"
      description="网络较慢时，可延长游戏加载和服务器响应的等待时间。"
    >
      <SettingsRow>
        <template #label>
          等待场景网络自适应
          <help-text label="等待场景网络自适应的规则" :max-width="460">
            <div>仅对“正在提交反馈至神经”和“场景跳转时的等待界面”生效，不影响登录和未知场景。</div>
            <div>只记录“正在提交反馈至神经”的实际连续等待时长，保留 15 分钟。</div>
            <div>
              原等待上限为截图间隔乘以等待次数。未用于普通等待的记录中，只有超过上限一半的时长才参与计算。
            </div>
            <div>
              下次等待按其中最长的时长延长，最多延长 90
              秒。每条记录仅用于一次普通等待，两个场景之间切换时不重复延长。
            </div>
            <div>关闭此项不影响跑单已有的补偿。两种补偿同时生效时取较大值，不叠加。</div>
            <div>截图间隔和等待次数保持不变。页面恢复后立即继续。</div>
          </help-text>
        </template>
        <template #description>
          根据近期网络延迟调整下次等待上限，最多延长 90 秒。页面恢复后立即继续。
        </template>
        <n-switch v-model:value="waiting_scene_network_adaptive" aria-label="等待场景网络自适应" />
      </SettingsRow>
      <SettingsRow
        v-if="!managed"
        label="各场景的等待时间"
        description="等待上限 = 截图间隔 × 等待次数。超时未恢复时按异常处理。"
        stacked
      >
        <div class="waiting-scroll" tabindex="0" role="region" aria-label="场景等待参数">
          <table class="waiting-table">
            <thead>
              <tr>
                <th scope="col">场景</th>
                <th scope="col">截图间隔</th>
                <th scope="col">等待次数</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(value, key) in waiting_scene" :key="key">
                <th scope="row">{{ sceneNames[key] || key }}</th>
                <td>
                  <mower-input-number
                    v-model:value="value[0]"
                    :show-button="false"
                    :precision="0"
                    :input-props="{ 'aria-label': `${sceneNames[key] || key}截图间隔（秒）` }"
                  >
                    <template #suffix>秒</template>
                  </mower-input-number>
                </td>
                <td>
                  <mower-input-number
                    v-model:value="value[1]"
                    :show-button="false"
                    :precision="0"
                    :input-props="{ 'aria-label': `${sceneNames[key] || key}等待次数` }"
                  >
                    <template #suffix>次</template>
                  </mower-input-number>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </SettingsRow>
    </SettingsGroup>
  </div>
</template>

<style scoped>
.waiting-scroll {
  width: 100%;
  max-width: 100%;
  overflow-x: auto;
  border-radius: calc(8px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
}

.waiting-scroll:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: 2px;
}

.waiting-table {
  width: 100%;
  min-width: 380px;
  border-collapse: collapse;
  font-size: 13px;
}

.waiting-table th,
.waiting-table td {
  padding: 6px 8px;
  border-bottom: 1px solid var(--settings-border);
  text-align: left;
}

.waiting-table thead th {
  color: var(--mower-text-muted);
  font-size: 12px;
  font-weight: 500;
}

.waiting-table tbody th {
  font-weight: 400;
}

.waiting-table tbody tr:last-child > * {
  border-bottom: 0;
}

.waiting-table td {
  width: 120px;
}
</style>
