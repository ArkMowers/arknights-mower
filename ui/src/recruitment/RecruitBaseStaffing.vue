<script setup>
import { computed, inject, onBeforeUnmount, onMounted, ref } from 'vue'
import { routerKey } from 'vue-router'
import { evaluateRecruitmentBase } from './baseStaffing'
import RecruitOfficeDetails from './RecruitOfficeDetails.vue'
import { portraitTint } from './officePortrait'
import moodIcon from '../assets/recruitment/mood.png'
import { clockTime, formatTime, number } from './format'
import { officeCurrent } from './office'

defineEmits(['begin', 'move', 'end', 'cancel', 'refresh'])
const props = defineProps({
  loading: Boolean,
  canRefresh: Boolean,
  choosing: Boolean,
  base: { type: Object, default: null },
  office: { type: Object, default: null }
})

const router = inject(routerKey, null)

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

const staffing = computed(() => evaluateRecruitmentBase(props.base, { full: false }))
const officeStatus = computed(() => officeCurrent(props.office?.latest, now.value, staffing.value))
const refreshFull = computed(() => officeStatus.value.full)
const state = computed(() =>
  refreshFull.value ? evaluateRecruitmentBase(props.base, { full: true }) : staffing.value
)
const sourceTip = computed(() => {
  const { label, note } = state.value.sourceMeta
  return [label, note].filter(Boolean).join('\n')
})
const known = computed(() => state.value.source !== 'none')
const paused = computed(() => known.value && !state.value.officeOccupied)
const recovering = computed(
  () => officeStatus.value.available !== null && !officeStatus.value.full && !paused.value
)

const pinTime = ref(true),
  hoverTime = ref(false)
function toggleTime() {
  pinTime.value = !pinTime.value
  hoverTime.value = false
}
const canSwitch = computed(() => recovering.value && officeStatus.value.nextAt > now.value)
const absolute = computed(() => pinTime.value !== hoverTime.value)
const clockNotice = computed(() => {
  const { available, full, nextAt, nextText } = officeStatus.value
  if (available === null) return '未读取'
  if (full) return officeStatus.value.estimated ? '预计已达上限' : '已达上限'
  if (paused.value) return '办公室空置'
  if (nextAt === null) return officeStatus.value.estimated ? '预计已恢复' : '时间未记录'
  return nextText
})
const chargeProgress = computed(() =>
  refreshFull.value ? 100 : recovering.value ? (officeStatus.value.progress ?? 0) : 0
)

const chargeTip = computed(() => {
  const status = officeStatus.value
  if (status.available === null) return 'Mower 检查人力办公室或公招位后会更新刷新次数'
  const lines = []
  if (status.estimated) lines.push('按上次倒计时估算，实际次数以游戏为准')
  if (status.full) lines.push('联络次数已达上限，暂停联络。办公室干员暂时不消耗心情。')
  else if (paused.value) lines.push('人力办公室无人进驻，刷新次数暂停恢复')
  else if (status.nextAt !== null) lines.push(`预计完成时间为 ${formatTime(status.nextAt)}`)
  if (status.observedAt !== null) {
    const progress =
      recovering.value && status.progress !== null ? `，联络进度 ${number(status.progress)}%` : ''
    lines.push(`上次记录于 ${formatTime(status.observedAt)}${progress}`)
  }
  return lines.join('\n')
})

const details = ref(null)
const onDuty = computed(() => state.value.officeOperators[0])
const portrait = ref(null)
function readTint(event) {
  const img = event.currentTarget
  if (img.getAttribute('src') === onDuty.value?.avatar)
    portrait.value = { src: onDuty.value.avatar, tint: portraitTint(img) }
}
const tint = computed(() =>
  portrait.value?.src === onDuty.value?.avatar ? portrait.value?.tint : '#a188d8'
)
function planLocation() {
  const search = typeof window === 'undefined' ? '' : window.location.search
  return `/plan${search}`
}

function openPlan(event) {
  if (
    !router ||
    event.button !== 0 ||
    event.metaKey ||
    event.ctrlKey ||
    event.shiftKey ||
    event.altKey
  ) {
    return
  }
  event.preventDefault()
  router.push(planLocation())
}

function imageBroken(key) {
  return brokenImages.value.has(key)
}

