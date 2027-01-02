<script setup>
import { computed } from 'vue'
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import TaskField from '../kit/TaskField.vue'
import TaskFields from '../kit/TaskFields.vue'

// 跑单：什么时候进站、怎样交付订单。跑单人选和订单在排班编辑中设置。
const { run_order_delay, run_order_grandet_mode, run_order_network_adaptive } =
  storeToRefs(useConfigStore())

const grandet = computed({
  get: () => Boolean(run_order_grandet_mode.value?.enable),
  set: (value) => {
    if (run_order_grandet_mode.value) run_order_grandet_mode.value.enable = value
    else run_order_grandet_mode.value = { enable: value }
  }
})
const delayHint = computed(() => {
  const delay = Number(run_order_delay.value)
  return Number.isFinite(delay) ? `订单完成前 ${delay} 分钟进站` : ''
})
</script>

<template>
  <TaskFields>
    <TaskField
      label="跑单前置延时"
      help="订单完成前提前这么久进入贸易站换上跑单干员。推荐 5–10 分钟，可以填小数。"
      :hint="delayHint"
    >
      <mower-input-number
        v-model:value="run_order_delay"
        :min="0"
        :input-props="{ 'aria-label': '跑单前置延时' }"
      >
        <template #suffix>分钟</template>
      </mower-input-number>
    </TaskField>
    <TaskField
      label="葛朗台跑单"
      inline
      help="开启时进站后等待订单自然完成再交付，不消耗无人机；关闭时进站后用无人机立即完成订单。"
      :hint="grandet ? '等订单自然完成，不用无人机' : '用无人机立即完成订单'"
    >
      <n-switch v-model:value="grandet" aria-label="葛朗台跑单" />
    </TaskField>
    <template v-if="grandet">
      <TaskField label="葛朗台缓冲时间" help="订单完成前留出的确认时间，推荐 15–30 秒。">
        <mower-input-number
          v-model:value="run_order_grandet_mode.buffer_time"
          :min="0"
          :input-props="{ 'aria-label': '葛朗台缓冲时间' }"
        >
          <template #suffix>秒</template>
        </mower-input-number>
      </TaskField>
      <TaskField label="跑单前返回主界面" inline help="等待订单时先回到基建主界面，保持登录状态。">
        <n-switch
          v-model:value="run_order_grandet_mode.back_to_index"
          aria-label="跑单前返回主界面以保持登录状态"
        />
      </TaskField>
    </template>
    <TaskField label="跑单网络自适应" inline hint="网络慢时临时延长缓冲，最多 90 秒">
      <n-switch v-model:value="run_order_network_adaptive" aria-label="跑单网络自适应" />
      <template #help>
        <div>只用于葛朗台跑单，不修改原设置。</div>
        <div>只记录本实例“正在提交反馈至神经”的实际连续等待耗时，保留 15 分钟。</div>
        <div>
          等待结束或超时后，为未来 20 分钟内所有未开始的跑单分别计算补偿：取近 15
          分钟内严格超过原缓冲一半的最长等待，等于一半不触发，最多补偿 90 秒。
        </div>
        <div>
          临时缓冲达到原跑单前置时间的一半时，本次前置时间也增加整段临时缓冲，跑单相应提前；重复计算不累加。
        </div>
        <div>
          开始后固定本次补偿，期间“正在提交反馈至神经”和“场景跳转时的等待界面”的每段等待都可使用，恢复原班后清除，不影响其他跑单。
        </div>
      </template>
    </TaskField>
  </TaskFields>
</template>
