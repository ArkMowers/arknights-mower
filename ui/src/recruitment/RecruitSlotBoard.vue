<script>
export { slotTiming } from './slotTiming'
</script>

<script setup>
import RecruitPotential from './RecruitPotential.vue'
import RecruitStars from './RecruitStars.vue'
import { currentSlots } from './liveSlots'
import { slotTiming } from './slotTiming'
import { formatTime } from './overview'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { NButton } from 'naive-ui'
import RecruitSlotMark from './RecruitSlotMark.vue'
import { analyzeSlotPool } from './calculator'
import {
  clockTime,
  dialText,
  durationText as formatSlotDuration,
  rareTagStyle,
  starColor
} from './format'
import { slotStates } from './overview'
import { isRareTag } from './tags'

const props = defineProps({
  slots: { type: Array, default: () => [] },
  manualItems: { type: Array, default: () => [] },
  poolRoster: { type: Object, default: () => ({}) }
})

const emit = defineEmits(['open-pending', 'simulate-tags'])

const now = ref(Math.floor(Date.now() / 1000))
const brokenImages = ref(new Set())
let ticker = null

onMounted(() => {
  ticker = setInterval(() => {
    now.value = Math.floor(Date.now() / 1000)
  }, 1000)
})

onBeforeUnmount(() => {
  if (ticker) clearInterval(ticker)
  ticker = null
})

const board = computed(() =>
  currentSlots(props, props.manualItems).map(
    ({ slot, source: row, snapshot, pending, tags, selected, minutes, forecast }) => {
      const rawState = Object.hasOwn(slotStates, row.state) ? row.state : 'unknown'
      const state = slotStates[rawState]
      const queued = pending?.status === 'queued'
      const lastResult =
        row?.last_result && typeof row.last_result === 'object' && row.last_result.name
          ? row.last_result
          : null
      const durationText =
        Number.isInteger(minutes) && minutes > 0 ? formatSlotDuration(minutes) : ''
      const poolAnalysis =
        queued || forecast || (rawState === 'locked' && !pending)
          ? null
          : analyzeSlotPool(snapshot, props.poolRoster)

      return {
        slot,
        rawState,
        state,
        queued,
        expectedStar: pending?.expected_star,
        bookmark: pending ? (queued ? '等待执行' : '选择标签') : '',
        durationText,
        tags,
        displayTags: selected ?? forecast?.selected_tags ?? [],
        lastResult,
        source: row,
        poolAnalysis
      }
    }
  )
)

const timings = computed(() => board.value.map((row) => slotTiming(row.source, now.value)))

// 已提交选择、招募中和待收取的公招位只显示所选标签。其余公招位显示整组标签。
function slotTags(row) {
  if (
    row.queued ||
    (!row.bookmark && (row.rawState === 'recruiting' || row.rawState === 'completed'))
  ) {
    return row.displayTags.map((name) => ({ name, pick: true, rare: isRareTag(name) }))
  }
  if (row.rawState === 'locked' && !row.bookmark) return []
  // 有最佳组合时，组合外的标签用浅色字；没有可计算的组合时全部标签正常显示。
  const picks = new Set(row.poolAnalysis?.comboTags || [])
  return row.tags.map((name) => ({
    name,
    pick: picks.size === 0 || picks.has(name),
    rare: isRareTag(name)
  }))
}

// 只标出保底四星及以上或包含支援机械的组合。
function notableGuarantee(analysis) {
  return Boolean(analysis) && (analysis.guaranteedStars >= 4 || analysis.guaranteedStars === 1)
}

