<script setup>
import RecruitStars from './RecruitStars.vue'
import { computed } from 'vue'
import { countText, shortTime, starColor, rateText } from './format'

const props = defineProps({ stats: { type: Object, required: true } })
defineEmits(['details'])

const items = computed(() =>
  [
    { tag: '高级资深干员', stars: 6 },
    { tag: '资深干员', stars: 5 },
    { tag: '支援机械', stars: 1 }
  ].map((item) => {
    const row =
      props.stats.rare?.find((row) => row.tag === item.tag) ||
      props.stats.tags?.find((row) => row.tag === item.tag)
    return { ...item, row }
  })
)

function lastSeen(row) {
  if (!row) return '暂无记录'
  if (row.count === 0) return '所选范围内未出现'
  if (row.groups_since_last === 0) return '最近一组出现过'
  if (Number.isInteger(row.groups_since_last))
    return `最近 ${countText(row.groups_since_last)} 组未出现`
  return shortTime(row.last_seen_at) || '出现时间未知'
}
</script>
<template>
  <section class="rc-panel rares" aria-labelledby="rares-title">
    <header class="rc-panel-head">
      <h2 id="rares-title">稀有标签</h2>
      <span class="rc-note" data-tip="只统计已识别全部 5 个标签的组。同一组只计一次。"
        >{{ countText(stats.summary?.complete_tag_groups) }} 组完整标签</span
      >
      <button class="rc-link" type="button" @click="$emit('details')">全部标签</button>
    </header>
    <ul>
      <li v-for="item in items" :key="item.tag">
        <button
          type="button"
          :style="{ '--tone': starColor(item.stars) }"
          :data-tip="'查看「' + item.tag + '」统计和最近记录'"
          @click="$emit('details', item.tag)"
        >
          <RecruitStars class="rares__backdrop" :stars="item.stars" aria-hidden="true" />
          <span class="rares__label">
            <strong class="rc-chip is-rare">{{ item.tag }}</strong>
            <span class="rc-note" :data-tip="shortTime(item.row?.last_seen_at)">{{
              lastSeen(item.row)
            }}</span>
          </span>
          <span class="rares__data">
            <strong>{{ countText(item.row?.count) }} <small>组</small></strong>
            <span class="rc-note">{{ rateText(item.row?.rate) }}</span>
          </span>
        </button>
      </li>
    </ul>
  </section>
</template>
<style scoped>
.rares {
  display: flex;
  flex-direction: column;
  container: rare / inline-size;
  overflow: hidden;
}
.rares > ul {
  display: grid;
  flex: 1;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  margin: 0;
  padding: 0;
  list-style: none;
}
.rares > ul > li {
  display: grid;
}
.rares > ul > li > button {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  position: relative;
  isolation: isolate;
  overflow: hidden;
  gap: 12px;
  align-items: center;
  padding: 14px var(--rc-panel-pad);
  min-height: 88px;
  width: 100%;
  border: none;
  border-radius: 0;
  font: inherit;
  text-align: left;
  color: inherit;
  background: color-mix(in srgb, var(--tone) 4%, var(--rc-panel));
  cursor: pointer;
  transition: background 170ms var(--rc-ease);
}
.rares > ul > li > button:hover {
  background: color-mix(in srgb, var(--tone) 9%, var(--rc-panel));
}
.rares__backdrop {
  position: absolute;
  z-index: -1;
  right: 12%;
  bottom: 0;
  --star-size: 64px;
  opacity: 0.095;
  filter: saturate(0.68);
  transition: opacity 220ms var(--rc-ease);
}
button:hover .rares__backdrop {
  opacity: 0.17;
}

.rares__label,
.rares__data {
  display: grid;
  gap: 3px;
}
.rares__label strong {
  justify-self: start;
  color: var(--tone);
  font-size: 15px;
  height: 29px;
  background: color-mix(in srgb, var(--tone) 14%, var(--rc-panel));
}
.rares__data {
  text-align: right;
}
.rares__data strong {
  font-size: 32px;
  line-height: 1.1;
  letter-spacing: -0.04em;
  font-weight: 660;
}
.rares__data small,
.rares .rc-note {
  font-size: 13px;
  color: var(--rc-muted);
}
.rares__data small {
  font-weight: 400;
}
.rares > ul > li > button:is(:hover, :focus-visible) .rares__data strong {
  color: var(--tone);
}
.rares__label .rc-note {
  padding-left: 3px;
}
@container rare (max-width:780px) {
  .rares > ul {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
