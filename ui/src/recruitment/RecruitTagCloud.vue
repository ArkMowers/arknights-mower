<script setup>
import { ref, computed, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { arrangeCloud } from './tagCloud'
import { pct, tagColor, stamp } from './tagStatistics'
import { createCloudSway, useTagMotion } from './useTagMotion'
import { isRareTag } from './tags'

const props = defineProps({
  rows: Array,
  total: Number,
  compared: Array,
  visited: String,
  initial: String
})
const emit = defineEmits(['open', 'highlight'])
const fieldRef = ref(null),
  foot = ref(null)
const { motion } = useTagMotion(fieldRef)
const items = computed(() => props.rows.filter((r) => r.n > 0))
const current = ref(props.initial)
const active = computed(
  () => items.value.find((row) => row.tag === current.value) || items.value[0]
)
const reading = ref(false)
let observer, pending, hovered, sway
function highlight(tag) {
  emit('highlight', tag)
}
function inspect(tag, animate) {
  if (tag === current.value) return
  current.value = tag
  if (animate)
    nextTick(() => {
      foot.value?.querySelectorAll('.cloudFocus,strong').forEach((item) =>
        motion(
          item,
          [
            { opacity: 0.48, transform: 'translateY(2px)' },
            { opacity: 1, transform: 'none' }
          ],
          0.4
        )
      )
    })
}
function show(event) {
  if (!fieldRef.value) return
  if (event.type === 'pointermove') sway?.move(event)
  const btn = event.target.closest('.word')
  if (!btn || fieldRef.value.restoring || event.pointerType === 'touch' || hovered === btn) return
  hovered = btn
  clearTimeout(pending)
  const commit = () => {
    reading.value = true
    inspect(btn.dataset.tag, true)
    highlight(btn.dataset.tag)
  }
  if (event.type === 'pointermove') pending = setTimeout(commit, 35)
  else commit()
}
function leave() {
  clearTimeout(pending)
  hovered = null
  reading.value = false
  highlight('')
}
function preview(tag) {
  reading.value = !!tag
  if (tag) inspect(tag, true)
}
function select(tag) {
  inspect(tag, true)
}
defineExpose({ preview, select })
function open(e) {
  const tag = e.target.closest('[data-tag]')?.dataset.tag
  if (tag && !e.defaultPrevented) emit('open', tag)
}
function draw(animate = false) {
  const field = fieldRef.value
  if (!field) return
  const W = field.clientWidth,
    H = field.clientHeight,
    rows = items.value
  if (!W || !H || !rows.length) return
  const buttons = Array.from(field.children)
  const placed = arrangeCloud(
    W,
    H,
    rows,
    props.total,
    window.matchMedia('(pointer:coarse)').matches
  )
  for (const entry of placed) {
    const { tag, index, w, h, x, y, font, score } = entry
    const btn = buttons[index],
      before = btn._place
    Object.assign(btn.style, {
      left: x + 'px',
      top: y + 'px',
      width: w + 'px',
      height: h + 'px',
      fontSize: font + 'px',
      fontWeight: score > 0.5 ? 660 : isRareTag(tag) ? 610 : 480
    })
    if (animate && before) {
      const dx = before.x + before.w / 2 - x - w / 2,
        dy = before.y + before.h / 2 - y - h / 2
      const from = 'translate(' + dx + 'px,' + dy + 'px) scale(' + before.font / font + ')'
      if (Math.abs(dx) + Math.abs(dy) + Math.abs(font - before.font) > 0.01)
        motion(
          btn,
          [
            { transform: from, opacity: 1 },
            { opacity: 0.53, offset: 0.35 },
            { transform: 'none', opacity: 1 }
          ],
          1
        )
    } else if (animate)
      motion(
        btn,
        [
          { opacity: 0, transform: 'scale(.85)' },
          { opacity: 1, transform: 'none' }
        ],
        0.65,
        0.22
      )
    btn._place = entry
  }
}
watch(
  items,
  () => {
    leave()
    draw(true)
  },
  { flush: 'post' }
)
onMounted(() => {
  sway = createCloudSway(fieldRef.value)
  draw()
  observer = new ResizeObserver(() => draw())
  observer.observe(fieldRef.value)
})
onBeforeUnmount(() => {
  observer?.disconnect()
  clearTimeout(pending)
  sway?.stop()
})
</script>

<template>
  <div
    ref="fieldRef"
    class="cloudField"
    :class="{ isReading: reading, complete: compared.length === rows.length }"
    role="group"
    aria-label="点击标签打开详情，字号表示出现率"
    @pointermove="show"
    @pointerleave="leave"
    @pointercancel="leave"
    @focusin="$event.target.matches(':focus-visible') && show($event)"
    @focusout="leave"
    @click="open"
  >
    <button
      v-for="row in items"
      :key="row.tag"
      type="button"
      :data-tag="row.tag"
      class="word"
      :class="{
        lit: row === active,
        visited: visited === row.tag,
        compared: compared.includes(row.tag)
      }"
      :aria-label="
        row.tag + '，出现 ' + row.n + ' 次，出现率 ' + pct(row.n, total) + '，打开标签详情'
      "
    >
      <span class="itemName" :style="{ '--word': tagColor(row.tag, compared) }">{{ row.tag }}</span>
    </button>
  </div>
  <button
    v-if="active"
    ref="foot"
    type="button"
    class="cloudInspect"
    :style="{ '--word': tagColor(active.tag, compared) }"
    @click="emit('open', active.tag)"
  >
    <span class="cloudFocus">{{ active.tag }}</span>
    <span class="cloudStat"
      ><small>出现次数</small><strong>{{ active.n }}<em>次</em></strong></span
    >
    <span class="cloudStat"
      ><small>出现率</small><strong>{{ pct(active.n, total) }}</strong></span
    >
    <span class="cloudStat when"
      ><small>上次出现</small
      ><strong
        >{{ stamp(active.last_seen_at)[0] }}<em>{{ stamp(active.last_seen_at)[1] }}</em></strong
      ></span
    >
  </button>
</template>