function markBroken(key) {
  if (!key || brokenImages.value.has(key)) return
  brokenImages.value = new Set([...brokenImages.value, key])
}
</script>
<template>
  <section class="office-summary rc-panel" aria-labelledby="recruit-refresh-heading" tabindex="-1">
    <header>
      <h2 id="recruit-refresh-heading" :data-tip="sourceTip">人力办公室</h2>
      <a class="rc-link" :href="planLocation()" @click="openPlan">排班编辑器</a>
    </header>
    <div v-if="loading" class="rc-skeleton" role="status" aria-label="正在读取人力办公室" />
    <div v-else class="contact">
      <div class="watermark" aria-hidden="true">
        <svg viewBox="0 0 220 214" fill="none">
          <path
            d="M110 6 207 62v103l-97 56-97-56V62Z"
            stroke="currentColor"
            stroke-width="15"
            stroke-linejoin="round"
          />
          <defs><rect id="oref-office-key" width="12" height="9" rx="3" /></defs>
          <mask id="oref-office-cutout">
            <rect x="56" y="47" width="108" height="124" rx="8" fill="white" />
            <rect x="73" y="62" width="74" height="27" rx="3" fill="black" />
            <g fill="black">
              <g id="oref-office-row">
                <use href="#oref-office-key" x="73" />
                <use href="#oref-office-key" x="94" />
                <use href="#oref-office-key" x="115" />
                <use href="#oref-office-key" x="136" />
              </g>
              <use href="#oref-office-row" y="97" />
              <use href="#oref-office-row" y="114" />
              <use href="#oref-office-row" y="131" />
              <use href="#oref-office-row" y="148" />
            </g>
          </mask>
          <rect width="220" height="214" fill="currentColor" mask="url(#oref-office-cutout)" />
        </svg>
      </div>
      <button
        type="button"
        class="contact-count"
        :data-tip="chargeTip"
        :disabled="!canRefresh"
        :aria-pressed="choosing"
        data-permit="refresh"
        :aria-label="
          '刷新标签，' +
          (officeStatus.estimated ? '预计' : '') +
          '联络次数 ' +
          (officeStatus.available ?? '未知') +
          ' / ' +
          officeStatus.capacity
        "
        @pointerdown="canRefresh && $emit('begin', $event)"
        @pointermove="$emit('move', $event)"
        @pointerup="$emit('end', $event)"
        @pointercancel="$emit('cancel')"
        @contextmenu.prevent
        @click="canRefresh && $emit('refresh', $event)"
      >
        <span class="refresh-icon" aria-hidden="true" />
        <span class="estimate" v-if="officeStatus.estimated" aria-hidden="true">≈</span>
        <strong>{{ officeStatus.available ?? '—' }}</strong><small
          >/{{ officeStatus.capacity }}</small
        >
      </button>
      <button
        type="button"
        class="contact-clock"
        :disabled="!canSwitch"
        :data-tip="chargeTip"
        :aria-pressed="canSwitch && absolute"
        @pointerenter="$event.pointerType === 'mouse' && (hoverTime = true)"
        @pointerleave="hoverTime = false"
        @click="toggleTime"
      >
        <template v-if="canSwitch">
          <span class="clock-state absolute" :aria-hidden="!absolute">
            <span class="rc-label">预计完成</span>
            <strong>{{ clockTime(officeStatus.nextAt, true) }}</strong>
          </span>
          <span class="clock-state" :aria-hidden="absolute">
            <span class="rc-label">联络中</span>
            <strong>{{ officeStatus.nextText }}</strong>
          </span>
        </template>
        <span v-else class="clock-state notice">
          <strong :class="{ full: refreshFull }">{{ clockNotice }}</strong>
        </span>
      </button>
      <button
        v-if="onDuty"
        class="operator"
        type="button"
        :style="{ '--office-tint': tint }"
        :aria-label="onDuty.name + '，心情 ' + onDuty.mood.text + '，查看联络效率'"
        :aria-expanded="details?.efficiencyOpen ?? false"
        @click="details?.toggleEfficiency($event.currentTarget)"
      >
        <Transition name="portrait"
          ><img
            class="portrait"
            :key="onDuty.name"
            v-if="!imageBroken(onDuty.name)"
            :src="onDuty.avatar"
            alt=""
            draggable="false"
            @load="readTint"
            @error="markBroken(onDuty.name)"
        /></Transition>

        <strong :key="onDuty.name" class="operator-name">{{ onDuty.name }}</strong>
        <span class="mood"
          ><img :src="moodIcon" alt="心情" /><b>{{
            onDuty.mood.known ? onDuty.mood.value.toFixed(1) : '—'
          }}</b>
          / 24</span
        >
      </button>
      <span v-else class="operator rc-label">{{
        known ? '无人进驻' : state.sourceMeta.label
      }}</span>
      <span
        class="meter"
        :data-tip="chargeTip"
        role="progressbar"
        aria-label="联络进度"
        :aria-valuenow="officeStatus.available === null ? undefined : chargeProgress"
        ><i :style="{ width: chargeProgress + '%' }"
      /></span>
    </div>
    <div v-if="loading" class="rc-skeleton" aria-hidden="true" />
    <RecruitOfficeDetails v-else-if="known" ref="details" :state="state" />
    <div v-else class="metrics rc-note">{{ state.sourceMeta.note }}</div>
  </section>
