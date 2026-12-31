<script setup>
import RecruitTags from './RecruitTags.vue'
import RecruitStars from './RecruitStars.vue'
import { h, computed, ref, watch, inject, onMounted, onUnmounted } from 'vue'
import { NIcon, NSelect } from 'naive-ui'
import ChevronBack from '@vicons/ionicons5/es/ChevronBack'
import ChevronForward from '@vicons/ionicons5/es/ChevronForward'
import { dayEvidence, dayHires, dayHireQuery } from './activity'
import { createRecruitmentEvents } from './events'
import { countText, clockTime, avatarUrl } from './format'

const props = defineProps({
  stats: { type: Object, required: true },
  active: { type: Boolean, default: true },
  operator: { type: Object, default: null },
  day: { type: Object, required: true }
})
const emit = defineEmits(['change-date', 'operator', 'simulate-tags', 'refresh'])
const index = computed(() => props.stats.daily.days.indexOf(props.day))
const evidence = computed(() => dayEvidence(props.stats, props.day.date))
const broken = ref(new Set())
const hirePage = ref(0)
const groupIndex = ref(0)
const hiresPerPage = 3
const axios = inject('axios', null)
const events = axios ? createRecruitmentEvents(axios, { limit: 200 }) : null
const query = computed(() => dayHireQuery(props.day.date, props.stats.filters))
const hires = computed(() => dayHires(evidence.value.results, events?.data.value, query.value))
const changed = computed(() => hires.value.length > props.day.results)
const hirePages = computed(() => Math.ceil(hires.value.length / hiresPerPage))
const visibleHires = computed(() => {
  const start = hirePage.value * hiresPerPage
  return changed.value ? [] : hires.value.slice(start, start + hiresPerPage)
})
function loadHires() {
  if (!props.active || !query.value || !events || events.loading.value) return
  return events.load(events.nextCursor.value || 0, query.value)
}
function updateHires() {
  events?.reset()
  if (props.day.results > evidence.value.results.length) loadHires()
}
onMounted(updateHires)
onUnmounted(() => events?.dispose())
watch([() => props.stats, () => props.day], updateHires)
watch(
  () => props.active,
  (active) => {
    if (active && !events?.loaded.value && unlisted.value) loadHires()
  }
)

