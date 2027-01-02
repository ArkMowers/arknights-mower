<script setup>
import { computed } from 'vue'
import { formatMonthDayCN, number } from './statistics'

const props = defineProps({
  distribution: { type: Object, default: null },
  // 读取中按上次读到的月份行数占位：图例、日期表头和合计列照常显示，奖励名、获得数和每天的
  // 格子先占位或留空。
  placeholder: { type: Number, default: 0 }
})
const placeholderMonths = computed(() =>
  Array.from({ length: Math.min(Math.max(props.placeholder, 0), 12) }, (_, index) => index)
)

const DAYS = Array.from({ length: 31 }, (_, index) => index + 1)
const OUTCOME_TEXT = {
  signed: '领到其他奖励',
  repeated: '已签到，奖励未知',
  unknown: '已签到，奖励未知',
  failed: '签到失败',
  none: '无记录'
}

function dayTick(day) {
  if (day === 1 || day % 10 === 0) return ''
  return day % 5 === 0 ? 'is-minor' : 'is-quiet'
}

function result(state, count) {
  if (state === 'got') return `获得 ×${number(count)}`
  return OUTCOME_TEXT[state]
}

function cellLabel(cell) {
  const text = `${formatMonthDayCN(cell.date)}：${result(cell.state, cell.count)}`
  if (!cell.channels.length) return text
  const channels = cell.channels.map(
    (channel) =>
      `${channel.channel} ${result(channel.count ? 'got' : channel.outcome, channel.count)}`
  )
  return `${text}（${channels.join('；')}）`
}

function visible(cell) {
  return cell && cell.state !== 'outside'
}
</script>