</template>
<style scoped>
.office-summary {
  --pad: clamp(14px, 5.6cqi, 23px);
  --ease: cubic-bezier(0.21, 0.8, 0.22, 1);
  --portrait-ease: cubic-bezier(0.22, 0.82, 0.22, 1);
  --blue: #00a0d9;
  --office-blue: #007ea9;
  --rc-ink: #233230;
  --rc-muted: #5b706c;
  --rc-accent-ink: #067953;
  --rc-line: #dfebe6;
  --rc-radius: 15px;
  --rc-shadow: 0 5px 18px rgb(14 53 40 / 7.5%);
  color: var(--rc-ink);
  container: office / inline-size;
  display: grid;
  grid-template-rows: 64px var(--office-contact-height, 166px) minmax(
      var(--office-details-height, 181px),
      1fr
    );
  isolation: isolate;
  overflow: hidden;
  font:
    14px/1.42 -apple-system,
    BlinkMacSystemFont,
    'Segoe UI',
    'Microsoft YaHei',
    sans-serif;
  font-variant-numeric: tabular-nums;
}
:global(html:is([data-mower-theme='dark'], [data-window-shell-theme='dark']) .office-summary) {
  --blue: #5dd2ff;
  --office-blue: #69d3ff;
  --rc-ink: #edf6f3;
  --rc-muted: #b2c4c0;
  --rc-accent-ink: #70dfb5;
  --rc-line: #354540;
  --rc-shadow: 0 5px 18px rgb(0 0 0 / 20%);
}
header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--rc-line);
  padding: 0 var(--pad);
}
h2 {
  margin: 0;
  font-size: 18px;
  font-weight: 700;
}
header a {
  display: flex;
  align-items: center;
  min-height: 44px;
  font-size: 13px;
}
button {
  background: none;
  border: none;
  padding: 0;
  cursor: pointer;
  text-align: left;
  color: inherit;
  font: inherit;
  font-variant-numeric: tabular-nums;
}
button:disabled {
  cursor: default;
  opacity: 1;
}
button:enabled {
  cursor: pointer;
}
.contact {
  position: relative;
  display: grid;
  grid-template-columns: 54% 46%;
  grid-template-rows: 45% 44% 11%;
  grid-template-areas: 'count operator' 'clock operator' 'meter meter';
}
.watermark {
  position: absolute;
  inset: 0 46% 0 0;
  overflow: hidden;
  color: var(--rc-muted);
  opacity: 0.065;
  pointer-events: none;
  mask-image: linear-gradient(to bottom, black 12%, transparent 92%);
}
.watermark svg {
  position: absolute;
  height: 132%;
  left: calc(var(--pad) - 65px);
  top: -30%;
}
.contact-count {
  display: flex;
  grid-area: count;
  align-self: center;
  padding-top: 8px;
  justify-self: start;
  margin-left: var(--pad);
  align-items: center;
  gap: 6px;
  line-height: 1;
  touch-action: none;
  user-select: none;
  position: relative;
  height: 50px;
}
.contact-count :is(strong, small) {
  line-height: 1;
  display: block;
}
.contact-count strong {
  font-size: clamp(40px, 13cqi, 49px);
  font-weight: 660;
  letter-spacing: -0.045em;
  margin-right: -2px;
}
.contact-count .estimate {
  font-size: 18px;
  color: var(--rc-muted);
  margin-right: -4px;
}
.contact-count small {
  font-size: clamp(17px, 5.2cqi, 20px);
  color: var(--rc-muted);
  font-weight: 520;
}
.refresh-icon {
  width: clamp(28px, 9.2cqi, 34px);
  aspect-ratio: 1;
  border-radius: 50%;
  background: var(--refresh-icon);
  transition:
    transform 0.32s var(--rc-ease),
    box-shadow 0.28s;
}
.contact-count:enabled:hover .refresh-icon {
  transform: rotate(22deg);
}
.contact-count[aria-pressed='true'] .refresh-icon {
  transform: rotate(180deg);
  box-shadow: 0 0 0 5px color-mix(in srgb, var(--blue) 15%, transparent);
}
.contact-count:is(:enabled:hover, [aria-pressed='true']) {
  color: var(--office-blue);
}
.contact-clock {
  grid-area: clock;
  display: grid;
  align-self: center;
  justify-self: start;
  position: relative;
  margin-left: var(--pad);
}
.clock-state {
  grid-area: 1/1;
  display: grid;
  gap: 2px;
  white-space: nowrap;
}
.clock-state strong {
  display: block;
  font-size: clamp(26px, 9.2cqi, 35px);
  font-weight: 690;
  letter-spacing: -0.035em;
  line-height: 1.25;
}
.clock-state.absolute,
.clock-state.absolute .rc-label {
  color: var(--office-blue);
}
.clock-state.notice strong {
  font-size: clamp(18px, 7cqi, 26px);
  color: var(--rc-muted);
}
.clock-state.notice .full {
  color: var(--rc-accent-ink);
}
.clock-state[aria-hidden] {
  transition:
    opacity 0.26s,
    transform 0.38s var(--ease);
}
.clock-state[aria-hidden='true'] {
  opacity: 0;
  transform: translateY(9px);
}
.clock-state.absolute[aria-hidden='true'] {
  transform: translateY(-9px);
}
.operator {
  grid-area: operator;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  padding-right: 3cqi;
  isolation: isolate;
  position: relative;
}
@property --office-tint {
  syntax: '<color>';
  inherits: true;
  initial-value: #a188d8;
}
button.operator {
  transition: --office-tint 0.41s var(--portrait-ease);
}
button.operator::before {
  content: '';
  position: absolute;
  inset: 0 0 -13px;
  z-index: -1;
  pointer-events: none;
  background: radial-gradient(
    ellipse 74% 76% at 64% 52%,
    color-mix(in srgb, var(--office-tint) 21%, transparent),
    transparent 91%
  );
  mask-image: linear-gradient(
    180deg,
    transparent 0%,
    black 19% 56%,
    rgb(0 0 0 / 0.55) 78%,
    transparent 99%
  );
}
.portrait.portrait-enter-active {
  transition:
    opacity 0.43s var(--portrait-ease),
    transform 0.43s var(--portrait-ease);
}
.portrait.portrait-leave-active {
  position: absolute;
  top: calc(50% - min(50px, 18cqi) - 17.5px);
  transition:
    opacity 0.3s var(--portrait-ease),
    transform 0.3s var(--portrait-ease);
}
.portrait-enter-from {
  opacity: 0;
  transform: translateX(12px) scale(0.96);
}
.portrait-leave-to {
  opacity: 0;
  transform: translateX(-10px) scale(0.96);
}
.operator-name {
  margin-top: -4px;
  position: relative;
  font-size: 16px;
  line-height: 20px;
  font-weight: 660;
  transition: color 0.2s;
  animation: office-name 0.3s var(--portrait-ease);
}
@keyframes office-name {
  from {
    opacity: 0.2;
  }
}
.portrait {
  width: min(100px, 36cqi);
  height: min(100px, 36cqi);
  mask-image:
    linear-gradient(to top, transparent, black 17% 92%, transparent),
    linear-gradient(to right, transparent, black 12% 87%, transparent);
  mask-composite: intersect;
  user-select: none;
  transition: filter 0.22s;
}
.operator:hover .operator-name {
  color: var(--rc-accent-ink);
}
.operator:hover .portrait {
  filter: saturate(1.18);
}
.mood {
  display: flex;
  align-items: center;
  gap: 4px;
  color: var(--rc-muted);
  white-space: nowrap;
  font-size: 13px;
  line-height: 19px;
}
.mood img {
  width: 18px;
  height: auto;
  aspect-ratio: 32/33;
  background: radial-gradient(ellipse closest-side, #1e2b2a 95%, transparent 100%);
}
.mood b {
  color: var(--rc-ink);
  font-weight: 550;
}
.meter {
  grid-area: meter;
  align-self: center;
  position: relative;
  height: 4px;
  margin-inline: var(--pad);
  background: color-mix(in srgb, var(--blue) 13%, var(--rc-panel));
  border-radius: 20px;
  overflow: hidden;
}
.meter i {
  display: block;
  height: 100%;
  background: var(--blue);
  transition: width 0.28s ease-out;
}
.metrics.rc-note {
  display: grid;
  padding: 20px;
  place-items: center;
  border-top: 1px solid var(--rc-line);
}
@container office (width < 309px) {
  .clock-state strong {
    font-size: 25px;
  }
}
@media (prefers-reduced-motion: reduce) {
  .office-summary *,
  .operator::before {
    transition: none !important;
    animation: none !important;
  }
}
</style>
