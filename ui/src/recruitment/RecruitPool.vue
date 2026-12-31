<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import RecruitStars from './RecruitStars.vue'
import RecruitTags from './RecruitTags.vue'
import RecruitPotential from './RecruitPotential.vue'
import { durationText } from './format'

defineOptions({ inheritAttrs: false })
const props = defineProps({
  operators: { type: Array, required: true },
  tags: { type: Array, required: true },
  minutes: Number,
  hover: Boolean,
  inspect: Boolean,
  disabled: Boolean
})
const emit = defineEmits(['visible', 'inspect'])
const trigger = ref(),
  panel = ref(),
  open = ref(false),
  pinned = ref(false)
const grade = ref(0),
  page = ref(0)
const grades = computed(() => [...new Set(props.operators.map((op) => op.stars))].sort())
const matches = computed(() =>
  grade.value ? props.operators.filter((op) => op.stars === grade.value) : props.operators
)
const size = ref(8)
const pages = computed(() => Math.ceil(matches.value.length / size.value))
const visible = computed(() =>
  matches.value.slice(page.value * size.value, (page.value + 1) * size.value)
)
const broken = ref(new Set())
let timer,
  anchor,
  lastWheel = 0,
  touch
function place() {
  if (!open.value || !trigger.value || !panel.value) return
  const rect = trigger.value.getBoundingClientRect()
  const el = panel.value
  if (props.inspect) {
    const board = trigger.value.closest('.board')?.getBoundingClientRect()
    if (!board) return
    const count = Math.max(2, Math.min(7, Math.floor((board.width - 85) / 72)))
    if (size.value !== count) {
      size.value = count
      page.value = Math.min(page.value, pages.value - 1)
      nextTick(place)
      return
    }
    const width = Math.min(board.width - 18, visible.value.length * 75 + 26)
    el.style.width = width + 'px'
    el.style.left =
      Math.max(board.left + 9, Math.min(board.right - width - 9, rect.right - width)) + 'px'
    const above = rect.top - board.top >= el.offsetHeight
    el.style.top = (above ? rect.top - el.offsetHeight - 4 : rect.bottom + 4) + 'px'
    el.style.setProperty('--shift', above ? '6px' : '-6px')
    return
  }
  const w = el.offsetWidth,
    h = el.offsetHeight
  const clamp = (val, max) => Math.max(6, Math.min(val, max - 6))
  const right = rect.right + w + 12 < innerWidth
  const left = rect.left > w + 12
  const x = right ? rect.right + 6 : left ? rect.left - w - 6 : rect.left + (rect.width - w) / 2
  const y =
    right || left
      ? rect.top + (rect.height - h) / 2
      : rect.top > h + 10
        ? rect.top - h - 6
        : rect.bottom + 6
  el.style.left = clamp(x, innerWidth - w) + 'px'
  el.style.top = clamp(y, innerHeight - h) + 'px'
}
function hide(restore = false) {
  clearTimeout(timer)
  anchor = null
  if (!open.value) return
  open.value = pinned.value = false
  emit('visible', false)
  panel.value?.hidePopover()
  window.removeEventListener('resize', place)
  window.removeEventListener('scroll', place, true)
  if (restore) trigger.value?.focus({ preventScroll: true })
}
async function show(lock) {
  clearTimeout(timer)
  if (props.disabled || !props.operators.length) return
  if (lock && pinned.value) return hide()
  pinned.value = lock
  open.value = true
  emit('visible', true)
  await nextTick()
  if (!panel.value || !open.value) return
  if (!panel.value.matches(':popover-open')) panel.value.showPopover()
  place()
  window.addEventListener('resize', place)
  window.addEventListener('scroll', place, true)
  if (lock) panel.value.querySelector('button')?.focus({ preventScroll: true })
}
function hoverStart(e) {
  if (!props.hover || e.pointerType !== 'mouse' || e.buttons || open.value) return
  if (anchor && Math.hypot(e.clientX - anchor.x, e.clientY - anchor.y) < 5) return
  anchor = { x: e.clientX, y: e.clientY }
  clearTimeout(timer)
  timer = setTimeout(() => {
    if (trigger.value?.matches(':hover') && !document.hidden) show(false)
  }, 240)
}
function leave() {
  anchor = null
  clearTimeout(timer)
  if (!pinned.value) hide()
}
function escape(event) {
  if (!open.value) return
  event.stopPropagation()
  hide(true)
}
function filterGrade(n) {
  grade.value = n
  page.value = 0
}
function turn(step) {
  page.value = Math.max(0, Math.min(pages.value - 1, page.value + step))
}
function wheel(e) {
  if (!open.value || pages.value < 2 || e.ctrlKey) return
  const d = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY
  if (Math.abs(d) < 3 || page.value + Math.sign(d) < 0 || page.value + Math.sign(d) >= pages.value)
    return
  e.preventDefault()
  if (Date.now() - lastWheel > 280) {
    turn(Math.sign(d))
    lastWheel = Date.now()
  }
}
function endSwipe(e) {
  if (!touch) return
  const dx = touch.clientX - e.changedTouches[0].clientX
  if (Math.abs(dx) > 36 && Math.abs(dx) > Math.abs(touch.clientY - e.changedTouches[0].clientY))
    turn(Math.sign(dx))
  touch = null
}
watch([() => props.operators.map((op) => op.charId).join(','), () => props.disabled], () => {
  hide()
  grade.value = page.value = 0
})
watch([page, grade], () => nextTick(place))
onBeforeUnmount(() => hide())
</script>

