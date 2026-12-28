<script setup>
import { computed, onBeforeUnmount, onDeactivated, ref } from 'vue'
import { formatClock } from '@/configuration/taskState'

// 空闲长任务的本周安排：每天一行，横轴是 0–24 时；同一任务相连的时段合成一块，
// 不同任务重叠的部分标为冲突。悬停色块时下方对应的时段一起高亮，点击色块定位到那一段。
// 按住色块两端拖动改开始或停止时间，按住中间拖动整段平移；拖动中按 Esc 放弃。
const props = defineProps({
  days: { type: Array, required: true },
  today: { type: Number, default: null },
  now: { type: Number, default: null },
  focus: { type: Number, default: null }
})
const emit = defineEmits(['focus', 'select', 'drag', 'dragend'])

const DAY = 1440
const hours = [0, 3, 6, 9, 12, 15, 18, 21, 24]
const percent = (minutes) => `${(Math.min(Math.max(minutes, 0), DAY) / DAY) * 100}%`
const clock = (minutes) => (minutes >= DAY ? '24:00' : formatClock(minutes))

const rows = computed(() =>
  props.days.map((item) => ({
    ...item,
    nowLabel:
      item.day === props.today && props.now !== null ? `现在 ${clock(props.now)}` : undefined,
    blocks: item.blocks.map((block) => ({
      ...block,
      style: {
        left: percent(block.start),
        width: percent(block.end - block.start),
        '--block-color': block.color
      },
      time: `${clock(block.start)}–${clock(block.end)}`,
      focused: props.focus !== null && block.rows.includes(props.focus)
    }))
  }))
)

// 指向色块时下方对应的时段一起高亮。离开色块后稍等片刻再取消：在色块之间移动时高亮直接换到
// 新的一段，不会先全部消失再出现；期间指针移到了下方的时段，就保留那里的高亮。
let focusTimer = 0
let pointed = null

function pointBlock(block) {
  clearTimeout(focusTimer)
  pointed = block.rows[0]
  emit('focus', pointed)
}

function leaveBlock() {
  clearTimeout(focusTimer)
  const left = pointed
  focusTimer = setTimeout(() => {
    if (props.focus === left) emit('focus', null)
    if (pointed === left) pointed = null
  }, 150)
}

// ---------- 拖动 ----------
// 拖动中的方式：start、end、move；空字符串表示没有在拖动。移动超过 4 像素才算拖动，否则是点击。
const dragging = ref('')
let drag = null

function begin(event, block, mode) {
  if (drag || event.button !== 0) return
  const track = event.currentTarget.closest('.long-task-week-track')
  if (!track) return
  const owner = mode === 'start' ? block.startEdge : mode === 'end' ? block.endEdge : null
  const row = owner?.row ?? (mode === 'move' ? block.moveRow : block.rows[0])
  drag = {
    mode,
    row,
    piece: owner?.piece ?? null,
    width: track.getBoundingClientRect().width || 1,
    x: event.clientX,
    pointer: event.pointerId,
    moved: false
  }
  // 指针已经离开或不是真实的指针时无法捕获，拖动仍由下面在窗口上的监听完成。
  try {
    event.currentTarget.setPointerCapture?.(event.pointerId)
  } catch {
    // 忽略
  }
  // 色块重新绘制时按住的元素可能被替换，移动和松开都在窗口上监听。
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', finish)
  window.addEventListener('pointercancel', cancelPointer)
  window.addEventListener('keydown', escape)
  event.preventDefault()
}

function move(event) {
  if (!drag || event.pointerId !== drag.pointer || drag.mode === 'click') return
  const offset = event.clientX - drag.x
  if (!drag.moved && Math.abs(offset) < 4) return
  drag.moved = true
  dragging.value = drag.mode
  const delta = (offset / drag.width) * DAY
  if (drag.mode === 'move') {
    emit('drag', { row: drag.row, mode: 'move', delta })
  } else {
    const minute = drag.piece[drag.mode] + delta
    emit('drag', { row: drag.row, mode: drag.mode, minute, piece: drag.piece })
  }
}

function stop() {
  window.removeEventListener('pointermove', move)
  window.removeEventListener('pointerup', finish)
  window.removeEventListener('pointercancel', cancelPointer)
  window.removeEventListener('keydown', escape)
  dragging.value = ''
  const ended = drag
  drag = null
  return ended
}

