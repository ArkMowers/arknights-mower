<script setup>
import { computed, ref, watch } from 'vue'
import { publicAsset } from '@/utils/publicAsset'
import { clockTime, countdownText, dateText, itemIconUrl, shortTime, starColor } from './format'
import { isRareTag } from './tags'
import { forecastOperators, slotTagColor } from './liveSlots'
import RecruitSlotMark from './RecruitSlotMark.vue'
import RecruitPool from './RecruitPool.vue'
import RecruitStars from './RecruitStars.vue'
import RecruitPotential from './RecruitPotential.vue'
import { vTagEdges } from './tagEdges'

const props = defineProps({
  row: { type: Object, required: true },
  roster: Object,
  events: Array,
  limited: Boolean,
  allowRush: Boolean,
  allowHire: Boolean,
  target: String,
  over: Boolean
})
const emit = defineEmits([
  'details',
  'preview',
  'rush',
  'settings',
  'pick',
  'cancel-order',
  'calculate'
])
const showTime = ref(false),
  rushHover = ref(false)
const paused = ref(false),
  poolOpen = ref(false),
  index = ref(0),
  broken = ref(new Set())
const done = computed(() => props.row.status === 'completed')
const activity = computed(() => props.row.preview?.activity)
const running = computed(() => props.row.status === 'recruiting')
const locked = computed(() => props.row.status === 'locked')
const rare = computed(() => props.row.rare)
const waiting = computed(() => !!(props.row.preview || props.row.queued))
const undoLabel = computed(() => (props.row.preview ? '撤回' + undoName.value : '取消招募请求'))
const selected = computed(() => props.row.forecastTags)
const minutes = computed(() => props.row.forecastMinutes)
const predicting = computed(() => done.value || running.value || props.row.queued)
const operators = computed(() =>
  predicting.value
    ? forecastOperators(selected.value, minutes.value, props.roster, props.events)
    : []
)
const minimumStars = computed(() => operators.value[0]?.stars)
const covers = computed(() => operators.value.filter((op) => op.stars === minimumStars.value))
const operator = computed(() =>
  covers.value.length ? covers.value[index.value % covers.value.length] : null
)
const targetHover = ref(false)
const targeting = computed(() => props.target && (props.over || targetHover.value))
const refreshing = computed(() => !!props.row.preview?.refresh || props.target === 'refresh')
const undoName = computed(() =>
  props.row.preview?.check
    ? '检查'
    : props.row.preview?.rush
      ? '加急'
      : props.row.preview?.hire
        ? '招募'
        : props.row.preview?.refresh
          ? '刷新'
          : '收取'
)
const partial = computed(
  () => props.row.needsCheck && props.row.status === 'available' && props.row.tags.length > 0
)
const tags = computed(() =>
  predicting.value
    ? props.row.selected
    : props.row.canStart || partial.value || refreshing.value
      ? props.row.tags
      : null
)
const fast = computed(
  () =>
    props.row.preview?.rush ||
    (props.allowRush &&
      (props.target ? targeting.value && props.target === 'rush' : rushHover.value))
)
const collected = computed(() => props.row.preview?.collect)
const canCollect = computed(() => done.value && !props.row.preview)
const retryCheck = computed(
  () => props.row.issue && props.row.needsCheck && props.row.status === 'unknown'
)
const accent = computed(() =>
  refreshing.value
    ? 'var(--office-blue)'
    : !props.target && rare.value
      ? slotTagColor(rare.value)
      : 'var(--rc-accent-ink)'
)
const progress = computed(() =>
  done.value || (running.value && fast.value)
    ? 100
    : running.value
      ? props.row.timing.progress
      : null
)
const canEdit = computed(() => props.row.canStart && (!!props.row.pending || props.allowHire))
const clock = computed(
  () =>
    props.target !== 'check' &&
    running.value &&
    props.row.timing.remaining > 0 &&
    !props.row.preview
)
const finish = computed(() => (clock.value ? clockTime(props.row.timing.finish, true) : ''))
const title = computed(() => {
  const row = props.row
  if (activity.value) return activity.value.title
  if (row.preview?.check || props.target === 'check' || retryCheck.value) return '检查公招位'
  if (refreshing.value) return '刷新标签'
  if (collected.value) return '收取干员'
  if (fast.value && running.value) return '立即完成'
  if (row.queued) return '开始招募'
  if (done.value) return row.estimated ? '预计已完成' : '招募完成'
  if (running.value) {
    if (row.timing.remaining === null) return '招募中'
    return showTime.value ? finish.value : countdownText(row.timing.remaining)
  }
  if (partial.value) return '标签未识别完整'
  if (canEdit.value && (showTime.value || targeting.value)) return '选择标签'
  if (row.canStart && (rare.value || row.pending)) return '手动选择标签'
  return { locked: '未解锁', available: '空闲' }[row.status] || '暂无记录'
})
const stateKey = computed(() => {
  if (activity.value) return activity.value.title
  if (fast.value && running.value) return 'rush'
  if (clock.value) return 'clock'
  return title.value
})
const caption = computed(() => {
  const row = props.row
  if (row.preview?.running) return 'Mower 执行中'
  if (row.preview || row.queued) return '等待 Mower 执行'
  if (row.estimated) return shortTime(row.timing.finish)
  if (running.value) {
    if (row.timing.remaining === null) return '暂无预计完成时间'
    if (!showTime.value || fast.value || !clock.value) return '招募中'
    const now = row.timing.finish - row.timing.remaining
    return dateText(row.timing.finish) === dateText(now + 86400) ? '明天完成' : '预计完成'
  }
  return ''
})
watch(
  () => props.row.key,
  () => {
    // 未选标签时错开起始头像，轮播只展示最低星级。
    index.value = selected.value?.length === 0 ? props.row.slot - 1 : 0
  },
  { immediate: true }
)
// 由面板按公招位顺序轮播，切换时优先避开其他位置正在展示的干员。
function rotate(visible) {
  if (
    covers.value.length < 2 ||
    props.row.preview?.rush ||
    !(done.value || props.row.queued || running.value)
  )
    return false
  const pool = covers.value
  for (let step = 1; step < pool.length; step++) {
    const next = (index.value + step) % pool.length
    if (!visible.has(pool[next].charId)) {
      index.value = next
      return true
    }
  }
  index.value = (index.value + 1) % pool.length
  return true
}
defineExpose({
  rotate,
  slot: computed(() => props.row.slot),
  displayed: computed(() => operator.value?.charId),
  interacting: computed(() => paused.value || poolOpen.value || showTime.value || targeting.value)
})