const group = computed(() => evidence.value.groups[groupIndex.value])
const unlisted = computed(() => Math.max(props.day.results - hires.value.length, 0))
const label = (date) => `${Number(date.slice(5, 7))} 月 ${Number(date.slice(8))} 日`
const dates = computed(() =>
  props.stats.daily.days.map(({ date, results, top }) => ({
    value: date,
    label: label(date),
    results,
    top
  }))
)
function dateOption(option) {
  return h('span', { class: 'rc-date-option' }, [
    h('time', { datetime: option.value }, option.value.replaceAll('-', '/')),
    option.top ? h('span', { class: 'rc-date-rare' }, '高级资深干员') : null,
    h('span', { class: 'rc-date-count' }, countText(option.results) + ' 名干员')
  ])
}
watch([() => props.day, () => props.stats], () => {
  hirePage.value = 0
  groupIndex.value = 0
})
function move(offset) {
  const target = props.stats.daily.days[index.value + offset]
  if (target) emit('change-date', target.date)
}
</script>
<template>
  <section class="day" aria-labelledby="day-title">
    <div class="day__summary">
      <header class="day__head">
        <h2 id="day-title">当日记录</h2>
        <div class="day__nav">
          <button type="button" aria-label="前一天" :disabled="index <= 0" @click="move(-1)">
            <n-icon :component="ChevronBack" aria-hidden="true" />
          </button>
          <n-select
            class="day__date"
            size="small"
            aria-label="选择日期"
            :value="day.date"
            :options="dates"
            :bordered="false"
            :consistent-menu-width="false"
            :render-label="dateOption"
            :render-tag="({ option }) => option.label"
            @update:value="emit('change-date', $event)"
          />
          <button
            type="button"
            aria-label="后一天"
            :disabled="index >= stats.daily.days.length - 1"
            @click="move(1)"
          >
            <n-icon :component="ChevronForward" aria-hidden="true" />
          </button>
        </div>
      </header>
      <div class="day__totals rc-reveal" :key="day.date" role="status">
        <span class="rc-sr">{{ day.date }}</span>
        <span
          >获得 <b>{{ countText(day.results) }}</b> 名干员</span
        >
        <span
          >开始招募 <b>{{ countText(day.starts) }}</b> 次</span
        >
        <span
          >刷新 <b>{{ countText(day.refreshes) }}</b> 次</span
        >
        <span
          v-if="
            day.four_plus_groups != null &&
            (stats.guarantees?.known_groups || stats.summary?.known_guarantee_groups)
          "
          data-tip="至少有一种标签组合能保底获得四星或更高星级的干员"
        >
          四星及以上保底 <b>{{ countText(day.four_plus_groups) }}</b> 组
        </span>
      </div>
    </div>
    <div class="day__results">
      <div v-if="visibleHires.length" class="day__gallery">
        <button
          v-if="hirePages > 1"
          type="button"
          class="day__arrow"
          aria-label="上一页干员"
          :disabled="!hirePage"
          @click="hirePage--"
        >
          <n-icon :component="ChevronBack" />
        </button>
        <ol :key="day.date + '-' + hirePage" class="day__list rc-reveal" aria-live="polite">
          <li v-for="(op, i) in visibleHires" :key="op.event_id ?? i">
            <button
              type="button"
              class="day__hire"
              aria-haspopup="dialog"
              :aria-expanded="op === operator"
              @click="emit('operator', op)"
              :aria-label="'查看' + op.name + '的招募记录'"
            >
              <span class="rc-avatar rc-art">
                <img
                  v-if="!broken.has(op.name)"
                  :src="avatarUrl(op.name)"
                  alt=""
                  @error="broken.add(op.name)"
                />
                <span v-else>{{ op.name.slice(0, 1) }}</span>
              </span>
              <strong>{{ op.name }}</strong>
              <RecruitStars v-if="op.stars" :stars="op.stars" />
              <span class="rc-note"
                >{{ op.slot }} 号位 <time>{{ clockTime(op.occurred_at) }}</time></span
              >
            </button>
          </li>
        </ol>
        <button
          v-if="hirePages > 1"
          type="button"
          class="day__arrow"
          aria-label="下一页干员"
          :disabled="hirePage >= hirePages - 1"
          @click="hirePage++"
        >
          <n-icon :component="ChevronForward" />
        </button>
      </div>
      <p v-if="changed" class="day__note" role="status">
        当天的招募结果已变化。<button type="button" class="rc-link" @click="emit('refresh')">
          重新读取统计
        </button>
      </p>
      <p v-else-if="!day.results" class="day__note">当天暂无招募结果。</p>
      <p v-else-if="events?.loading.value" class="day__note" role="status">正在读取招募结果…</p>
      <p v-else-if="events?.error.value" class="day__note" role="alert">
        无法读取当天的招募结果。<button type="button" class="rc-link" @click="loadHires">
          重试
        </button>
      </p>
      <button
        v-else-if="unlisted && events?.nextCursor.value"
        class="rc-link"
        type="button"
        @click="loadHires"
      >
        查看更多招募结果
      </button>
      <p v-else-if="unlisted" class="day__note">
        另有 {{ countText(unlisted) }} 条招募结果缺少干员信息。
      </p>
    </div>
    <div v-if="group" class="day__groups">
      <div class="day__line">
        <div class="day__nav">
          <button
            v-if="evidence.groups.length > 1"
            type="button"
            aria-label="上一组稀有标签"
            :disabled="!groupIndex"
            @click="groupIndex--"
          >
            <n-icon :component="ChevronBack" />
          </button>
          <span>{{ group.slot }} 号位</span><time>{{ clockTime(group.at) }}</time>
          <button
            v-if="evidence.groups.length > 1"
            type="button"
            aria-label="下一组稀有标签"
            :disabled="groupIndex >= evidence.groups.length - 1"
            @click="groupIndex++"
          >
            <n-icon :component="ChevronForward" />
          </button>
        </div>
        <button type="button" class="rc-link" @click="emit('simulate-tags', group.tags)">
          计算标签组合
        </button>
      </div>
      <RecruitTags
        :key="group.key"
        class="rc-reveal"
        :tags="group.tags"
        :selected="group.selected_tags"
      />
    </div>
    <p v-else-if="day.top || day.senior" class="day__note">
      <span v-if="day.top">高级资深干员 {{ day.top }} 组</span>
      <span v-if="day.senior">资深干员 {{ day.senior }} 组</span>
      <br />暂无当天的稀有标签明细。
    </p>
    <p v-else-if="day.tag_groups" class="day__note">
      当天共记录 {{ countText(day.tag_groups) }} 组标签。
    </p>
  </section>
