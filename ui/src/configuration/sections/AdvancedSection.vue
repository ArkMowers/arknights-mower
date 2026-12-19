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
      <SettingsRow
        label="截图最短间隔"
        description="两次截图之间至少间隔多久。调大可以降低 CPU 占用。"
      >
        <mower-input-number
          v-model:value="screenshot_interval"
          :precision="0"
          :input-props="{ 'aria-label': '截图最短间隔' }"
        >
          <template #suffix>毫秒</template>
        </mower-input-number>
      </SettingsRow>
      <SettingsRow
        label="选人采样间隔"
        description="在基建选人界面，每隔多久采样一帧来判断画面是否已经稳定。"
      >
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
        description="基建中点击后等待界面反馈的最长时间。设备较慢、经常误判为没有反应时调大。"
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
      description="游戏加载或等待服务器时 Mower 的等待时间。网络较慢时调大可以减少误判。"
    >
      <SettingsRow>
        <template #label>
          等待场景网络自适应
          <help-text label="等待场景网络自适应的规则" :max-width="460">
            <div>仅延长“正在提交反馈至神经”和“场景跳转时的等待界面”；“登录中”和“未知”不参与。</div>
            <div>只记录“正在提交反馈至神经”的实际连续等待耗时，保留15分钟，不截断原始记录。</div>
            <div>
              原等待上限＝截图间隔 ×
              等待次数。取近15分钟内尚未用于普通等待、且严格超过原上限一半的最长记录，等于一半不触发。
            </div>
            <div>
              最多补偿90秒，仅用于下一段连续等待，开始使用时消费；两种场景相互切换不重新增加补偿。
            </div>
            <div>
              被补偿的跑单期间直接沿用本单补偿，即使此开关关闭也生效；两项补偿取较大值，不相加。
            </div>
            <div>不改原截图间隔和等待次数；页面恢复后立即继续，不会强制等满。</div>
          </help-text>
        </template>
        <template #description>
          最近等待明显变长时，下一次等待自动延长，每次最多补偿 90
          秒；页面恢复后立即继续，不会强制等满。
        </template>
        <n-switch v-model:value="waiting_scene_network_adaptive" aria-label="等待场景网络自适应" />
      </SettingsRow>
      <SettingsRow
        v-if="!managed"
        label="各场景的等待时间"
        description="等待上限 = 截图间隔 × 等待次数。超过上限仍未恢复时，Mower 会按异常处理。"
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
