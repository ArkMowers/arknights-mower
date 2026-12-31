<script setup>
import RecruitSlotMark from './RecruitSlotMark.vue'
import RecruitTags from './RecruitTags.vue'
import RecruitStars from './RecruitStars.vue'
import { computed } from 'vue'
import { DASH, countText, formatDuration, rateText } from './format'

const props = defineProps({
  section: { type: String, required: true },
  stats: { type: Object, required: true }
})
defineEmits(['slots', 'simulate-tags', 'tag', 'hires'])

function timeText(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return DASH
  if (seconds === 0) return '0 分'
  if (seconds < 60) return '不足 1 分'
  return formatDuration(Math.round(seconds / 60))
}

const usage = computed(() => props.stats.slot_usage)
const slots = computed(() =>
  (usage.value?.slots || []).filter(
    (row) => !props.stats.filters?.slot || row.slot === props.stats.filters.slot
  )
)
const drops = computed(() =>
  (props.stats.tags || [])
    .filter((row) => row.drop_exposures > 0)
    .toSorted(
      (a, b) =>
        b.suspected_dropped_count - a.suspected_dropped_count || b.drop_exposures - a.drop_exposures
    )
)

const measures = computed(() => {
  const { guarantees: g, outcomes: o, summary, refresh: r } = props.stats
  const fraction = (value, total, unit) =>
    total ? `${countText(value)} / ${countText(total)} ${unit}` : '暂无可供比较的记录'
  switch (props.section) {
    case 'quality':
      return [
        [
          '四星及以上保底率',
          rateText(summary.four_plus_rate),
          fraction(g.four_plus_groups, g.known_groups, '组')
        ],
        [
          '五星及以上保底率',
          rateText(summary.five_plus_rate),
          fraction(g.five_plus_groups, g.known_groups, '组')
        ],
        [
          '保底低于四星时获得四星',
          rateText(o.no_guarantee_four_rate),
          fraction(o.no_guarantee_four, o.non_guarantee_samples, '次')
        ],
        [
          '保底低于四星时获得五星',
          rateText(o.no_guarantee_five_rate),
          fraction(o.no_guarantee_five, o.non_guarantee_samples, '次')
        ]
      ]
    case 'refresh':
      return [
        ['刷新次数', countText(r.confirmed), `其中 ${countText(r.paired)} 次可比较保底星级`],
        ['保底星级提升比例', rateText(r.improved_rate), fraction(r.improved, r.paired, '次')],
        [
          '刷新后四星及以上保底率',
          rateText(r.four_plus_after_rate),
          fraction(r.four_plus_after, r.after_guarantee_samples, '次')
        ],
        [
          '刷新后出现「高级资深干员」',
          rateText(r.top_after_rate),
          fraction(r.top_after, r.after_tags_samples, '次')
        ]
      ]
    case 'drops':
      return [
        [
          '疑似掉标签比例',
          rateText(o.suspected_drop_rate),
          fraction(o.suspected_drop_results, o.drop_eligible_results, '次')
        ],
        [
          '干员星级低于保底',
          countText(o.below_guarantee),
          `共 ${countText(o.expected_known_results)} 次招募有保底星级记录`
        ]
      ]
    default:
      return []
  }
})
</script>

