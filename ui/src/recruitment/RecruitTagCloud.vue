<script setup>
import { ref, computed, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { arrangeCloud, frequency, textPositions, wrap } from './tagCloud'
import { clamp, pct, tagColor, stamp } from './tagStatistics'
import { createCloudSway, durationMs, reduced, useTagMotion } from './useTagMotion'
import { isRareTag } from './tags'

const props = defineProps({
  rows: Array,
  total: Number,
  compared: Array,
  visited: String,
  center: String,
  initial: String
})
const emit = defineEmits(['open', 'center', 'highlight'])
const fieldRef = ref(null),
  foot = ref(null)
const { motion } = useTagMotion(fieldRef)
const items = computed(() => props.rows.filter((r) => r.n > 0))
const current = ref(props.initial)
const active = computed(
  () => items.value.find((row) => row.tag === current.value) || items.value[0]
)
const reading = ref(false)
const mobile = ref(false)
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
  if (tag) {
    reading.value = true
    inspect(tag, true)
  } else {
    reading.value = false
    const h = fieldRef.value.lens
    if (h) inspect(h.center, true)
  }
}
function select(tag) {
  const h = fieldRef.value.lens
  const item = h?.items.find((v) => v.tag === tag)
  if (item) h.snap(item)
  else if (!h) inspect(tag, true)
}
defineExpose({ preview, select })
function open(e) {
  const tag = e.target.closest('[data-tag]')?.dataset.tag
  if (tag && !e.defaultPrevented && (!fieldRef.value.dragged || !e.detail)) emit('open', tag)
}
function detach(field) {
  sway?.stop()
  sway = null
  if (field.lens) cancelAnimationFrame(field.lens.raf)
  field.lens = null
  field.dragged = false
  field.classList.remove('panning')
  for (const key of [
    'pointerdown',
    'pointermove',
    'pointerup',
    'pointercancel',
    'lostpointercapture',
    'pointerleave',
    'focusin',
    'focusout'
  ])
    field['on' + key] = null
}

function setupTouch(field, h) {
  let gestureBlocked = false
  function nearest(x, y) {
    const sq = (p) => (wrap(p.x - x, 4) * 1.1) ** 2 + wrap(p.y - y, 7) ** 2
    return h.items.reduce((a, b) => (sq(b) < sq(a) ? b : a))
  }
  h.paint = () => {
    const { W, H } = h
    const near = nearest(h.x, h.y)
    const project = (t, k) => 0.5 + k * t + (0.5 - 0.5 * k) * Math.sin(Math.PI * t)
    for (const item of h.items) {
      const dx = wrap(item.x - h.x, 4),
        dy = wrap(item.y - h.y, 7)
      const l = W * project(Math.max(-0.5, (dx - item.w / 2) / 4), 0.21)
      const r = W * project(Math.min(0.5, (dx + item.w / 2) / 4), 0.21)
      const top = H * project(clamp((dy - 0.5) / 6.35, -0.5, 0.5), 0.04)
      const bottom = H * project(clamp((dy + 0.5) / 6.35, -0.5, 0.5), 0.04)
      const w = r - l,
        height = bottom - top
      const focus = Math.exp(-(0.94 * dx * dx + 0.65 * dy * dy))
      const target = 13.5 + item.freq * (Math.min(46, W * 0.133, H * 0.145) - 13.5)
      const font = Math.max(
        0,
        Math.min((w - 7) / item.tag.length, (height - 5) / 1.13, target * (0.94 + 0.13 * focus))
      )
      const opacity = Math.min(
        clamp((2 - Math.abs(dx)) * 6, 0, 1),
        clamp((3.5 - Math.abs(dy)) * 3, 0, 1),
        clamp((font - 10) / 3, 0, 1)
      )
      const text = item.el.firstElementChild
      item.el.style.transform = 'translate3d(' + l + 'px,' + top + 'px,0)'
      item.el.style.width = w + 'px'
      item.el.style.height = height + 'px'
      item.el.style.opacity = String(opacity * (0.81 + 0.19 * focus))
      item.el.style.pointerEvents = opacity < 0.28 ? 'none' : 'auto'
      item.el.style.touchAction =
        Math.abs(dx) > 1.35 || Math.abs(dy) > 2.5 ? 'pan-y pinch-zoom' : 'pinch-zoom'
      text.style.transform = 'scale(' + Math.max(0.01, font / 32) + ')'
    }
    if (h.center !== near.tag) {
      h.center = near.tag
      if (h.drag) highlight(near.tag)
      inspect(near.tag, true)
    }
  }
  h.snap = (item) => {
    cancelAnimationFrame(h.raf)
    h.pin = item.tag
    emit('center', item.tag)
    const x = item.x + wrap(h.x - item.x, 4),
      y = item.y + wrap(h.y - item.y, 7),
      now = performance.now()
    const distance = Math.hypot(x - item.x, y - item.y)
    const duration =
      reduced() || distance < 0.005 ? 0 : durationMs * (0.76 + Math.min(0.45, distance * 0.18))
    const frame = (t) => {
      if (!field.isConnected || field.lens !== h) return
      const u = duration ? clamp((t - now) / duration, 0, 1) : 1
      const rest = (1 - u) ** 3 * Math.cos(4.1 * u)
      h.x = item.x + (x - item.x) * rest
      h.y = item.y + (y - item.y) * rest
      h.paint()
      if (u < 1) h.raf = requestAnimationFrame(frame)
      else {
        h.raf = 0
        field.classList.remove('panning')
        highlight('')
        inspect(item.tag, false)
      }
    }
    frame(now)
  }
  field.onpointerdown = (e) => {
    if (e.button !== 0 || !e.isPrimary) return
    cancelAnimationFrame(h.raf)
    h.raf = 0
    gestureBlocked = false
    field.dragged = false
    const now = performance.now()
    h.drag = {
      id: e.pointerId,
      x: e.clientX,
      y: e.clientY,
      ox: h.x,
      oy: h.y,
      px: e.clientX,
      py: e.clientY,
      at: now,
      vx: 0,
      vy: 0
    }
  }
  field.onpointermove = (e) => {
    const d = h.drag
    if (!d || d.id !== e.pointerId) return
    const dx = e.clientX - d.x,
      dy = e.clientY - d.y
    if (!gestureBlocked && Math.hypot(dx, dy) < 6) return
    if (!gestureBlocked) {
      gestureBlocked = true
      field.dragged = true
      field.setPointerCapture(e.pointerId)
      field.classList.add('panning')
    }
    const now = performance.now()
    const dt = Math.max(8, now - d.at)
    d.vx = (0.65 * (d.px - e.clientX)) / dt + 0.35 * d.vx
    d.vy = (0.65 * (d.py - e.clientY)) / dt + 0.35 * d.vy
    d.px = e.clientX
    d.py = e.clientY
    d.at = now
    h.x = d.ox - dx / h.dx
    h.y = d.oy - dy / h.dy
    if (!h.raf)
      h.raf = requestAnimationFrame(() => {
        h.raf = 0
        if (field.lens === h) h.paint()
      })
  }
  const release = (e) => {
    const d = h.drag
    if (!d || d.id !== e.pointerId) return
    h.drag = null
    const momentum =
      gestureBlocked && performance.now() - d.at < 85 && e.type === 'pointerup' && !reduced()
        ? 75
        : 0
    const target = nearest(
      h.x + clamp((momentum * d.vx) / h.dx, -0.87, 0.87),
      h.y + clamp((momentum * d.vy) / h.dy, -1, 1)
    )
    if (gestureBlocked || e.type !== 'pointerup' || !e.target.closest('.cell')) h.snap(target)
  }
  field.onpointerup = field.onpointercancel = release
  field.onlostpointercapture = (e) => {
    if (e.target === field) release(e)
  }
  field.onpointerleave = (e) => {
    if (h.drag && !gestureBlocked) release(e)
  }
  field.onfocusin = (e) => {
    if (!e.target.matches(':focus-visible')) return
    const item = h.items.find((v) => v.el === e.target)
    if (item && !field.restoring) h.snap(item)
  }
}

