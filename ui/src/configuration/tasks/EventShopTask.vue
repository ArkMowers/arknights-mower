<script setup>
import { computed, onMounted, ref } from 'vue'
import { storeToRefs } from 'pinia'
import { useMessage } from 'naive-ui'
import RefreshOutline from '@vicons/ionicons5/es/RefreshOutline'
import { useConfigStore } from '@/stores/config'
import { renderItemLabel, renderItemTag } from '@/utils/item_select'
import DailyIntervalField from '../kit/DailyIntervalField.vue'
import TaskField from '../kit/TaskField.vue'
import TaskFields from '../kit/TaskFields.vue'

// 活动商店兑换：不兑换哪些商品。兑换完毕后的方案切换在刷理智中设置。
const store = useConfigStore()
const { maa_event_shop: settings, shop_list, item_list } = storeToRefs(store)
const message = useMessage()
const refreshing = ref(false)
const categories = [
  { label: '信物', value: '当期信物', plain: true },
  { label: '家具', value: '当期家具', plain: true },
  { label: '皮肤', value: '当期皮肤', plain: true }
]
const keywords = [
  '往期干员及信物',
  '往期干员信物',
  '头像',
  '名片主题',
  '作战记录',
  '技巧概要',
  '芯片'
]
const commonProducts = [
  '数据增补条',
  '数据增补仪',
  '家具零件',
  ...keywords,
  '寻访凭证',
  '模组数据块',
  '芯片助剂',
  '龙门币',
  '高级作战记录',
  '中级作战记录',
  '初级作战记录',
  '基础作战记录',
  '技巧概要·卷3',
  '技巧概要·卷2',
  '技巧概要·卷1',
  '先锋芯片',
  '近卫芯片',
  '重装芯片',
  '狙击芯片',
  '术师芯片',
  '医疗芯片',
  '辅助芯片',
  '特种芯片'
]

function keywordOption(value) {
  const label = categories.some((option) => option.label === value) ? `关键词「${value}」` : value
  return { label, value, plain: true }
}

const blacklistOptions = computed(() => {
  const names = new Set(commonProducts)
  // 加工站的家具零件配方名称不同（家具零件_碳……），商店里的商品都是家具零件，按产物去重。
  for (const option of [...(shop_list.value || []), ...(item_list.value || [])]) {
    names.add(option.item || option.value)
  }
  const products = Array.from(names, (name) => ({
    label: name,
    value: name,
    plain: keywords.includes(name)
  }))
  return [...categories, ...products]
})

async function refresh() {
  refreshing.value = true
  try {
    await store.load_item()
  } catch (error) {
    message.error(error.response?.data?.message || '读取活动商店设置失败')
  } finally {
    refreshing.value = false
  }
}
onMounted(refresh)
</script>

<template>
  <TaskFields>
    <TaskField label="商品黑名单" wide>
      <n-select
        v-model:value="settings.blacklist"
        multiple
        filterable
        tag
        :options="blacklistOptions"
        :fallback-option="keywordOption"
        :render-label="renderItemLabel"
        :render-tag="renderItemTag"
        placeholder="选择商品或输入名称关键词"
        aria-label="活动商店商品黑名单"
      />
      <template #hint>
        信物、家具和皮肤随活动更新 ·
        <button type="button" class="event-shop-refresh" :disabled="refreshing" @click="refresh">
          <n-icon :component="RefreshOutline" :size="12" aria-hidden="true" />
          {{ refreshing ? '正在刷新' : '刷新商品列表' }}
        </button>
      </template>
      <template #help>
        <div>
          MAA 日常结束后识别当前开放的 SS 活动；理智周计划包含该活动的关卡时才进入活动商店，没有当期
          SS 活动时不执行。
        </div>
        <div>
          “信物”指当期活动赠送干员的信物。“家具”不含家具零件。“皮肤”匹配时装、皮肤和已收录的当期时装名。
        </div>
        <div>
          “往期干员及信物”按干员名匹配，也会跳过对应信物。要保留干员，只选“往期干员信物”。目前收录柏喙、图耶和埃拉托。
        </div>
        <div>
          头像、名片主题等按名称关键词匹配。“芯片”也会跳过芯片助剂。商品只显示专名时，可手动输入名称。
        </div>
        <div>选中信物或家具后，如果资源包缺少对应名称，本次不兑换，请更新资源包。</div>
        <div>按商品顺序兑换有限商品，遇到无限商品即停止。</div>
        <div>自动识别活动代币图标和商店入口；未识别到入口或未确认兑换页面时跳过。</div>
      </template>
    </TaskField>
    <DailyIntervalField />
  </TaskFields>
</template>

<style scoped>
.event-shop-refresh {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--mower-primary);
  font: inherit;
  cursor: pointer;
}

.event-shop-refresh:disabled {
  color: var(--mower-text-muted);
  cursor: default;
}

.event-shop-refresh:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: 2px;
  border-radius: 2px;
}
</style>