<template>
  <div class="rc-stack">
    <header v-if="section === 'refresh'" class="rc-panel-head">
      <h2>刷新前后</h2>
      <span class="rc-note" v-if="stats.refresh.paired">
        保底提升 {{ countText(stats.refresh.improved) }} 次，持平
        {{ countText(stats.refresh.equal) }} 次，下降 {{ countText(stats.refresh.decreased) }} 次
      </span>
    </header>
    <section v-if="measures.length" class="rc-group">
      <dl class="rc-surface rc-cells">
        <div v-for="[label, value, note] in measures" :key="label">
          <dt class="rc-label">{{ label }}</dt>
          <dd class="rc-figure">{{ value }}</dd>
          <dd class="rc-note">{{ note }}</dd>
        </div>
      </dl>
      <p v-if="section === 'quality'" class="rc-group__foot">
        保底率只统计已知保底星级的标签组，每组取最高保底星级。招募结果按实际选择的组合统计。
      </p>
      <p v-if="section === 'refresh'" class="rc-group__foot">
        只有刷新前后都能确定保底星级，才能判断是否提升。标签出现率只统计刷新后识别完整的标签组。
      </p>
      <p v-if="section === 'drops'" class="rc-group__foot">
        获得的干员不符合所选标签时，记为疑似掉标签。识别错误也可能导致这种情况。
      </p>
    </section>

    <section v-if="section === 'quality'" class="rc-group">
      <header class="rc-group__head">
        <h3 class="rc-group__title">四星及以上保底组合</h3>
        <button type="button" class="rc-link rc-group__tools" @click="$emit('hires')">
          查看招募结果
        </button>
      </header>
      <ol v-if="stats.guarantees.dependencies.length" class="rc-surface rows">
        <li v-for="(combo, index) in stats.guarantees.dependencies" :key="index">
          <div class="combination">
            <RecruitStars :stars="combo.stars" />
            <RecruitTags :tags="combo.tags" />
            <p class="rc-note">
              出现 {{ countText(combo.count) }} 次 · 选用 {{ countText(combo.selected_count) }} 次
            </p>
          </div>
          <button type="button" class="rc-link" @click="$emit('simulate-tags', combo.tags)">
            计算标签组合
          </button>
        </li>
      </ol>
      <p v-else class="rc-surface rc-empty">所选范围内暂无四星及以上的保底组合记录。</p>
      <p v-if="stats.guarantees.dependencies_truncated" class="rc-group__foot">
        这里只显示其中 {{ stats.guarantees.dependencies.length }} 种组合。
      </p>
    </section>

    <section v-else-if="section === 'refresh'" class="rc-group">
      <header class="rc-group__head">
        <h3 class="rc-group__title">刷新次数的恢复与消耗</h3>
        <button type="button" class="rc-link rc-group__tools" @click="$emit('slots')">
          查看剩余次数
        </button>
      </header>
      <dl class="rc-surface rc-cells">
        <div>
          <dt class="rc-label">累计恢复</dt>
          <dd class="rc-figure">{{ countText(stats.office?.recovered_count) }}<small>次</small></dd>
          <dd class="rc-note">所有公招位共使用 {{ countText(stats.office?.spent_count) }} 次</dd>
        </div>
        <div>
          <dt class="rc-label">刷新次数已满的总时长</dt>
          <dd class="rc-figure">{{ timeText(stats.office?.estimated_full_seconds) }}</dd>
          <dd v-if="stats.office?.coverage?.estimated_intervals" class="rc-note">
            根据 {{ countText(stats.office.coverage.estimated_intervals) }} 段巡检记录估算
          </dd>
          <dd v-else class="rc-note">巡检记录不足，无法估算</dd>
        </div>
      </dl>
      <p class="rc-group__foot">所有公招位共用刷新次数。这里按所选时段统计，不受公招位筛选影响。</p>
    </section>

    <section v-else-if="section === 'drops'" class="rc-group">
      <header class="rc-group__head">
        <h3 class="rc-group__title">各标签与招募结果的对照</h3>
        <span class="rc-group__meta">不符次数 / 对照次数</span>
      </header>
      <ul v-if="drops.length" class="rc-surface rows">
        <li v-for="row in drops" :key="row.tag">
          <button type="button" class="rc-chip" @click="$emit('tag', row.tag)">
            {{ row.tag }}
          </button>
          <span class="count"
            >{{ countText(row.suspected_dropped_count) }} /
            {{ countText(row.drop_exposures) }}</span
          >
          <strong>{{ rateText(row.suspected_drop_rate) }}</strong>
        </li>
      </ul>
      <p v-else class="rc-empty rc-surface">暂无可与所选标签对照的招募结果。</p>
      <p class="rc-group__foot">一次招募可选择多个标签，同一条招募结果可能计入多行。</p>
    </section>

    <section v-else-if="section === 'usage'" class="rc-group">
      <header class="rc-group__head">
        <h3 class="rc-group__title">公招位使用率估算</h3>
        <span class="rc-group__meta">总体 {{ rateText(usage?.total?.utilization_rate) }}</span>
      </header>
      <ul v-if="slots.length" class="rc-surface usage-list">
        <li v-for="row in slots" :key="row.slot" class="usage">
          <RecruitSlotMark :number="row.slot" />
          <span class="rc-sr">{{ row.slot }} 号位</span>
          <strong>{{ rateText(row.utilization_rate) }}</strong>
          <div v-if="row.observed_seconds" class="usage__times">
            <span>招募 {{ timeText(row.recruiting_seconds) }}</span>
            <span>待收取 {{ timeText(row.completed_waiting_seconds) }}</span>
            <span>空闲 {{ timeText(row.available_seconds) }}</span>
            <span>合计 {{ timeText(row.observed_seconds) }}</span>
          </div>
          <p v-else class="rc-note">记录不足，暂时无法估算使用率。</p>
        </li>
      </ul>
      <p v-else class="rc-empty rc-surface">暂无公招位记录。</p>
      <p class="rc-group__foot">
        使用率为招募时长占已解锁时长的比例。仅计入相邻两次检查之间能确定公招位状态的时段。
      </p>
    </section>
  </div>