function draw(animate = false) {
  const field = fieldRef.value
  if (!field) return
  const W = field.clientWidth,
    H = field.clientHeight,
    rows = items.value
  if (!W || !H || !rows.length) return
  const narrow = field.closest('.rc-insights').clientWidth <= 720
  const buttons = Array.from(field.children)
  if (narrow !== mobile.value) {
    leave()
    detach(field)
    for (const btn of buttons) {
      btn.removeAttribute('style')
      btn.firstElementChild.style.removeProperty('transform')
      btn._place = null
    }
    mobile.value = narrow
  }
  if (narrow) {
    if (!field.lens) {
      field.lens = { x: 0, y: 0, items: [], drag: null, raf: 0, center: '', pin: '' }
      setupTouch(field, field.lens)
    }
    const h = field.lens
    const slots = textPositions(rows, props.total)
    h.dx = W * 0.35 * clamp(rows.length / 27, 0.55, 1)
    h.dy = H * 0.225
    h.W = W
    h.H = H
    h.items = rows.map(({ tag, n }, i) => {
      const el = buttons[i]
      const freq = frequency(n, props.total)
      el.style.fontWeight = freq > 0.62 || isRareTag(tag) ? '650' : '460'
      return { ...slots[i], tag, el, freq }
    })
    const target = h.items.find((it) => it.tag === (h.pin || props.center)) || h.items[0]
    if (!h.pin) {
      h.x = target.x
      h.y = target.y
      h.pin = target.tag
    }
    if (animate || h.pin !== target.tag) h.snap(target)
    else h.paint()
    return
  }
  sway ??= createCloudSway(field)
  field.onpointermove = (event) => {
    sway.move(event)
    show(event)
  }
  field.onpointerleave = field.onpointercancel = field.onfocusout = leave
  field.onfocusin = (e) => {
    if (e.target.matches(':focus-visible')) show(e)
  }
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
  draw()
  observer = new ResizeObserver(() => draw())
  observer.observe(fieldRef.value)
})
onBeforeUnmount(() => {
  observer?.disconnect()
  clearTimeout(pending)
  if (fieldRef.value) detach(fieldRef.value)
})
</script>

<template>
  <div
    ref="fieldRef"
    class="cloudField"
    :class="{ lens: mobile, isReading: reading, complete: compared.length === rows.length }"
    role="group"
    aria-label="点击标签打开详情，字号表示出现率"
    @click="open"
  >
    <button
      v-for="row in items"
      :key="row.tag"
      type="button"
      :data-tag="row.tag"
      :class="[
        mobile ? 'cell' : 'word',
        { lit: row === active, visited: visited === row.tag, compared: compared.includes(row.tag) }
      ]"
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