function finish(event) {
  if (!drag || event.pointerId !== drag.pointer) return
  const ended = stop()
  if (ended.moved) emit('dragend', true)
  else emit('select', ended.row)
}

function cancel() {
  const ended = stop()
  if (ended?.moved) emit('dragend', false)
}

function cancelPointer(event) {
  if (drag && event.pointerId === drag.pointer) cancel()
}

function escape(event) {
  if (event.key === 'Escape') cancel()
}

function cleanup() {
  clearTimeout(focusTimer)
  if (drag) cancel()
}

onDeactivated(cleanup)
onBeforeUnmount(cleanup)
</script>

<template>
  <div class="long-task-week" :class="{ [`long-task-week--dragging-${dragging}`]: dragging }">
    <div class="long-task-week-axis" aria-hidden="true">
      <span
        v-for="hour in hours"
        :key="hour"
        class="long-task-week-hour"
        :class="{ 'long-task-week-hour--minor': hour % 6 }"
        :style="{ left: percent(hour * 60) }"
      >
        {{ hour }}:00
      </span>
    </div>
    <div
      v-for="row in rows"
      :key="row.day"
      class="long-task-week-row"
      :class="{ 'long-task-week-row--today': row.day === today }"
    >
      <span class="long-task-week-name">{{ row.name }}</span>
      <div
        class="long-task-week-track"
        role="img"
        :aria-label="row.label"
        :aria-description="row.nowLabel"
      >
        <span
          v-for="(block, index) in row.blocks"
          :key="index"
          class="long-task-week-block"
          :class="{
            'long-task-week-block--focused': block.focused,
            'long-task-week-block--conflict': block.conflict,
            'long-task-week-block--movable': block.moveRow !== null
          }"
          :style="block.style"
          @mouseenter="pointBlock(block)"
          @mouseleave="leaveBlock"
          @pointerdown="begin($event, block, block.moveRow !== null ? 'move' : 'click')"
        >
          <span
            v-if="block.startEdge"
            class="long-task-week-handle long-task-week-handle--start"
            aria-hidden="true"
            @pointerdown.stop="begin($event, block, 'start')"
          />
          <span class="long-task-week-block-text">
            <span class="long-task-week-block-title">{{ block.title }}</span>
            <span class="long-task-week-block-time">{{ block.time }}</span>
          </span>
          <span
            v-if="block.endEdge"
            class="long-task-week-handle long-task-week-handle--end"
            aria-hidden="true"
            @pointerdown.stop="begin($event, block, 'end')"
          />
        </span>
        <span
          v-if="row.nowLabel"
          class="long-task-week-now"
          :style="{ left: percent(now) }"
          :data-tip="row.nowLabel"
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 一周七行共用一条时间轴：左侧是星期，右侧每 3 小时一条竖线，6 的倍数处略深。 */
.long-task-week {
  --week-name: 44px;
  --week-row: 30px;
  --week-grid: color-mix(in srgb, var(--settings-border) 70%, transparent);
  --week-grid-strong: var(--settings-border);
  display: grid;
  min-width: 0;
  padding: 12px 16px 14px;
  border: 1px solid var(--settings-border);
  border-radius: var(--settings-radius);
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-surface);
}

.long-task-week-axis {
  position: relative;
  height: 18px;
  margin: 0 0 4px var(--week-name);
  color: var(--mower-text-muted);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  line-height: 18px;
}

.long-task-week-hour {
  position: absolute;
  top: 0;
  transform: translateX(-50%);
  white-space: nowrap;
}

.long-task-week-hour:first-child {
  transform: none;
}

.long-task-week-hour:last-child {
  transform: translateX(-100%);
}

.long-task-week-row {
  display: grid;
  grid-template-columns: var(--week-name) minmax(0, 1fr);
  align-items: center;
  height: var(--week-row);
}

.long-task-week-name {
  justify-self: start;
  padding: 1px 7px;
  border-radius: 999px;
  color: var(--mower-text-muted);
  font-size: 12px;
  line-height: 18px;
}

.long-task-week-row--today .long-task-week-name {
  background: var(--mower-primary-block);
  color: var(--mower-primary-text);
  font-weight: 600;
}