function resetHover() {
  targetHover.value = false
  rushHover.value = false
  showTime.value = false
}
watch([() => props.row.key, () => props.row.canRush, () => props.target], resetHover)
function action() {
  if (retryCheck.value) emit('preview', 'check')
  else if (canCollect.value) emit('preview', 'collect')
  else if (clock.value) showTime.value = !showTime.value
  else emit('details')
}
</script>
<template>
  <article
    class="live-slot"
    :class="{
      ready: done,
      waiting,
      executing: activity,
      idle: row.canStart,
      peek: showTime || targeting,
      quiet: locked || row.status === 'unknown',
      rare,
      over: targeting,
      refreshing,
      queued: row.queued,
      forecast: operator
    }"
    :style="{ '--accent': accent, '--forecast-color': starColor(minimumStars) }"
    :data-slot="row.slot"
    :aria-label="row.slot + ' 号公招位'"
    @pointerenter="(row.queued || canEdit) && $event.pointerType === 'mouse' && (showTime = true)"
    @pointerleave="resetHover"
  >
    <RecruitSlotMark :number="row.slot" :done="done" />
    <span class="rc-sr"
      ><strong class="live__name">{{ row.slot }} 号位</strong></span
    >
    <button
      class="open-slot"
      type="button"
      :aria-label="row.slot + ' 号位' + (canEdit ? '选择标签' : '招募详情')"
      :disabled="!!target"
      @click="emit('details')"
    />
    <Transition name="slot-shift" @before-leave="$event.inert = true">
      <div :key="waiting ? 'command' : 'observed'" class="slot-body" :inert="!!target">
        <div class="slot-text">
          <div
            class="status"
            @focusin="$event.target.matches(':focus-visible') && (showTime = true)"
            @focusout="!$event.currentTarget.contains($event.relatedTarget) && resetHover()"
          >
            <div v-if="row.canStart" class="threshold">
              <span
                v-if="row.issue && !target"
                class="slot-issue"
                role="status"
                :data-tip="row.issue"
                >{{ row.issue }}</span
              >
              <span v-else>
                <template v-if="rare"
                  >发现<strong :style="{ color: slotTagColor(rare) }"
                    >「{{ rare }}」</strong
                  ></template
                >
                <template v-else-if="limited">招聘许可已达三星招募阈值</template>
                <template v-else>已识别 {{ row.tags.length }} 个标签</template>
              </span>
              <span class="hint-actions">
                <button
                  type="button"
                  class="calculate"
                  :aria-label="'用 ' + row.slot + ' 号位的标签进行公招计算'"
                  @click="emit('calculate')"
                >
                  用这组标签计算
                </button>
                <button v-if="limited && !rare" type="button" @click="emit('settings', $event)">
                  打开公招设置
                </button>
              </span>
            </div>
            <Transition v-else name="switch">
              <span
                v-if="row.issue && !target"
                class="caption slot-issue"
                role="status"
                :data-tip="row.issue"
                >{{ row.issue }}</span
              >
              <span v-else-if="caption" :key="caption" class="caption">
                <img
                  v-if="activity"
                  :src="publicAsset('/favicon.ico')"
                  alt=""
                  width="18"
                  height="18"
                />
                {{ caption }}
              </span>
            </Transition>
            <div
              class="main"
              :class="{ timed: clock }"
              @pointerenter="running && $event.pointerType === 'mouse' && (showTime = true)"
              @pointerleave="running && $event.pointerType === 'mouse' && resetHover()"
            >
              <button
                type="button"
                class="live__row"
                :data-slot="row.slot"
                :class="{ digits: clock && !fast }"
                :aria-label="canCollect ? '收取干员' : undefined"
                @click="action"
              >
                <Transition name="switch" type="transition">
                  <span v-if="clock && !fast" key="clock" class="dial" :aria-label="title">
                    <template
                      v-for="(part, i) in countdownText(row.timing.remaining).split(':')"
                      :key="i"
                    >
                      <span v-if="i" aria-hidden="true">:</span>
                      <span class="pair" aria-hidden="true" :style="{ '--delay': i * 26 + 'ms' }">
                        <span>{{ part }}</span><span>{{ finish.split(':')[i] }}</span>
                      </span>
                    </template>
                  </span>
                  <span v-else :key="stateKey" class="live__state">{{ title }}</span>
                </Transition>
                <span v-if="canCollect" class="collect">收取干员</span>
              </button>
              <TransitionGroup name="permit">
                <img
                  v-if="row.queued && !row.preview?.hired && !row.preview?.rushed"
                  key="hire"
                  class="ticket"
                  :src="itemIconUrl('招聘许可')"
                  alt="招聘许可"
                  draggable="false"
                />
                <img
                  v-if="row.preview?.rush && !row.preview.rushed"
                  key="rush"
                  class="ticket"
                  :src="itemIconUrl('加急许可')"
                  alt="加急许可"
                  draggable="false"
                />
              </TransitionGroup>
              <button
                v-if="allowRush && (running || row.queued)"
                type="button"
                class="rush"
                :class="{ visible: showTime && !target }"
                :aria-label="row.queued ? '追加加急许可' : '使用加急许可'"
                :data-tip="row.queued ? '追加加急许可' : '使用加急许可'"
                @pointerenter="$event.pointerType === 'mouse' && (rushHover = true)"
                @pointerleave="rushHover = false"
                @focus="rushHover = true"
                @blur="rushHover = false"
                @click="emit('rush')"
              >
                <img :src="itemIconUrl('加急许可')" alt="" draggable="false" />
              </button>
              <button
                v-if="waiting && !row.preview?.running"
                type="button"
                class="undo"
                :aria-label="undoLabel"
                :data-tip="undoLabel"
                @click="row.preview ? emit('preview', 'undo') : emit('cancel-order')"
              >
                <svg
                  viewBox="0 0 24 24"
                  width="21"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2.1"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  aria-hidden="true"
                >
                  <path d="M10 5 4 11l6 6M5 11h9a6.5 6.5 0 0 1 6.5 6.5V19" />
                </svg>
              </button>
            </div>
          </div>
          <div v-if="activity" class="operation" role="status">
            <Transition name="switch" type="transition">
              <span :key="activity.detail">{{ activity.detail }}</span>
            </Transition>
          </div>
          <span v-if="locked" class="explain">{{ row.timing.text }}</span>
          <div
            v-if="running || progress !== null"
            class="track"
            :class="{ indeterminate: progress === null }"
            :data-tip="progress === null ? '招募中，尚未记录招募时长' : undefined"
            aria-hidden="true"
          >
            <span
              v-if="progress !== null"
              :style="{ transform: 'scaleX(' + progress / 100 + ')' }"
            />
            <span v-else />
          </div>
          <button
            v-if="tags?.length"
            type="button"
            v-tag-edges="tags.join()"
            class="slot-tags"
            :aria-label="
              row.slot +
              ' 号位，' +
              tags.join('、') +
              '，' +
              (row.canStart ? '选择标签' : '招募详情')
            "
            @click="emit('details')"
          >
            <span
              v-for="tag in tags"
              :key="tag"
              :class="{ special: isRareTag(tag) }"
              :style="{ color: slotTagColor(tag) }"
              >{{ tag }}</span
            >
          </button>
          <div v-else-if="tags" class="explain">未选标签</div>
        </div>
        <img
          v-if="canEdit && !refreshing"
          class="loose"
          :src="itemIconUrl('招聘许可')"
          alt="招聘许可"
          draggable="false"
        />
        <svg v-if="locked" class="lock" aria-hidden="true" viewBox="0 0 100 114">
          <path
            d="M25 52V34a25 25 0 0 1 50 0v18"
            fill="none"
            stroke="currentColor"
            stroke-width="11"
          />
          <path
            fill="currentColor"
            fill-rule="evenodd"
            d="M14 44H86Q91 44 91 49V103Q91 108 86 108H14Q9 108 9 103V49Q9 44 14 44M46 80a9 9 0 1 1 8 0l2 12H44Z"
          />
        </svg>
        <RecruitPool
          v-if="operator"
          class="portrait-button"
          :operators="operators"
          :tags="selected"
          :minutes="minutes"
          :aria-label="operator.name + '，查看所有可能获得的干员'"
          hover
          inspect
          :disabled="!!target"
          @inspect="emit('details')"
          @pointerenter="paused = $event.pointerType === 'mouse'"
          @pointerleave="paused = false"
          @pointercancel="paused = false"
          @visible="poolOpen = $event"
        >
          <Transition name="portrait-fade">
            <span class="portrait-content" :key="operator.charId">
              <span class="face rc-portrait">
                <img
                  v-if="!broken.has(operator.charId)"
                  :src="operator.avatar"
                  alt=""
                  class="art"
                  draggable="false"
                  @error="broken.add(operator.charId)"
                />
                <span v-else class="art">{{ operator.name[0] }}</span>
                <RecruitPotential :level="operator.potential" :unowned="operator.unowned" />
              </span>
              <strong>{{ operator.name }}</strong><RecruitStars :stars="operator.stars" />
            </span>
          </Transition>
        </RecruitPool>
      </div>
    </Transition>
    <button
      v-if="target"
      type="button"
      class="target"
      :data-target="row.slot"
      :aria-label="
        row.slot +
        ' 号位，' +
        { rush: '使用加急许可', refresh: '刷新标签', check: '检查公招位', hire: '选择标签' }[target]
      "
      @pointerenter="$event.pointerType === 'mouse' && (targetHover = true)"
      @pointerleave="targetHover = false"
      @focus="targetHover = $event.target.matches(':focus-visible')"
      @blur="targetHover = false"
      @click="emit('pick')"
    />
  </article>