<template>
  <button
    ref="trigger"
    type="button"
    v-bind="$attrs"
    :disabled="disabled || !operators.length"
    aria-haspopup="dialog"
    :aria-expanded="open"
    @click="inspect ? (hide(), emit('inspect')) : show(true)"
    @pointerenter="hoverStart"
    @pointermove="hoverStart"
    @pointerleave="leave"
    @wheel="wheel"
    @keydown.esc="escape"
  >
    <slot />
  </button>
  <div
    ref="panel"
    popover="auto"
    role="dialog"
    aria-label="干员名单"
    class="operator-pool"
    :class="{ glance: !pinned, compact: inspect }"
    @toggle="$event.newState === 'closed' && hide()"
    @keydown.left.prevent="turn(-1)"
    @keydown.right.prevent="turn(1)"
    @keydown.esc.stop.prevent="hide(true)"
    @wheel="wheel"
    @touchstart.passive="touch = $event.touches[0]"
    @touchend.passive="endSwipe"
  >
    <template v-if="open">
      <header v-if="!inspect">
        <strong>干员名单</strong
        ><button v-if="pinned" type="button" @click="hide(true)">关闭</button>
        <span v-else>点击固定名单</span>
      </header>
      <p v-if="!inspect">
        <span v-if="minutes">{{ durationText(minutes) }}</span>
        <RecruitTags v-if="tags.length" :tags="tags" aria-label="按以下标签全部保留计算" />
        <span v-else>未选标签</span>
      </p>
      <div v-if="!inspect && grades.length > 1 && operators.length > 8" class="pool-filter">
        <button
          v-for="n in [0, ...grades]"
          :key="n"
          type="button"
          :aria-pressed="grade === n"
          @click="filterGrade(n)"
        >
          <RecruitStars v-if="n" :stars="n" /><template v-else>全部</template>
        </button>
      </div>
      <div class="pool-list" :style="{ '--cols': Math.min(4, matches.length) }" aria-live="polite">
        <div v-for="op in visible" :key="op.charId">
          <div class="pool-face rc-portrait">
            <img
              v-if="!broken.has(op.name)"
              :src="op.avatar"
              alt=""
              @error="broken.add(op.name)"
            /><RecruitPotential :level="op.potential" :unowned="op.unowned" />
          </div>
          <span class="pool-name">{{ op.name }}</span><RecruitStars :stars="op.stars" />
        </div>
      </div>
      <small v-if="inspect && pages > 1">{{ page + 1 }}/{{ pages }}</small>
      <footer v-else-if="pages > 1">
        <button type="button" :disabled="page === 0" @click="turn(-1)">上一页</button>
        <span>{{ page + 1 }} / {{ pages }}</span>
        <button type="button" :disabled="page === pages - 1" @click="turn(1)">下一页</button>
      </footer>
    </template>
  </div>
