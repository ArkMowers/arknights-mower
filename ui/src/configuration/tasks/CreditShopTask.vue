<script setup>
import { computed, h, ref } from 'vue'
import { storeToRefs } from 'pinia'
import { NAvatar, NTag } from 'naive-ui'
import { useConfigStore } from '@/stores/config'
import { usePlanStore } from '@/stores/plan'
import { publicAsset } from '@/utils/publicAsset'
import {
  findCreditShopPreset,
  matchCreditShopPreset,
  planPowerStations,
  powerLabels
} from '../creditShop'
import TaskField from '../kit/TaskField.vue'
import TaskFields from '../kit/TaskFields.vue'

// 信用商店购物：按基建选择性价比阈值，再指定优先买什么、不买什么。
const { shop_list, maa_mall_buy, maa_mall_blacklist, credit_shop_value_threshold } =
  storeToRefs(useConfigStore())
const { plan } = storeToRefs(usePlanStore())

function updateThreshold(value) {
  if (Number.isFinite(value) && value >= 0) credit_shop_value_threshold.value = value
}

// 阈值按基建选择：二电或三电，再选是否带线索号；其他数值使用自定义。
// 选了“自定义”后保持自定义，即使输入的数值恰好等于某个参考值。
const custom = ref(false)
const preset = computed(() => matchCreditShopPreset(credit_shop_value_threshold.value))
const layout = computed(() => (custom.value || !preset.value ? 'custom' : preset.value.power))
const clue = computed(() => Boolean(preset.value?.clue))
// 单选项直接写出参考值，带线索号时显示带线索号的数值。
const layoutOptions = computed(() => [
  ...['2', '3'].map((power) => ({
    value: power,
    label: `${powerLabels[power]} ${findCreditShopPreset(power, clue.value)?.value ?? ''}`
  })),
  { value: 'custom', label: '自定义' }
])

function applyPreset(power, withClue) {
  const next = findCreditShopPreset(power, withClue)
  if (!next) return
  custom.value = false
  credit_shop_value_threshold.value = next.value
}

function selectLayout(value) {
  if (value === 'custom') custom.value = true
  else applyPreset(value, clue.value)
}

// 排班中的发电站数说明基建是二电还是三电；与所选参考值不一致时提供改用的入口。
const planPower = computed(() => {
  const count = planPowerStations(plan.value)
  return count === 2 || count === 3 ? String(count) : ''
})
const mismatch = computed(
  () => layout.value !== 'custom' && Boolean(planPower.value) && planPower.value !== layout.value
)

const itemIcon = (label) => h(NAvatar, { size: 'small', src: publicAsset(`/shop/${label}.png`) })

function renderTag({ option, handleClose }) {
  return h(
    NTag,
    {
      type: option.type,
      closable: true,
      onMousedown: (event) => event.preventDefault(),
      onClose: (event) => {
        event.stopPropagation()
        handleClose()
      }
    },
    { default: () => option.label, avatar: () => itemIcon(option.label) }
  )
}

function renderLabel(option) {
  return h('div', { class: 'credit-shop-option' }, [itemIcon(option.label), option.label])
}
</script>

<template>
  <TaskFields>
    <TaskField label="性价比阈值" wide>
      <div class="credit-threshold">
        <n-radio-group
          class="task-choices"
          :value="layout"
          name="credit-threshold-layout"
          aria-label="按基建选择性价比阈值"
          @update:value="selectLayout"
        >
          <n-radio v-for="option in layoutOptions" :key="option.value" :value="option.value">
            {{ option.label }}
          </n-radio>
        </n-radio-group>
        <n-checkbox
          v-if="layout !== 'custom'"
          class="credit-threshold-clue"
          :checked="clue"
          @update:checked="(value) => applyPreset(layout, value)"
        >
          带线索号
        </n-checkbox>
        <mower-input-number
          v-else
          class="credit-threshold-input"
          :value="credit_shop_value_threshold"
          :min="0"
          :step="0.001"
          :precision="3"
          :show-button="false"
          :input-props="{ 'aria-label': '购物性价比阈值' }"
          @update:value="updateThreshold"
        />
      </div>
      <template #hint>
        <template v-if="layout === 'custom'">理智/信用，越高越挑剔</template>
        <template v-else>
          理智/信用<template v-if="planPower"> · 排班中有 {{ planPower }} 座发电站</template>
          <button
            v-if="mismatch"
            type="button"
            class="credit-threshold-apply"
            @click="applyPreset(planPower, clue)"
          >
            改用{{ powerLabels[planPower] }}
          </button>
        </template>
      </template>
      <template #help>
        <div>只购买性价比高于该值的商品。</div>
        <div>
          参考值：二电 0.045（默认）、三电 0.036；带线索号分别为
          0.043、0.032。其他数值请选“自定义”。
        </div>
        <div>信用超过 300 时按等效性价比计算，减少溢出；跑单时赤金与作战记录大幅升值。</div>
        <div>
          同时开启“领取信息板信用”和“访问好友”时，缺少信用才领取：先领上周结算，仍不够再领本周信用。
        </div>
        <div>
          参考
          <a
            class="settings-link"
            href="https://github.com/Bidgecfah/Rhodes-Island-Bureau-of-Price"
            target="_blank"
            rel="noopener noreferrer"
            >罗德岛物价局</a
          >。
        </div>
      </template>
    </TaskField>
    <TaskField label="优先购买" wide hint="建议只设招聘许可">
      <n-select
        v-model:value="maa_mall_buy"
        multiple
        filterable
        tag
        :options="shop_list"
        :render-tag="renderTag"
        :render-label="renderLabel"
        placeholder="选择商品"
        aria-label="优先购买"
      />
    </TaskField>
    <TaskField label="黑名单" wide hint="不购买；建议只设理智价值为 0 的物品">
      <n-select
        v-model:value="maa_mall_blacklist"
        multiple
        filterable
        tag
        :options="shop_list"
        :render-tag="renderTag"
        :render-label="renderLabel"
        placeholder="选择商品"
        aria-label="购物黑名单"
      />
    </TaskField>
  </TaskFields>
</template>

<style scoped>
.credit-threshold {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 16px;
  min-width: 0;
}

.credit-threshold .credit-threshold-input {
  flex: 0 1 140px;
  width: 140px;
}

.credit-threshold-apply {
  margin-left: 8px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--mower-primary);
  font: inherit;
  cursor: pointer;
}

.credit-threshold-apply:hover {
  text-decoration: underline;
}

.credit-threshold-apply:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: 2px;
  border-radius: 2px;
}

:global(.credit-shop-option) {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 2px 0;
}
</style>