</template>
<style scoped>
.live-slot {
  position: relative;
  isolation: isolate;
  display: flex;
  align-items: center;
  overflow: hidden;
  color: var(--rc-ink);
  background: var(--rc-panel);
  --number-color: var(--rc-ink);
  --num-size: 100px;
  --pad: clamp(11px, 3cqi, 21px);
  --size: clamp(18px, 3.9cqi, 25px);
  transition: background-color 0.25s;
}
.live-slot :deep(.slot-number) {
  z-index: -1;
  transition:
    transform 0.48s cubic-bezier(0.2, 0.82, 0.22, 1),
    opacity 0.32s,
    color 0.32s;
  transform: none;
  left: -3px;
  opacity: 0.095;
}
.live-slot :deep(.slot-seal) {
  color: var(--rc-accent-ink);
  z-index: -1;
  left: 27%;
  top: -4px;
  height: 104px;
  opacity: 0.13;
}
.live-slot.ready {
  --number-color: var(--rc-accent-ink);
  background: color-mix(in srgb, var(--rc-accent-ink) 5%, var(--rc-panel));
}
.live-slot.rare {
  --number-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 3%, var(--rc-panel));
}
.live-slot.forecast:not(.ready, .waiting, :has(.target)) {
  background: radial-gradient(
    ellipse 64% 95% at 85% 62%,
    color-mix(in srgb, var(--forecast-color) 16%, var(--rc-panel)),
    var(--rc-panel)
  );
}
.waiting {
  --number-color: var(--rc-accent-ink);
  background: color-mix(in srgb, var(--rc-accent-ink) 2%, var(--rc-panel));
}
.refreshing {
  --number-color: var(--office-blue);
  background: color-mix(in srgb, var(--office-blue) 4%, var(--rc-panel));
}
.live-slot.executing {
  background-color: color-mix(in srgb, var(--number-color) 9%, var(--rc-panel));
}
.live-slot.executing::before {
  content: '';
  position: absolute;
  inset: 0;
  pointer-events: none;
  background: linear-gradient(
    110deg,
    transparent 30%,
    color-mix(in srgb, var(--number-color) 8%, transparent) 50%,
    transparent 70%
  );
  background-size: 260% 100%;
  animation: working 2.7s ease-in-out infinite;
}
.executing .caption {
  display: flex;
  align-items: center;
  gap: 5px;
  color: var(--number-color);
  font-weight: 600;
}
.executing .caption img {
  filter: drop-shadow(0 1px 2px var(--number-color));
}
.operation {
  position: relative;
  color: var(--rc-ink);
  font-size: 12px;
  line-height: 1.45;
}
.operation span {
  display: inline-block;
  background: linear-gradient(
    105deg,
    var(--rc-ink) 34%,
    var(--number-color) 50%,
    var(--rc-ink) 66%
  );
  background-size: 230% 100%;
  background-clip: text;
  color: transparent;
  animation: working 2.1s ease-in-out infinite;
}
.executing .live__state {
  color: transparent;
  background: linear-gradient(
    105deg,
    var(--number-color) 34%,
    var(--rc-ink) 50%,
    var(--number-color) 66%
  );
  background-size: 230% 100%;
  background-clip: text;
  animation: working 2.1s ease-in-out infinite;
}
@keyframes working {
  from {
    background-position: 100% 0;
  }
  to {
    background-position: 0 0;
  }
}
@media (prefers-reduced-motion: reduce), (forced-colors: active) {
  .live-slot.executing::before,
  .operation span,
  .executing .live__state {
    animation: none;
    background: none;
    color: inherit;
  }
}
.live-slot button,
.live-slot :deep(.portrait-button) {
  border: none;
  background: none;
  padding: 0;
  color: inherit;
  cursor: pointer;
  font: inherit;
  text-align: left;
}
.live-slot .open-slot,
.live-slot .target {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  outline-offset: -4px;
}
.live-slot .target {
  z-index: 5;
}
.live-slot:has(.target) {
  background: color-mix(in srgb, var(--accent) 9%, var(--rc-panel));
}
.live-slot.idle:hover {
  background-color: color-mix(in srgb, var(--number-color) 7%, var(--rc-panel));
}
.live-slot.over:has(.target) {
  background: color-mix(in srgb, var(--accent) 18%, var(--rc-panel));
}
.live-slot:is(:hover, :has(:focus-visible)) :deep(.slot-number) {
  transform: translate(-3px, -3px) scale(0.77);
  opacity: 0.15;
}
.slot-body {
  display: flex;
  width: 100%;
  height: 100%;
  align-items: center;
  padding-inline: var(--pad);
  pointer-events: none;
}
.slot-shift-enter-active {
  transition:
    opacity 230ms 70ms,
    transform 380ms var(--rc-ease) 40ms;
}
.slot-shift-leave-active {
  position: absolute;
  inset: 0;
  transition:
    opacity 160ms,
    transform 230ms var(--rc-ease);
}
.slot-shift-enter-from {
  opacity: 0;
  transform: translateY(9px);
}
.slot-shift-leave-to {
  opacity: 0;
  transform: translateY(-7px);
}
.slot-shift-leave-to .undo {
  transform: translateX(-9px) rotate(-30deg) scale(0.7);
}
.slot-body button,
.slot-body a,
.slot-body :deep(.portrait-button) {
  pointer-events: auto;
}
.slot-text {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  width: 100%;
}
.forecast .slot-text {
  width: 68%;
}
.status {
  position: relative;
  max-width: 100%;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.caption,
.threshold,
.explain {
  color: var(--rc-muted);
  font-size: clamp(12px, 2cqi, 13px);
  line-height: 1.45;
}
.slot-issue {
  color: var(--rc-muted);
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  pointer-events: auto;
}
.threshold {
  display: grid;
  width: fit-content;
  pointer-events: auto;
}
.hint-actions {
  display: flex;
  align-items: center;
  gap: 14px;
  font-weight: 600;
}
.hint-actions button {
  white-space: nowrap;
}
@container recruit-live (min-width: 504px) and (max-width: 610px) {
  .hint-actions {
    gap: 8px;
    font-size: 12px;
  }
}
.slot-body .threshold:not(:hover, :has(:focus-visible)) .hint-actions,
.slot-body .threshold:not(:hover, :has(:focus-visible)) .hint-actions > * {
  pointer-events: none;
}
@media (hover: none) {
  .slot-body .threshold:not(:focus-within),
  .slot-body .threshold:not(:focus-within) .hint-actions > * {
    pointer-events: none;
  }
}
.threshold > span,
.collect {
  grid-area: 1/1;
}
.threshold > span,
.collect {
  transition:
    opacity 0.24s,
    transform 0.34s var(--rc-ease);
}
.threshold span + span,
.collect {
  opacity: 0;
  transform: translateY(75%) rotateX(-65deg);
  color: var(--rc-accent-ink);
}
.threshold:is(:hover, :has(:focus-visible)) > span:first-child,
.live__row:is(:hover, :focus-visible):has(.collect) .live__state {
  opacity: 0;
  transform: translateY(-80%) rotateX(65deg);
}
.threshold:is(:hover, :has(:focus-visible)) > span + span,
.live__row:is(:hover, :focus-visible) .collect {
  opacity: 1;
  transform: none;
}
.main {
  position: relative;
  display: flex;
  align-items: center;
  white-space: nowrap;
  gap: 3px;
}
.main .live__row {
  position: relative;
  display: grid;
  align-items: center;
  font-size: var(--size);
  line-height: 1.26;
  font-weight: 700;
  letter-spacing: -0.025em;
}
.main .live__row::after {
  content: '';
  position: absolute;
  inset: -4px 0;
}
.ready .live__row,
.peek .live__row,
.waiting .live__row {
  color: var(--rc-accent-ink);
}
.refreshing .live__row,
.refreshing .main .undo {
  color: var(--office-blue);
}
.refreshing .main .live__row {
  display: flex;
  align-items: center;
  gap: 7px;
}
.refreshing .live__row::before {
  content: '';
  width: 0.9em;
  height: 0.9em;
  flex: none;
  background: var(--refresh-icon);
  border-radius: 50%;
}
.live__state {
  grid-area: 1/1;
  transition:
    transform 0.4s var(--rc-ease),
    opacity 0.26s;
}
.ready:has(.live__row:hover) :deep(.slot-seal) {
  transform: rotate(-6deg) scale(1.1);
  opacity: 0.22;
}
.status:has(.timed) {
  pointer-events: auto;
}
.timed .live__row {
  overflow: hidden;
  perspective: 340px;
}
.main.timed {
  --dial-size: clamp(20px, 4.45cqi, 30px);
}
.main.timed .live__row {
  width: calc(4 * var(--dial-size));
  height: calc(1.26 * var(--dial-size));
}
.main .digits {
  font-size: var(--dial-size);
}
.main .dial {
  grid-area: 1/1;
}
.dial {
  display: flex;
  color: var(--rc-ink);
  transition: color 0.32s;
}
.peek .dial {
  color: var(--rc-accent-ink);
}
.pair {
  display: grid;
  perspective: 160px;
}
.pair span {
  grid-area: 1/1;
  backface-visibility: hidden;
  transition:
    transform 0.36s var(--rc-ease) var(--delay),
    opacity 0.27s var(--delay);
}
.pair span + span {
  transform: translateY(78%) rotateX(-72deg);
  opacity: 0;
}
.peek .pair span:first-child {
  transform: translateY(-78%) rotateX(72deg);
  opacity: 0;
}
.peek .pair span + span {
  transform: none;
  opacity: 1;
}

.track {
  width: clamp(112px, 19.4cqi, 133px);
  height: 4px;
  border-radius: 2px;
  background: var(--rc-line);
  overflow: hidden;
}
.track span {
  display: block;
  height: 100%;
  background: var(--slot-fill);
  transform-origin: left;
  transition: transform 0.46s var(--rc-ease);
}
.track.indeterminate span {
  width: 36%;
  border-radius: inherit;
  animation: searching 2.4s ease-in-out infinite alternate;
}
@keyframes searching {
  from {
    transform: translateX(0);
  }
  to {
    transform: translateX(178%);
  }
}
@media (prefers-reduced-motion: reduce) {
  .track.indeterminate span {
    animation: none;
    width: 100%;
    background: repeating-linear-gradient(90deg, var(--slot-fill) 0 6px, transparent 6px 10px);
  }
}
.ready .track {
  width: calc(var(--size) * 4);
  background: var(--rc-accent-ink);
}
.ready .track span {
  background: var(--rc-accent-ink);
}
.slot-tags {
  position: relative;
  display: flex;
  flex-wrap: wrap;
  gap: 4px 2px;
  min-width: 0;
  max-width: 100%;
  margin-top: 8px;
}
.idle .slot-tags,
.refreshing .slot-tags {
  max-width: 35cqi;
  margin-top: 10px;
}
.idle.rare .slot-tags {
  max-width: 31cqi;
}
.slot-tags span {
  padding: 2px clamp(6px, 1.25cqi, 9px);
  font-size: clamp(11px, 2cqi, 13px);
  line-height: 17px;
  color: white;
  background: var(--slot-tag);
  clip-path: polygon(var(--cut, 4px) 0, 100% 0, calc(100% - 4px) 100%, 0 100%);
  white-space: nowrap;
  transition:
    background-color 0.22s ease,
    color 0.22s ease;
}
.slot-tags span:is(:first-child, [data-row-start]) {
  --cut: 0px;
}
.slot-tags .special {
  background: color-mix(in srgb, currentColor 10%, var(--rc-panel));
  font-weight: 650;
}
.loose {
  position: absolute;
  top: 14px;
  right: 6%;
  width: clamp(34px, 7.5cqi, 48px);
  opacity: 0.75;
  transition:
    opacity 0.28s,
    transform 0.4s var(--rc-ease);
}
.peek .loose {
  opacity: 1;
  transform: rotate(-6deg) scale(1.1);
}
.main .undo,
.main .rush {
  position: relative;
  display: grid;
  place-items: center;
  color: var(--rc-accent-ink);
  width: 36px;
  height: 30px;
  transition:
    width 0.3s var(--rc-ease),
    transform 0.3s var(--rc-ease),
    opacity 0.18s;
}
.main .undo::before,
.main .rush::before {
  content: '';
  position: absolute;
  inset: -7px -2px;
}
.main .undo:hover {
  transform: translateX(-3px);
}
.queued .main {
  gap: 1px;
}
.queued .main .undo {
  z-index: 1;
}
.permit-enter-active,
.permit-leave-active {
  transition:
    opacity 220ms,
    transform 300ms var(--rc-ease),
    max-width 300ms var(--rc-ease);
  max-width: 32px;
  aspect-ratio: 1;
}
.permit-enter-from,
.permit-leave-to {
  opacity: 0;
  max-width: 0;
  transform: translateY(-5px) scale(0.7);
}
.permit-move {
  transition: transform 300ms var(--rc-ease);
}
.main .undo {
  animation: reveal-action 0.27s var(--rc-ease);
}
@keyframes reveal-action {
  from {
    opacity: 0;
    transform: translateX(-6px) scale(0.82);
  }
}
.ticket {
  width: 26px;
}
.waiting .live__row {
  font-size: clamp(16px, 3.1cqi, 20px);
}
.main .rush {
  opacity: 0;
  width: 0;
  pointer-events: none;
  transform: translateX(-5px) scale(0.8);
}
.timed .rush {
  width: 42px;
  height: 44px;
  position: absolute;
  left: 100%;
  top: 50%;
  translate: 0 -50%;
}
.timed .rush img {
  width: 34px;
}
.rush img {
  width: 31px;
  transition: transform 0.28s;
}
.main .rush:is(.visible, :focus-visible) {
  opacity: 1;
  pointer-events: auto;
  transform: none;
}
.main .rush:hover img {
  transform: rotate(-8deg) scale(1.07);
}
.queued .rush img {
  width: 26px;
}
.queued .main .rush:is(.visible, :focus-visible),
.queued:hover .main .rush {
  width: 26px;
  opacity: 1;
  transform: none;
  pointer-events: auto;
}
.queued .slot-tags span {
  padding-inline: 6px;
  font-size: 12px;
}
.quiet {
  color: var(--rc-muted);
  background: var(--slot-soft);
}
.lock {
  position: absolute;
  right: 6%;
  height: 50%;
  opacity: 0.18;
}
.slot-body :deep(.portrait-button) {
  position: absolute;
  width: 39%;
  right: 3%;
  display: grid;
  text-align: center;
  --star-size: 19px;
}
.queued :deep(.portrait-button) {
  width: 32%;
  right: 2%;
}
.portrait-content {
  grid-area: 1/1;
  display: grid;
  justify-items: center;
  align-content: center;
  min-width: 0;
}
.queued .face .art {
  opacity: 0.73;
}
.queued .portrait-content strong {
  font-size: 13px;
}
.portrait-content strong {
  margin-top: -3px;
  font-size: 14px;
  line-height: 20px;
  font-weight: 650;
  max-width: 100%;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.face {
  width: min(96px, 100%);
  --potential-size: clamp(22px, 4.5cqi, 30px);
}
.face .art {
  width: 100%;
  aspect-ratio: 1;
  display: grid;
  place-items: center;
  opacity: 0.81;
  mask-image: linear-gradient(transparent 0%, black 2% 78%, transparent);
  transition:
    transform 0.4s var(--rc-ease),
    opacity 0.28s;
}
.face :deep(.potential) {
  right: 0;
  bottom: 3px;
}
.face :deep(.rc-new) {
  top: 2px;
  bottom: auto;
  right: 1px;
}
.portrait-button:hover .art {
  opacity: 1;
  transform: scale(1.06);
}
.portrait-fade-enter-active {
  transition: opacity 0.62s ease-out;
}
.portrait-fade-leave-active {
  transition: opacity 0.48s;
}
.portrait-fade-enter-from,
.portrait-fade-leave-to {
  opacity: 0;
}
.switch-enter-active,
.switch-leave-active {
  transition:
    opacity 0.26s,
    transform 0.38s var(--rc-ease);
}
.switch-enter-from {
  opacity: 0;
  transform: translateY(70%) rotateX(-60deg);
}
.switch-leave-active {
  position: absolute;
}
.switch-leave-to {
  opacity: 0;
  transform: translateY(-70%) rotateX(60deg);
}
@media (hover: none) {
  .main .rush {
    opacity: 1;
    pointer-events: auto;
    transform: none;
  }
  .timed .rush,
  .timed .rush:is(.visible, :focus-visible) {
    width: 38px;
  }
  .queued .main .rush {
    width: 26px;
  }
}
@container recruit-live (max-width:605px) {
  .idle.rare .slot-tags,
  .idle .slot-tags,
  .refreshing .slot-tags {
    max-width: 100%;
  }
  .queued .ticket,
  .queued .rush img {
    width: 21px;
  }
  .queued .main .undo {
    width: 29px;
  }
}
@container recruit-live (max-width:503px) {
  .live-slot {
    --num-size: 92px;
    --pad: clamp(16px, 5cqi, 22px);
    --size: 22px;
  }
  .live-slot :deep(.slot-seal) {
    left: 31%;
    height: 94px;
  }
  .caption,
  .threshold,
  .explain {
    font-size: 13px;
  }
  .main.timed {
    --dial-size: 26px;
  }
  .slot-tags {
    margin-top: 6px;
    gap: 3px;
  }
  .slot-tags span {
    font-size: 13px;
    padding-inline: 7px;
  }
  .face {
    width: min(100%, 80px);
  }
  .slot-body :deep(.portrait-button) {
    width: 36%;
    right: 4%;
  }
  .queued :deep(.portrait-button) {
    width: 32%;
    right: 2%;
  }
  .loose {
    width: 40px;
    top: 16px;
  }
  .waiting .live__row {
    font-size: 19px;
  }
}
@container recruit-live (max-width:335px) {
  .queued .main .live__row {
    font-size: 16px;
  }
}
@container recruit-live (max-width:335px) {
  .timed .rush,
  .timed .rush:is(.visible, :focus-visible) {
    width: 36px;
  }
  .timed .rush img {
    width: 30px;
  }
}
</style>