</template>
<style scoped>
.operator-pool {
  position: fixed;
  inset: auto;
  margin: 0;
  background: var(--rc-panel);
  color: var(--rc-ink);
  width: min(332px, calc(100vw - 12px));
  max-height: calc(100dvh - 12px);
  border: 1px solid var(--rc-line);
  border-radius: var(--rc-radius-sm);
  box-shadow: 0 8px 32px #10252230;
  padding: 10px 14px;
  font-size: 13px;
  touch-action: pan-y pinch-zoom;
  --star-size: 17px;
}
.operator-pool:popover-open {
  animation: pool-in 0.14s var(--rc-ease);
}
@keyframes pool-in {
  from {
    opacity: 0;
    transform: scale(0.98);
  }
}
.glance {
  pointer-events: none;
}
header,
footer,
.pool-filter {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
header strong {
  font-size: 15px;
}
header span,
p {
  font-size: 12px;
  color: var(--rc-muted);
  margin: 0;
}
p {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-block: 3px 8px;
}
p > span:first-child {
  flex: none;
}
p :deep(.rc-chip) {
  height: 22px;
  font-size: 12px;
  padding-inline: 8px;
}
button:not([aria-haspopup]) {
  background: none;
  border: none;
  cursor: pointer;
  color: var(--rc-accent-ink);
  font: inherit;
  min-height: 34px;
}
button:disabled {
  opacity: 0.52;
  cursor: default;
}
.pool-filter,
footer {
  margin-top: 6px;
  border-top: 1px solid var(--rc-line);
}
.pool-filter button {
  flex: 1;
  min-width: 0;
  padding: 0 3px;
}
.pool-filter button[aria-pressed='true'] {
  box-shadow: inset 0 -2px var(--rc-accent);
}
.pool-list {
  display: grid;
  grid-template-columns: repeat(var(--cols), minmax(0, 1fr));
  gap: 10px 3px;
  text-align: center;
  margin: 10px 0;
  overflow-wrap: anywhere;
  font-size: 12px;
}
.pool-list > div {
  min-width: 0;
  display: flex;
  align-items: center;
  flex-direction: column;
}
.pool-face {
  --potential-size: 23px;
  width: 54px;
  height: 54px;
  margin-bottom: 3px;
  background: var(--rc-fill);
  border-radius: var(--rc-radius-sm);
}
.pool-face > img:not(.potential) {
  width: 100%;
  height: 100%;
  border-radius: inherit;
}
footer {
  justify-content: center;
  gap: 20px;
  color: var(--rc-muted);
}
@media (pointer: coarse) {
  button:not([aria-haspopup]) {
    min-height: 44px;
    min-width: 44px;
  }
}

.operator-pool.compact:popover-open {
  display: flex;
  align-items: center;
  justify-content: space-evenly;
  gap: 4px;
  padding: 12px;
  box-shadow: 0 6px 18px #10252222;
  border-radius: 12px;
  --star-size: 15px;
  animation: glance-in 0.23s ease-out;
}
@keyframes glance-in {
  from {
    opacity: 0.1;
    transform: translateY(var(--shift));
  }
}
.compact .pool-list {
  display: contents;
}
.compact .pool-name {
  max-width: 100%;
  white-space: nowrap;
  text-overflow: ellipsis;
  overflow: hidden;
}
.compact .pool-face {
  width: min(55px, 100%);
  height: auto;
  aspect-ratio: 1;
  background: none;
  --potential-size: 19px;
}
.compact .pool-face :deep(.rc-new) {
  top: -3px;
  bottom: auto;
  right: -4px;
  font-size: 9px;
}
.compact small {
  font-size: 12px;
  color: var(--rc-muted);
  font-weight: 600;
}
@media (prefers-reduced-motion: reduce) {
  .operator-pool.compact:popover-open {
    animation: none;
  }
}
</style>