// 状态与主要读数重复时只显示一次。
function viewOf(row, timing) {
  const analysis = row.poolAnalysis
  const notable = notableGuarantee(analysis)
  const color = notable ? starColor(analysis.guaranteedStars) : null
  const view = {
    tone: row.bookmark ? (row.queued ? 'queued' : 'pending') : row.rawState,
    label: row.bookmark ? '' : row.state.label,
    main: '',
    mainIsText: false,
    mainStars: null,
    mainColor: null,
    spokenMain: '',
    progress: null,
    note: '',
    tags: slotTags(row),
    badge: '',
    badgeColor: color,
    candidates: notable ? analysis.candidates || [] : [],
    extraCount: notable ? analysis.extraCount || 0 : 0
  }
  if (row.queued) {
    view.main = row.expectedStar ? `${row.expectedStar}★ 组合` : '已选标签'
    view.mainStars = row.expectedStar
    view.mainIsText = !row.expectedStar
    view.mainColor = row.expectedStar ? starColor(row.expectedStar) : null
    return view
  }
  if (row.rawState === 'recruiting' && !row.bookmark) {
    const remaining = timing.remaining
    view.main = remaining === null ? '—' : dialText(remaining)
    view.spokenMain = remaining === null ? '' : `剩余 ${view.main}`
    view.progress = timing.progress
    view.note =
      remaining === 0
        ? '预计已完成'
        : timing.finish !== null
          ? `预计 ${clockTime(timing.finish)} 完成`
          : ''
    view.badge = notable ? analysis.badge : ''
    return view
  }
  if (row.rawState === 'completed' && !row.bookmark) {
    view.main = row.state.label
    view.mainIsText = true
    view.label = ''
    view.progress = 100
    view.note = '待收取'
    view.badge = notable ? analysis.badge : ''
    return view
  }
  if (row.rawState === 'locked' && !row.bookmark) {
    view.main = row.state.label
    view.mainIsText = true
    view.label = ''
    return view
  }
  if (row.rawState === 'unknown' && !row.bookmark) {
    view.main = '—'
    return view
  }
  if (notable) {
    view.mainStars = analysis.guaranteedStars
    view.main = analysis.badge
    view.mainColor = color
  } else if (row.bookmark) {
    view.mainStars = analysis?.guaranteedStars
    view.main = analysis?.badge || '—'
    view.mainIsText = Boolean(analysis?.badge)
  } else {
    view.main = row.state.label
    view.mainIsText = true
    view.label = ''
  }
  return view
}

const views = computed(() => board.value.map((row, index) => viewOf(row, timings.value[index])))

function imageBroken(key) {
  return brokenImages.value.has(key)
}

function markBroken(key) {
  if (!key || brokenImages.value.has(key)) return
  brokenImages.value = new Set([...brokenImages.value, key])
}

function initialOf(name) {
  return typeof name === 'string' && name ? name.slice(0, 1).toUpperCase() : '?'
}

function slotLabel(slot) {
  return `${slot} 号公招位`
}

function actionLabel(row, view) {
  return [slotLabel(row.slot), row.bookmark, view.main === '—' ? '' : view.main]
    .filter(Boolean)
    .join('，')
}

// 悬停可查看观察时间、招募时长、保底说明和上次招募结果。
function statusTip(row, timing) {
  const lines = []
  if (row.bookmark) {
    if (Number.isFinite(row.source?.observed_at)) {
      lines.push(`上次记录于 ${formatTime(row.source.observed_at)} · ${row.state.label}`)
    }
  } else {
    const counting = row.rawState === 'recruiting' && timing.remaining > 0
    if (row.rawState !== 'available' && !counting) lines.push(timing.text)
    if (timing.note) lines.push(timing.note)
  }
  if (row.durationText) lines.push('招募时长 ' + row.durationText)
  if (row.poolAnalysis?.note) lines.push(row.poolAnalysis.note)
  if (row.lastResult) lines.push(lastResultTip(row.lastResult))
  return lines.join('\n')
}

function candidateTip(candidate) {
  if (candidate.unowned) return `${candidate.name}（未持有）`
  if (candidate.fullPotential) return `${candidate.name}（满潜）`
  if (Number.isInteger(candidate.potential)) return `${candidate.name}（${candidate.potential}潜）`
  return candidate.name
}

function lastResultTip(result) {
  return `上次获得「${result.name}」${result.stars ? `（${result.stars}★）` : ''}`
}
</script>

