<script setup>
import RecruitPotential from './RecruitPotential.vue'
import RecruitStars from './RecruitStars.vue'
import { computed, ref } from 'vue'
import { avatarUrl, countText, itemIconUrl, rateText, shortTime, rangeText } from './format'

const props = defineProps({
  stats: { type: Object, required: true },
  operator: { type: Object, required: true }
})
defineEmits(['records', 'ledger'])
const broken = ref(false)
const missingIcons = ref(new Set())
const tickets = [
  { key: 'yellow', name: '高级凭证', short: '黄票' },
  { key: 'green', name: '资质凭证', short: '绿票' }
]
function rewardsFor(op) {
  const direct = []
  const exchange = []
  for (const item of tickets) {
    const range = op[item.key]
    const tokens = op['token_' + item.key]
    if (range?.max > 0) direct.push({ ...item, amount: rangeText(range) })
    if (Number.isInteger(tokens) && tokens > 0)
      exchange.push({ ...item, amount: countText(tokens) })
  }
  return [
    { label: '预计获得', items: direct },
    { label: '信物可兑换', items: exchange }
  ].filter((group) => group.items.length)
}
const same = (op) =>
  op.char_id && props.operator.char_id
    ? op.char_id === props.operator.char_id
    : op.name === props.operator.name
const total = computed(() => props.stats.operators?.find(same))
const counts = computed(() =>
  (total.value?.slots || []).filter(
    (row) => !props.stats.filters?.slot || row.slot === props.stats.filters.slot
  )
)
const recent = computed(() =>
  (props.stats.rewards?.details || [])
    .filter(same)
    .toSorted((a, b) => b.occurred_at - a.occurred_at)
)
// 从当日记录进入时，将选中的招募结果排在首位，按事件编号去重。
const hires = computed(() => {
  const selected = props.operator
  if (!selected.event_id) return recent.value
  const detail = recent.value.find((item) => item.event_id === selected.event_id)
  const rest = recent.value.filter((item) => item !== detail)
  return [detail ?? selected, ...rest]
})
</script>
<template>
  <section class="profile rc-reveal">
    <header>
      <span class="rc-avatar rc-art">
        <img v-if="!broken" :src="avatarUrl(operator.name)" alt="" @error="broken = true" />
        <span v-else>{{ operator.name.slice(0, 1) }}</span>
      </span>
      <div>
        <h3>{{ operator.name }} <RecruitStars v-if="operator.stars" :stars="operator.stars" /></h3>
        <p>
          所选时段内获得 <strong>{{ countText(total?.count) }}</strong> 次，占全部招募结果的
          {{ rateText(total?.rate) }}
        </p>
      </div>
    </header>
    <div v-if="counts.length > 1" class="profile__slots">
      <span v-for="row in counts" :key="row.slot"
        >{{ row.slot }} 号位 <b>{{ countText(row.count) }} 次</b></span
      >
    </div>
    <ul v-if="hires.length" aria-label="招募结果明细">
      <li v-for="op in hires" :key="op.event_id || op.occurred_at">
        <span v-if="operator.event_id && op.event_id === operator.event_id" class="rc-tone-accent"
          >所选记录</span
        >
        <time>{{ shortTime(op.occurred_at) }}</time>
        <span>{{ op.slot }} 号位</span>
        <span v-if="Number.isInteger(op.before_potential)" class="profile__potential">
          获得前 <RecruitPotential :level="op.before_potential" />
        </span>
        <div
          v-if="op.yellow || op.green || op.token_green || op.token_yellow"
          class="profile__rewards"
        >
          <span v-for="group in rewardsFor(op)" :key="group.label" class="profile__reward">
            {{ group.label }}
            <strong
              v-for="item in group.items"
              :key="item.key"
              :aria-label="item.name + ' ' + item.amount + ' 张'"
            >
              <img
                v-if="!missingIcons.has(item.name) && itemIconUrl(item.name)"
                :src="itemIconUrl(item.name)"
                :alt="item.name"
                @error="missingIcons.add(item.name)"
              />
              <span v-else>{{ item.short }}</span>
              {{ item.amount }}
            </strong>
          </span>
        </div>
      </li>
    </ul>
    <footer>
      <button
        v-if="!stats.rewards?.account_bound"
        type="button"
        class="rc-link"
        @click="$emit('ledger')"
      >
        查看凭证估算与账号设置
      </button>
      <p v-else-if="recent.length && recent.length < total?.count">
        当前账号可查看最近 {{ countText(recent.length) }} 条凭证明细。
      </p>
      <p v-else-if="!recent.length">当前账号暂无这名干员的凭证明细。</p>
      <button type="button" class="rc-link" @click="$emit('records')">查看相关记录</button>
    </footer>
  </section>
</template>
<style scoped>
.profile {
  container: operator / inline-size;
  padding: 0;
  font-size: 13px;
  color: var(--rc-muted);
}
.profile header,
.profile__slots,
.profile li,
.profile__potential,
.profile footer {
  display: flex;
  align-items: center;
  gap: 6px 14px;
  flex-wrap: wrap;
}
.profile .rc-avatar {
  --art-size: 62px;
}
.profile header > div {
  flex: 1;
  min-width: 0;
}
.profile h3 {
  display: grid;
  justify-items: start;
  --star-size: 16px;
  margin: 0 0 2px;
  font-size: 17px;
}
.profile p {
  margin: 0;
}
.profile footer .rc-link:last-child {
  margin-left: auto;
}
.profile__slots {
  justify-content: space-between;
  margin: 12px 0 4px;
}
.profile b,
.profile strong,
.profile time {
  color: var(--rc-ink);
}
.profile__slots b {
  margin-left: 4px;
}
.profile ul {
  margin: 12px 0 4px;
  padding: 0;
  list-style: none;
}
.profile li {
  padding: 9px 0;
  border-top: 1px solid var(--rc-line);
}
.profile__rewards {
  display: flex;
  gap: 5px 14px;
  flex-wrap: wrap;
}
.profile__reward,
.profile__reward strong {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.profile__reward img {
  width: 26px;
  height: 26px;
  object-fit: contain;
}
.profile__reward strong {
  gap: 2px;
  font-size: 14px;
}
@container operator (max-width: 510px) {
  .profile li {
    column-gap: 10px;
  }
  .profile__rewards {
    flex-basis: 100%;
    column-gap: 12px;
  }
}
.profile footer {
  margin-top: 6px;
}
@container operator (max-width: 365px) {
  .profile__slots {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