<template>
  <section v-if="!distribution && placeholder" class="reward-distribution">
    <header class="reward-distribution__header">
      <h3><span class="skeleton-bone skeleton-text" style="--skeleton-w: 4em" />的出现情况</h3>
      <p><span class="skeleton-bone skeleton-text" style="--skeleton-w: 12em" /></p>
    </header>
    <ul class="reward-distribution__legend">
      <li>
        <span class="day-cell is-got" aria-hidden="true" />获得<span
          class="skeleton-bone skeleton-text"
          style="--skeleton-w: 4em"
        />
      </li>
      <li><span class="day-cell is-signed" aria-hidden="true" />领到其他奖励</li>
      <li><span class="day-cell is-unknown" aria-hidden="true" />已签到，奖励未知</li>
      <li><span class="day-cell is-failed" aria-hidden="true" />签到失败</li>
      <li><span class="day-cell is-none" aria-hidden="true" />无记录</li>
    </ul>
    <div class="reward-distribution__scroll">
      <table class="reward-distribution__table">
        <thead>
          <tr>
            <th scope="col" />
            <th v-for="day in DAYS" :key="day" :class="dayTick(day)">
              <span class="day-label">{{ day }}</span>
            </th>
            <th class="reward-distribution__total">合计</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="month in placeholderMonths" :key="month">
            <th><span class="skeleton-bone skeleton-text" style="--skeleton-w: 3em" /></th>
            <td v-for="day in DAYS" :key="day" />
            <td class="reward-distribution__total">
              <span class="skeleton-bone skeleton-text" style="--skeleton-w: 2em" />
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
  <section
    v-else-if="distribution"
    class="reward-distribution"
    :aria-label="`${distribution.item}的出现情况`"
  >
    <header class="reward-distribution__header">
      <h3>{{ distribution.item }}的出现情况</h3>
      <p v-if="distribution.days">
        共获得 <strong>{{ number(distribution.total) }}</strong>，出现在
        <strong>{{ number(distribution.days) }}</strong> 天
      </p>
      <p v-else>所选时间内没有获得</p>
    </header>
    <ul class="reward-distribution__legend" aria-label="图例">
      <li><span class="day-cell is-got" aria-hidden="true" />获得{{ distribution.item }}</li>
      <li><span class="day-cell is-signed" aria-hidden="true" />领到其他奖励</li>
      <li><span class="day-cell is-unknown" aria-hidden="true" />已签到，奖励未知</li>
      <li><span class="day-cell is-failed" aria-hidden="true" />签到失败</li>
      <li><span class="day-cell is-none" aria-hidden="true" />无记录</li>
    </ul>
    <div class="reward-distribution__scroll">
      <table class="reward-distribution__table">
        <thead>
          <tr>
            <th scope="col"><span class="sr-only">月份</span></th>
            <th v-for="day in DAYS" :key="day" scope="col" :class="dayTick(day)">
              <span class="day-label">{{ day }}</span>
            </th>
            <th scope="col" class="reward-distribution__total">合计</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="month in distribution.months" :key="month.month">
            <th scope="row">{{ month.label }}</th>
            <td v-for="(cell, index) in month.cells" :key="index">
              <span
                v-if="visible(cell)"
                class="day-cell"
                :class="`is-${cell.state}`"
                role="img"
                :aria-label="cellLabel(cell)"
                :data-tip="cellLabel(cell)"
              />
            </td>
            <td class="reward-distribution__total">
              {{ month.total ? number(month.total) : '—' }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<style scoped>
.reward-distribution {
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px solid var(--mower-divider);
}
.reward-distribution__header {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 2px 12px;
}
.reward-distribution h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
}
.reward-distribution__header p {
  margin: 0;
  color: var(--mower-text-muted);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
.reward-distribution__header strong {
  color: var(--mower-text);
  font-weight: 650;
}
.reward-distribution__legend {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 14px;
  margin: 8px 0 6px;
  padding: 0;
  color: var(--mower-text-muted);
  font-size: 12px;
  list-style: none;
}
.reward-distribution__legend li {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.reward-distribution__legend .day-cell {
  width: 11px;
}
.reward-distribution__scroll {
  overflow-x: auto;
  scrollbar-width: thin;
}
/* 每行一个月、每列是当月第几天，签到按月重置，同一种奖励在各月的位置可以直接对照。 */
.reward-distribution__table {
  width: 100%;
  min-width: 430px;
  border-collapse: separate;
  border-spacing: 2px;
  table-layout: fixed;
  font-variant-numeric: tabular-nums;
}
.reward-distribution__table th {
  color: var(--mower-text-muted);
  font-size: 10px;
  font-weight: 500;
  text-align: center;
}
.reward-distribution__table thead th:first-child,
.reward-distribution__table tbody th {
  width: 54px;
  padding-right: 4px;
  font-size: 12px;
  text-align: right;
  white-space: nowrap;
}
.reward-distribution__table th.is-quiet {
  color: transparent;
}
.reward-distribution__table td {
  padding: 0;
}
.reward-distribution__table .reward-distribution__total {
  width: 58px;
  padding-left: 6px;
  color: var(--mower-text);
  font-size: 12px;
  text-align: right;
  white-space: nowrap;
}
.reward-distribution__table thead .reward-distribution__total {
  color: var(--mower-text-muted);
}
.day-cell {
  display: block;
  box-sizing: border-box;
  aspect-ratio: 1;
  border-radius: 3px;
}
.day-cell.is-got {
  background: var(--mower-primary);
}
.day-cell.is-signed {
  background: color-mix(in srgb, var(--mower-text) 13%, transparent);
}
/* 失败用斜纹加描边，不只靠颜色和获得区分。 */
.day-cell.is-failed {
  border: 1px solid var(--mower-error);
  background: repeating-linear-gradient(
    135deg,
    color-mix(in srgb, var(--mower-error) 55%, transparent) 0 2px,
    transparent 2px 4px
  );
}
.day-cell.is-none {
  border: 1px dashed color-mix(in srgb, var(--mower-text) 34%, transparent);
}
.day-cell.is-unknown {
  border: 1px solid color-mix(in srgb, var(--mower-text) 34%, transparent);
  background: color-mix(in srgb, var(--mower-text) 8%, transparent);
}
/* 在窄屏保留整个月的对应关系，日期只在每五天的刻度上显示。 */
@container main-content (max-width: 500px) {
  .reward-distribution__table {
    min-width: 170px;
    border-spacing: 1px 3px;
  }
  .reward-distribution__table th {
    padding: 0;
  }
  .reward-distribution__table thead th:first-child,
  .reward-distribution__table tbody th {
    width: 3.4em;
    padding-right: 5px;
    white-space: normal;
    line-height: 1.3;
    font-size: 11px;
  }
  .day-label {
    display: grid;
    justify-content: center;
    white-space: nowrap;
  }
  .reward-distribution__table .reward-distribution__total {
    width: 5em;
    padding-left: 2px;
    font-size: 11px;
  }
  .reward-distribution__table .day-cell {
    height: 15px;
    aspect-ratio: auto;
    border-radius: 2px;
  }
}

/* 放大界面后，五天的间隔可能只够放下两位数。保留月初和每十天的刻度。 */
@container main-content (max-width: 250px) {
  .reward-distribution__table th.is-minor {
    color: transparent;
  }
  .reward-distribution__table thead th:first-child,
  .reward-distribution__table tbody th {
    padding-right: 2px;
  }
  .reward-distribution__table .reward-distribution__total {
    width: 4.4em;
  }
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  white-space: nowrap;
}
</style>