<template>
  <ol class="rc-surface rc-rows slots">
    <li
      v-for="(row, index) in board"
      :key="row.slot"
      class="slot"
      :class="`is-${views[index].tone}`"
      :data-slot="row.slot"
      tabindex="-1"
    >
      <div class="slot__identity">
        <RecruitSlotMark :number="row.slot" :done="views[index].tone === 'completed'" />
        <p class="slot__head" :data-tip="statusTip(row, timings[index]) || null">
          <span class="rc-sr">{{ slotLabel(row.slot) }}</span>
          <span v-if="views[index].label" class="slot__state">{{ views[index].label }}</span>
        </p>
      </div>
      <div class="slot__status">
        <p
          class="rc-figure slot__value"
          :class="{ 'is-text': views[index].mainIsText }"
          :style="views[index].mainColor ? { color: views[index].mainColor } : null"
          :data-tip="statusTip(row, timings[index]) || null"
        >
          <template v-if="views[index].spokenMain"
            ><span class="rc-sr">{{ views[index].spokenMain }}</span
            ><span aria-hidden="true">{{ views[index].main }}</span></template
          >
          <span v-else-if="views[index].mainStars" class="slot__tier" :data-tip="views[index].main"
            ><RecruitStars :stars="views[index].mainStars" />
            {{ views[index].main.replace(/^\d★ /, '') }}</span
          >
          <template v-else>{{ views[index].main }}</template>
        </p>

        <div v-if="views[index].note" class="slot__note">
          <span>{{ views[index].note }}</span>
        </div>
        <span v-if="views[index].progress !== null" class="rc-bar is-accent" aria-hidden="true"
          ><i :style="{ width: views[index].progress + '%' }"
        /></span>
        <n-button
          v-if="row.bookmark"
          class="slot__action"
          size="small"
          secondary
          :type="row.queued ? 'primary' : 'warning'"
          :aria-label="actionLabel(row, views[index])"
          @click="emit('open-pending', row.slot)"
        >
          {{ row.bookmark }}
        </n-button>
      </div>
      <div
        v-if="views[index].tags.length || views[index].badge || views[index].candidates.length"
        class="slot__details"
      >
        <ul v-if="views[index].tags.length" class="rc-chips slot__tags" aria-label="标签">
          <li
            v-for="tag in views[index].tags"
            :key="tag.name"
            class="rc-chip"
            :class="{ 'is-dim': !tag.pick, 'is-rare': tag.rare }"
            :style="rareTagStyle(tag.name)"
            :data-tip="tag.rare ? tag.name + '（稀有标签）' : null"
          >
            {{ tag.name }}
          </li>
        </ul>

        <div v-if="views[index].badge || views[index].candidates.length" class="slot__pool">
          <strong
            v-if="views[index].badge"
            class="slot__badge"
            :style="{ color: views[index].badgeColor }"
            :data-tip="views[index].badge"
            ><RecruitStars :stars="row.poolAnalysis.guaranteedStars" />
            {{ views[index].badge.replace(/^\d★ /, '') }}</strong
          >
          <ul
            v-if="views[index].candidates.length"
            class="slot__faces"
            aria-label="符合保底星级的干员"
          >
            <li
              v-for="candidate in views[index].candidates"
              :key="candidate.charId"
              class="rc-portrait"
              :data-tip="candidateTip(candidate)"
            >
              <span class="rc-avatar rc-art">
                <img
                  v-if="!imageBroken('pool:' + candidate.name)"
                  :src="candidate.avatar"
                  alt=""
                  loading="lazy"
                  @error="markBroken('pool:' + candidate.name)"
                />
                <span v-else>{{ initialOf(candidate.name) }}</span>
              </span>
              <RecruitPotential :level="candidate.potential" :unowned="candidate.unowned" />
              <span class="rc-sr">{{ candidate.name }}</span>
            </li>
            <li
              v-if="views[index].extraCount"
              class="slot__more"
              :data-tip="`另有 ${views[index].extraCount} 位干员`"
            >
              +{{ views[index].extraCount }}
            </li>
          </ul>
        </div>
      </div>
      <span v-else-if="row.rawState === 'locked' && !row.bookmark" class="slot__hint rc-note"
        >升级人力办公室后解锁</span
      >
      <button
        v-if="row.tags.length"
        type="button"
        class="rc-link slot__calc"
        data-tip="查看这组标签可能获得的干员"
        :aria-label="`将 ${slotLabel(row.slot)}的标签导入公招计算`"
        @click="emit('simulate-tags', { slot: row.slot, tags: row.tags })"
      >
        公招计算
      </button>
    </li>
  </ol>
