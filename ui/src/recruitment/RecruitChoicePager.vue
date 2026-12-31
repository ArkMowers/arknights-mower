<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps({
  items: { type: Array, required: true },
  active: Object,
  quick: Boolean,
  label: { type: String, required: true }
})
const emit = defineEmits(['turn'])
const frame = ref()
const width = ref(500)
const mobile = ref(false)
const page = ref(0)
const direction = ref(0)
const rows = computed(() => (mobile.value && !props.quick ? 2 : 1))
const capacity = computed(() => {
  const unit = props.quick ? (mobile.value ? 90 : 95) : mobile.value ? 78 : 87
  const limit = Math.max(props.quick ? 1 : 2, Math.floor((width.value - 4) / unit)) * rows.value
  if (!props.quick || !props.items.length) return limit
  return Math.ceil(props.items.length / Math.ceil(props.items.length / limit))
})
const pages = computed(() => Math.ceil(props.items.length / capacity.value))
const visible = computed(() =>
  props.items.slice(page.value * capacity.value, (page.value + 1) * capacity.value)
)
const cols = computed(() => Math.min(capacity.value / rows.value, visible.value.length))
const identity = (item) => (props.quick ? item.key : item.charId)
// 同一组干员可能由不同标签得到，保留当前页及同名头像的 DOM。
const signature = computed(() => props.items.map(identity).join('|'))
watch(signature, () => {
  direction.value = 0
  page.value = 0
})
watch(
  [capacity, () => props.active, signature],
  ([size, item], [prior]) => {
    const index = props.items.indexOf(item)
    const next =
      index >= 0
        ? Math.floor(index / size)
        : Math.min(Math.floor((page.value * (prior || size)) / size), Math.max(0, pages.value - 1))
    if (next !== page.value) turn(next - page.value)
  },
  { immediate: true }
)

let lastWheel = 0,
  swipe,
  observer
function turn(step, focus = false) {
  const next = page.value + step
  if (next < 0 || next >= pages.value) return
  emit('turn')
  direction.value = Math.sign(step)
  page.value = next
  if (focus)
    nextTick(() =>
      frame.value
        ?.querySelector('.cell:not(.slide-leave-active) button')
        ?.focus({ preventScroll: true })
    )
}
function wheel(e) {
  if (e.ctrlKey || pages.value < 2) return
  const d = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY
  const next = page.value + Math.sign(d)
  if (Math.abs(d) < 3 || next < 0 || next >= pages.value) return
  e.preventDefault()
  if (Date.now() - lastWheel > 400) {
    turn(Math.sign(d))
    lastWheel = Date.now()
  }
}
function touchEnd(e) {
  if (!swipe) return
  const dx = swipe.clientX - e.changedTouches[0].clientX
  if (Math.abs(dx) > 30 && Math.abs(dx) > Math.abs(swipe.clientY - e.changedTouches[0].clientY))
    turn(Math.sign(dx))
  swipe = null
}
function freeze(el) {
  el.inert = true
  const { offsetLeft, offsetTop, offsetWidth, offsetHeight } = el
  Object.assign(el.style, {
    left: offsetLeft + 'px',
    top: offsetTop + 'px',
    width: offsetWidth + 'px',
    height: offsetHeight + 'px'
  })
}
function restore(el) {
  el.inert = false
  for (const key of ['top', 'left', 'width', 'height']) el.style[key] = ''
}
onMounted(() => {
  const measure = () => {
    if (!frame.value?.clientWidth) return
    width.value = frame.value.clientWidth
    mobile.value = frame.value.parentElement.clientWidth <= 503
  }
  measure()
  observer = new ResizeObserver(measure)
  observer.observe(frame.value)
})
onBeforeUnmount(() => observer?.disconnect())
</script>
<template>
  <div
    class="pager"
    :class="{ quick, single: pages <= 1 }"
    role="group"
    :aria-label="label"
    @wheel="wheel"
    @touchstart.passive="swipe = $event.touches[0]"
    @touchend.passive="touchEnd"
    @touchcancel="swipe = null"
    @keydown.left.prevent="turn(-1, true)"
    @keydown.right.prevent="turn(1, true)"
  >
    <button
      type="button"
      class="turn prev"
      :disabled="page === 0"
      :aria-label="'上一页' + label"
      @click="turn(-1)"
    ></button>
    <div
      ref="frame"
      class="window"
      :style="{ '--columns': cols, '--offset': direction * width + 'px' }"
    >
      <TransitionGroup
        tag="div"
        class="items"
        :name="direction ? 'slide' : 'filter'"
        @before-leave="freeze"
        @before-enter="restore"
      >
        <div v-for="item in visible" :key="identity(item)" class="cell">
          <slot :item="item" />
        </div>
      </TransitionGroup>
      <slot v-if="!items.length" name="empty" />
    </div>
    <button
      type="button"
      class="turn next"
      :disabled="page >= pages - 1"
      :aria-label="'下一页' + label"
      @click="turn(1)"
    ></button>
  </div>