</template>
<style scoped>
.rc-cells dd {
  overflow-wrap: anywhere;
  margin-inline: 0;
}
.rows {
  list-style: none;
  margin: 0;
  padding: 0 var(--rc-pad);
}
.rows li {
  display: flex;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
}
.rows li {
  padding: 14px 0;
}
.rows li + li {
  border-top: 1px solid var(--rc-line);
}
.combination {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 12px;
}
.combination .rc-note {
  width: 100%;
}
.rc-stack .rc-group {
  box-shadow: none;
}
.rows .count {
  margin-left: auto;
  color: var(--rc-muted);
}
.rows .count + strong {
  min-width: 68px;
  text-align: right;
}
.rows p {
  margin: 4px 0 0;
}
.usage-list {
  margin: 0;
  list-style: none;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(420px, 100%), 1fr));
}
.usage {
  isolation: isolate;
  overflow: hidden;
  position: relative;
  display: flex;
  align-items: center;
  gap: 12px 20px;
  padding: 24px var(--rc-panel-pad);
  --num-size: 84px;
  --number-color: var(--rc-accent);
}
.usage :deep(.slot-number) {
  z-index: -1;
}
.usage strong {
  font-size: 28px;
  font-weight: 650;
  letter-spacing: -0.04em;
  min-width: 110px;
}
.usage__times {
  display: grid;
  flex: 1;
  gap: 6px;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  color: var(--rc-muted);
  font-size: 13px;
}
@container recruit-page (max-width:420px) {
  .usage {
    display: grid;
    gap: 10px;
  }
}
@container recruit-page (max-width:740px) {
  .rc-stack {
    gap: 10px;
  }
  .rc-cells {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .rc-cells > div {
    padding: 12px;
    box-shadow: inset 0 -1px 0 var(--rc-line);
  }
  .rc-cells .rc-label {
    text-wrap: balance;
    line-height: 1.4;
  }
  .combination .rc-chips {
    width: 100%;
  }
  .rows li {
    padding: 10px 0;
    gap: 8px;
  }
  .rows .rc-link {
    flex: none;
  }
}
@container recruit-page (max-width:355px) {
  .rc-cells .rc-figure {
    font-size: 18px;
  }
  .rc-cells > div {
    padding: 10px;
  }
}
</style>