</template>

<style scoped>
.slots {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  grid-auto-columns: minmax(0, 1fr);
  container: slot-board / inline-size;
}
.slot {
  display: grid;
  position: relative;
  isolation: isolate;
  overflow: hidden;
  grid-template-columns: minmax(126px, 0.8fr) minmax(0, 1.45fr);
  align-items: center;
  gap: 6px 18px;
  min-height: 148px;
  padding: 18px var(--rc-panel-pad);
  box-shadow:
    1px 0 0 var(--rc-line),
    0 1px 0 var(--rc-line);
  border: none;
}
.slot.is-completed {
  background: color-mix(in srgb, var(--rc-accent-fill) 45%, transparent);
}
.slot:focus-visible {
  outline: 2px solid var(--rc-accent);
  outline-offset: -2px;
}
.slot.is-pending {
  background: color-mix(in srgb, var(--rc-warn-fill) 45%, transparent);
}

.slot.is-locked,
.slot.is-unknown {
  color: var(--rc-muted);
  background: color-mix(in srgb, var(--rc-fill) 55%, transparent);
}
.slot__identity {
  --num-size: 98px;
  align-self: end;
}
.slot__identity :deep(svg) {
  z-index: -1;
}
.slot__status {
  grid-column: 1;
  align-self: start;
}
.slot__identity:not(:has(.slot__state)) {
  display: contents;
}
.slot__identity:not(:has(.slot__state)) + .slot__status {
  grid-row: 1/3;
  align-self: center;
}
.is-completed .slot__identity,
.is-recruiting .slot__identity,
.is-queued .slot__identity {
  --number-color: var(--rc-accent-ink);
}
.is-pending .slot__identity {
  --number-color: var(--rc-warn-ink);
}
.slot__head {
  margin: 0;
}
.slot__state {
  font-size: 14px;
  font-weight: 600;
  color: var(--rc-ink);
}

.slot__note {
  color: var(--rc-muted);
  font-size: 12px;
}

.slot__value {
  display: block;
  margin: 0;
  font-size: 27px;
  line-height: 32px;
}

.slot__value.is-text {
  color: inherit;
  font-size: 21px;
  font-weight: 650;
}

.slot.is-completed .slot__value {
  color: var(--rc-accent-ink);
}

.slot__status .rc-bar {
  width: min(100%, 156px);
  height: 4px;
  margin-top: 5px;
}

.slot__details,
.slot__hint {
  grid-column: 2;
  grid-row: 1/3;
}
.slot__details {
  align-self: end;
  grid-row: 1;
  display: grid;
  gap: 8px;
}

.slot__tags {
  gap: 5px;
}

.slot__tags .rc-chip {
  height: 24px;
  padding: 0 8px;
  font-size: 12px;
}

.slot__pool {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
  padding-bottom: 5px;
}

.slot__status:has(.slot__action) {
  display: flex;
  flex-direction: column;
  align-items: start;
  gap: 6px;
}

.slot__calc {
  grid-column: 2;
  grid-row: 2;
  align-self: start;
  justify-self: start;
}

.slot__tier {
  font-size: 15px;
  white-space: nowrap;
}
.slot__tier,
.slot__badge {
  --star-size: 16px;
}
.slot__badge {
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
}

.slot__faces {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.slot__faces li {
  --potential-size: 17px;
}
.slot__faces {
  --art-size: 40px;
}
.slot__more {
  color: var(--rc-muted);
  font-size: 13px;
}
@container slot-board (min-width:760px) {
  .slot:nth-child(odd) {
    grid-column: 1;
  }
  .slot:nth-child(even) {
    grid-column: 2;
  }
}
@container slot-board (max-width:425px) {
  .slot {
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 7px;
  }
  .slot__identity:not(:has(.slot__state)) + .slot__status {
    grid-row: auto;
  }
  .slot__details,
  .slot__hint {
    grid-column: 1/-1;
    grid-row: auto;
  }
  .slot__calc {
    grid-row: 1;
    grid-column: 2;
    align-self: center;
  }
  .slot__status:has(.slot__action) {
    flex-direction: row;
    flex-wrap: wrap;
    align-items: center;
    grid-column: 1/-1;
  }
}
</style>