</template>
<style scoped>
.pager {
  display: grid;
  grid-template-columns: var(--nav) minmax(0, 1fr) var(--nav);
  --nav: clamp(42px, 7.4cqi, 54px);
  align-items: stretch;
  min-width: 0;
}
.turn {
  padding: 0;
  display: grid;
  place-items: center;
  background: none;
  border: none;
  color: var(--rc-accent-ink);
  cursor: pointer;
  position: relative;
  min-height: 44px;
  transition:
    color 0.2s,
    opacity 0.25s;
}
.turn::before,
.turn::after {
  content: '';
  grid-area: 1/1;
}
.turn::before {
  width: 32px;
  height: 32px;
  border-radius: 50%;
  background: color-mix(in srgb, var(--rc-accent-ink) 16%, var(--rc-panel));
  transition:
    background 0.23s,
    transform 0.31s cubic-bezier(0.16, 0.87, 0.26, 1.26);
}
.turn::after {
  width: 8px;
  height: 8px;
  border: solid currentColor;
  border-width: 2.4px 2.4px 0 0;
  transform: rotate(45deg);
  margin-right: 3px;
  transition: translate 0.24s;
}
.prev::after {
  transform: rotate(-135deg);
  margin: 0 0 0 3px;
}
.turn:disabled {
  opacity: 0.42;
  color: var(--rc-muted);
  cursor: default;
}
.turn:disabled::before {
  background: var(--rc-fill-hover);
}
.single .turn {
  visibility: hidden;
}
.turn:enabled:is(:hover, :focus-visible)::before {
  background: var(--rc-accent-ink);
  transform: scale(1.12);
}
.turn:enabled:is(:hover, :focus-visible) {
  color: var(--rc-panel);
}
.next:enabled:hover::after {
  translate: 2px;
}
.prev:enabled:hover::after {
  translate: -2px;
}
.window {
  overflow: clip;
  overflow-clip-margin: 4px;
  align-self: center;
  text-align: center;
  touch-action: pan-y;
  user-select: none;
}
.items {
  display: grid;
  position: relative;
  grid-template-columns: repeat(var(--columns), minmax(0, 1fr));
  max-width: calc(var(--columns) * 104px);
  margin: auto;
  gap: 10px 2px;
  align-items: center;
  padding: 5px 2px 3px;
}
.quick .items {
  max-width: none;
  display: flex;
  justify-content: space-evenly;
  gap: 6px;
}
.cell {
  display: grid;
  place-items: center;
  min-width: 0;
}
.quick .cell {
  width: 90px;
}
.slide-enter-active,
.slide-leave-active,
.filter-move {
  transition:
    transform 0.43s cubic-bezier(0.19, 0.8, 0.22, 1),
    opacity 0.38s;
}
.slide-enter-from {
  transform: translateX(var(--offset));
  opacity: 0.35;
}
.slide-leave-to {
  transform: translateX(calc(-1 * var(--offset)));
  opacity: 0;
}
.filter-leave-active,
.slide-leave-active {
  position: absolute;
  pointer-events: none;
}
.filter-enter-active {
  transition:
    opacity 0.28s,
    transform 0.32s var(--rc-ease);
}
.filter-leave-active {
  transition:
    opacity 0.18s,
    transform 0.18s;
}
.filter-enter-from,
.filter-leave-to {
  transform: scale(0.86);
  opacity: 0;
}
@container recruit-live (max-width:503px) {
  .pager {
    --nav: 43px;
  }
  .items {
    row-gap: 18px;
  }
}
@container recruit-live (max-width:335px) {
  .pager {
    --nav: 39px;
  }
  .turn::before {
    width: 30px;
    height: 30px;
  }
}
@media (prefers-reduced-motion: reduce) {
  .cell,
  .turn,
  .turn::before,
  .turn::after {
    transition: none;
  }
}
</style>