</template>
<style scoped>
.day {
  min-width: 0;
  display: grid;
  align-items: center;
  grid-template-columns: minmax(255px, 0.95fr) minmax(0, 1.22fr) minmax(0, 1.05fr);
  gap: 10px clamp(18px, 2.6cqi, 44px);
  padding: 12px var(--rc-panel-pad) 16px;
  background: color-mix(in srgb, var(--rc-accent) 4%, var(--rc-panel));
}
.day__summary {
  container: day / inline-size;
}
.day__results {
  container: gallery / inline-size;
  display: grid;
  align-content: center;
  min-height: 142px;
}
.day__head,
.day__nav,
.day__line,
.day__totals {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
}
.day__head,
.day__line {
  justify-content: space-between;
  gap: 5px;
}
.day__head h2 {
  margin: 0;
  font-size: 17px;
  font-weight: 650;
}
.day__nav {
  flex-wrap: nowrap;
  gap: 3px;
}
.day__arrow,
.day__nav button {
  min-height: 34px;
  position: relative;
  border: none;
  border-radius: var(--rc-radius-sm);
  background: none;
  color: inherit;
  font: inherit;
  font-size: 14px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  cursor: pointer;
  padding: 0 6px;
}
.day__nav button {
  width: 32px;
  font-size: 17px;
}
.day__nav time {
  margin-left: 5px;
}
.day__arrow,
.day__nav button,
.day__date {
  transition:
    opacity 160ms,
    background 160ms var(--rc-ease);
}
.day__arrow:disabled,
.day__nav button:disabled {
  opacity: 0.35;
  cursor: default;
}
.day__date {
  width: 108px;
  font-variant-numeric: tabular-nums;
  border-radius: var(--rc-radius-sm);
}
.day__date :deep(.n-base-selection-label) {
  background: transparent;
  font-weight: 600;
}
.day__date :deep(.n-base-selection-input) {
  justify-content: center;
  padding-left: 4px;
}
.day__date:hover,
.day__nav button:enabled:hover,
.day__arrow:enabled:hover,
.day__hire[aria-expanded='true'],
.day__hire:hover {
  background: var(--rc-fill);
}
.day__totals {
  display: grid;
  grid-template-columns: 1fr 1fr;
  font-size: 13px;
  color: var(--rc-muted);
  gap: 5px clamp(8px, 1.15cqi, 16px);
  margin: 4px 0 0;
}
.day__totals > span {
  white-space: nowrap;
}
.day__totals b {
  color: var(--rc-ink);
  font-size: 15px;
}
.day__gallery {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 142px;
}
.day__arrow {
  flex: 0 0 24px;
  align-self: stretch;
  padding: 0 2px;
  font-size: 17px;
}
.day__list {
  display: flex;
  flex: 1;
  min-width: 0;
  align-items: start;
  align-self: center;
  justify-content: center;
  list-style: none;
  margin: 0;
  padding: 0;
}
.day__list li {
  min-width: 0;
  flex: 0 0 33.333%;
  max-width: 132px;
}
.day__hire {
  --art-size: clamp(46px, 16cqi, 58px);
  --star-size: 17px;
  width: 100%;
  border: none;
  border-radius: var(--rc-radius-sm);
  font: inherit;
  color: inherit;
  background: none;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  justify-items: center;
  gap: 1px;
  padding: 4px 0;
  cursor: pointer;
  transition: background 180ms var(--rc-ease);
}
.day__hire strong {
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.day__hire .rc-note {
  font-size: 12px;
  display: flex;
  gap: 0 5px;
  justify-content: center;
  flex-wrap: wrap;
  margin-top: 2px;
}
.day__line,
.day__note {
  font-size: 13px;
  color: var(--rc-muted);
}
.day__note {
  margin: 0;
  line-height: 1.65;
}
.day__note span + span {
  margin-left: 12px;
}
.day__groups {
  min-width: 0;
}
.day__line {
  margin-bottom: 5px;
}
.day__groups :deep(.rc-chip) {
  padding-inline: 7px;
}
@container day (max-width:302px) {
  .day__nav button {
    width: 26px;
  }
  .day__totals {
    font-size: 12px;
  }
}
@container gallery (max-width:330px) {
  .day__hire .rc-note {
    flex-direction: column;
    line-height: 16px;
  }
  .day__hire {
    font-size: 13px;
  }
  .day__arrow {
    flex-basis: 19px;
  }
}
@container recruit-page (max-width:930px) {
  .day {
    grid-template-columns: minmax(250px, 1fr) minmax(0, 1.25fr);
  }
  .day__groups,
  .day > .day__note {
    grid-column: 1/-1;
  }
  .day__groups {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 6px 22px;
  }
}
@container recruit-page (max-width:625px) {
  .day {
    grid-template-columns: minmax(0, 1fr);
    gap: 8px;
  }
  .day__groups {
    display: block;
  }
  .day__note {
    text-align: center;
  }
}
</style>