/* 竖线画在每一行的轨道上，七行首尾相接，看起来是贯通的网格。 */
.long-task-week-track {
  position: relative;
  height: 100%;
  background:
    linear-gradient(var(--week-grid-strong), var(--week-grid-strong)) 0 0 / 1px 100% no-repeat,
    linear-gradient(var(--week-grid-strong), var(--week-grid-strong)) 100% 0 / 1px 100% no-repeat,
    repeating-linear-gradient(
      90deg,
      transparent 0 calc(12.5% - 1px),
      var(--week-grid) calc(12.5% - 1px) 12.5%
    );
}

.long-task-week-row + .long-task-week-row .long-task-week-track {
  box-shadow: inset 0 1px 0 color-mix(in srgb, var(--settings-border) 45%, transparent);
}

/* 一块时段：浅色底和同色细边，放得下时写出任务名和起止时间。 */
.long-task-week-block {
  position: absolute;
  top: 4px;
  bottom: 4px;
  box-sizing: border-box;
  min-width: 3px;
  overflow: hidden;
  border-radius: calc(6px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: color-mix(in srgb, var(--block-color) 22%, var(--mower-surface));
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--block-color) 40%, transparent);
  color: color-mix(in srgb, var(--block-color) 70%, var(--mower-text));
  container-type: inline-size;
  cursor: pointer;
  touch-action: pan-y;
  user-select: none;
  transition: box-shadow 120ms ease;
}

.long-task-week-block--movable {
  cursor: grab;
}

/* 两端各有一条可以按住的窄边，指针移到窄边上时显示一道短竖线，表示可以左右拖动。 */
.long-task-week-handle {
  position: absolute;
  top: 0;
  bottom: 0;
  z-index: 1;
  width: min(8px, 33.333%);
  cursor: ew-resize;
}

.long-task-week-handle--start {
  left: 0;
}

.long-task-week-handle--end {
  right: 0;
}

.long-task-week-handle::after {
  position: absolute;
  top: 25%;
  bottom: 25%;
  left: 50%;
  width: min(2px, 100%);
  transform: translateX(-50%);
  border-radius: 1px;
  background: var(--block-color);
  content: '';
  opacity: 0;
  transition: opacity 120ms ease;
}

.long-task-week-handle:hover::after {
  opacity: 0.75;
}

/* 拖动中整个本周安排使用同一种指针，不会因为经过别的色块而闪变。 */
.long-task-week--dragging-move,
.long-task-week--dragging-move * {
  cursor: grabbing !important;
}

.long-task-week--dragging-start,
.long-task-week--dragging-start *,
.long-task-week--dragging-end,
.long-task-week--dragging-end * {
  cursor: ew-resize !important;
}

/* 指向或编辑某一段时，它的色块加一圈描边；其他色块保持原样，不会忽明忽暗。 */
.long-task-week-block:hover,
.long-task-week-block--focused {
  box-shadow: inset 0 0 0 1.5px var(--block-color);
}

.long-task-week-block--conflict {
  background:
    repeating-linear-gradient(
      135deg,
      transparent 0 5px,
      color-mix(in srgb, var(--mower-error) 22%, transparent) 5px 8px
    ),
    color-mix(in srgb, var(--block-color) 22%, var(--mower-surface));
  box-shadow: inset 0 0 0 1px var(--mower-error);
}

.long-task-week-block-text {
  display: flex;
  align-items: center;
  gap: 6px;
  height: 100%;
  padding: 0 7px;
  font-size: 11.5px;
  line-height: 1;
  white-space: nowrap;
}

.long-task-week-block-title {
  overflow: hidden;
  font-weight: 600;
  text-overflow: ellipsis;
}

.long-task-week-block-time {
  flex: none;
  font-variant-numeric: tabular-nums;
  opacity: 0.85;
}

@container (max-width: 150px) {
  .long-task-week-block-title {
    display: none;
  }
}

@container (max-width: 64px) {
  .long-task-week-block-text {
    display: none;
  }
}

/* 现在的时刻：只标在今天这一行。 */
.long-task-week-now {
  position: absolute;
  top: 1px;
  bottom: 1px;
  width: 2px;
  margin-left: -1px;
  border-radius: 1px;
  background: var(--mower-error);
  pointer-events: none;
}

.long-task-week-now::before {
  position: absolute;
  top: -3px;
  left: -2px;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--mower-error);
  content: '';
}

@container long-task-panel (max-width: 600px) {
  .long-task-week {
    --week-name: 38px;
    padding-inline: 10px;
  }

  .long-task-week-hour--minor {
    display: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .long-task-week-block,
  .long-task-week-handle::after {
    transition: none;
  }
}
</style>
