<script setup>
import { computed, inject, ref, nextTick, watch, onMounted, onBeforeUnmount } from 'vue'
import RecruitQuickChoice from './RecruitQuickChoice.vue'
import { commandFor } from './actions'
import { officeCurrent } from './office'
import { evaluateRecruitmentBase } from './baseStaffing'
import { isRareTag } from './tags'
import RecruitBaseStaffing from './RecruitBaseStaffing.vue'
import ZoomCheck from '@vicons/tabler/es/ZoomCheck'
import RecruitSettings from './RecruitSettings.vue'
import RecruitLiveSlot from './RecruitLiveSlot.vue'
import { manualDraftsKey } from './manual'
import {
  canSubmitManualChoice,
  currentSlots,
  liveState,
  nextNotice,
  previewTransition,
  rotateNextSlot,
  slotTagColor
} from './liveSlots'
import { usePermitDrag } from './usePermitDrag'
import { itemIconUrl, number, shortTime } from './format'

const props = defineProps({
  commands: { type: Object, default: () => ({}) },
  commandError: String,
  submitting: Boolean,
  overview: { type: Object, default: () => ({ slots: [], generated_at: null }) },
  office: { type: Object, default: null },
  inventory: { type: Object, default: () => ({ items: [], account_known: false }) },
  settings: { type: Object, default: () => ({}) },
  activeSlot: { type: Number, default: null },
  active: { type: Boolean, default: true },
  expanded: Boolean,
  saving: Boolean,
  feedbackFor: Function,
  loading: Boolean,
  statsLoading: Boolean,
  manualItems: { type: Array, default: () => [] }
})

const emit = defineEmits([
  'command',
  'open-pending',
  'choose',
  'change-choice',
  'cancel-order',
  'calculate'
])
const brokenIcons = ref(new Set())
const settingsOpen = ref(false)
let settingsTrigger
function openSettings(event) {
  if (settingsOpen.value) return closeSettings()
  cancel()
  settingsTrigger = event.currentTarget
  settingsOpen.value = true
}
function closeSettings() {
  settingsOpen.value = false
  nextTick(() => settingsTrigger?.focus({ preventScroll: true }))
}

function markIconBroken(name) {
  if (brokenIcons.value.has(name)) return
  brokenIcons.value = new Set([...brokenIcons.value, name])
}

function inventoryItem(label, itemId) {
  const rows = Array.isArray(props.inventory?.items) ? props.inventory.items : []
  const row = rows.find((item) => item?.name === label || item?.item_id === itemId)
  const value = Number.isInteger(row?.count) && row.count >= 0 ? row.count : null
  return { label, value, at: value === null ? null : row.observed_at }
}

function stockTip(item) {
  if (item.value === null) return `${item.label}\n暂无库存记录，请先扫描仓库`
  const at = shortTime(item.at)
  if (item.adjusted)
    return [
      item.label + '可用 ' + item.value,
      item.reserved ? '排队占用 ' + item.reserved + ' 张' : '',
      item.spent ? '上次扫描后已使用 ' + item.spent + ' 张' : '',
      at ? '上次记录于 ' + at : ''
    ]
      .filter(Boolean)
      .join('\n')
  return at ? `${item.label}库存\n上次记录于 ${at}` : `${item.label}库存`
}

const resourceItems = computed(() => {
  const expedited = props.overview?.base?.expedited_permit || null
  const expeditedCount =
    Number.isInteger(expedited?.count) && expedited.count >= 0 ? expedited.count : null
  return [
    inventoryItem('招聘许可', '7001'),
    {
      label: '加急许可',
      value: expeditedCount,
      at: expeditedCount === null ? null : expedited.observed_at
    },
    inventoryItem('高级凭证', '4004'),
    inventoryItem('资质凭证', '4005')
  ].map((item, i) => {
    const stock = props.commands.stock?.[actions[i]]
    if (!Number.isInteger(stock?.count) || stock.count < 0) return item
    return {
      ...item,
      value: stock.count,
      at: stock.observed_at,
      adjusted: stock.reserved || stock.spent,
      reserved: stock.reserved,
      spent: stock.spent
    }
  })
})

const autoState = computed(() => {
  const enabled = props.settings?.recruit_enable
  if (enabled === true) return '自动公招已开启'
  if (enabled === false) return '自动公招已关闭'
  return '自动公招状态未知'
})

const policySummary = computed(() => {
  const s = props.settings || {}
  const gap =
    typeof s.recruit_gap === 'number' && Number.isFinite(s.recruit_gap)
      ? `${s.recruit_gap} 小时`
      : '—'
  const threshold =
    typeof s.recruitment_permit === 'number' && Number.isFinite(s.recruitment_permit)
      ? `招聘许可达到 ${s.recruitment_permit} 张时才自动招募`
      : '未设置'
  let five = '未设置'
  if (s.recruit_auto_5 === 1) five = '自动招募'
  else if (s.recruit_auto_5 === 2) {
    five = s.recruit_auto_only5 ? '只有一种组合时自动招募，否则手动选择' : '手动选择标签'
  }
  const robot = s.recruit_auto_robot
    ? '符合条件时自动招募未满潜的支援机械，时长 3 小时 50 分'
    : s.recruit_robot === false
      ? '不保留标签'
      : '保留标签'
  return [
    { label: '检查间隔', value: gap },
    { label: '三星招募', value: threshold },
    { label: '五星招募', value: five },
    { label: '支援机械', value: robot }
  ]
})

const policyTip = computed(() =>
  [autoState.value, ...policySummary.value.map((row) => `${row.label} ${row.value}`)].join('\n')
)

const drafts = inject(manualDraftsKey, {})
const now = ref(Math.floor(Date.now() / 1000))
const liveSlots = ref([])
const hoveredPermit = ref(null)
const request = ref(null),
  root = ref(),
  decline = ref()
const source = computed(() => currentSlots(props.overview, props.manualItems))
const previews = computed(() =>
  Object.fromEntries((props.commands.actions || []).map((item) => [item.slot, commandFor(item)]))
)
const editing = ref(null),
  board = ref()
const rows = computed(() =>
  source.value.map((row) =>
    liveState(
      row,
      previews.value[row.slot],
      now.value,
      props.commands.errors?.find((failure) => failure.slot === row.slot)
    )
  )
)
const focused = computed(() => rows.value.find((r) => r.key === editing.value?.key))
function canCarry({ slot, key, tags }) {
  const row = rows.value.find((r) => r.slot === slot && r.key === key)
  return !!(
    row?.canStart &&
    !row.preview &&
    tags.length &&
    tags.length <= 3 &&
    tags.every((t) => row.tags.includes(t))
  )
}
function calculate(row) {
  if (mode.value || request.value || !row.tags.length) return
  emit('calculate', row)
}
function leaveBoard() {
  cancel()
  editing.value = null
  request.value = null
  settingsOpen.value = false
}
let restoring = false
// 带回的选法只属于本次编辑。取消、离开或更换标签组时随编辑面板一起清除。
function resumeChoice(choice) {
  if (!canCarry(choice)) return
  restoring = true
  editing.value = { key: choice.key, tags: [...choice.tags], minutes: choice.minutes }
  nextTick(() => {
    restoring = false
  })
}
defineExpose({ canCarry, resumeChoice, leaveBoard, openSettings, settingsOpen })
const staffing = computed(() => evaluateRecruitmentBase(props.overview.base, { full: false }))
const officeCount = computed(
  () => officeCurrent(props.office?.latest, now.value, staffing.value).available
)
const confirmRow = computed(() => rows.value.find((r) => r.key === request.value?.key))
const notice = computed(() => {
  if (request.value?.action === 'cancel') return { text: '手动招募' }
  if (request.value)
    return {
      text: request.value.action === 'refresh' ? '将使用 1 次刷新' : '将使用 1 张加急许可'
    }
  if (mode.value === 'check')
    return { text: held.value ? '拖到要检查的公招位' : '选择要检查的公招位' }
  if (mode.value === 'refresh') return { text: '选择要刷新的公招位' }
  if (held.value)
    return { text: mode.value === 'rush' ? '拖到要加急的公招位' : '拖到要招募的公招位' }
  if (mode.value && mode.value === hoveredPermit.value) return { text: '再点一次取消选择' }
  if (mode.value)
    return { text: mode.value === 'rush' ? '选择要加急的公招位' : '选择要招募的公招位' }
  if (hoveredPermit.value && enabled(hoveredPermit.value)) return { text: '点击选择，长按拖动' }
  return nextNotice(rows.value)
})
const limited = computed(
  () =>
    props.settings?.recruit_enable === true &&
    resourceItems.value[0].value !== null &&
    resourceItems.value[0].value < props.settings.recruitment_permit
)
const activeError = computed(() => {
  if (props.commandError) return props.commandError
  for (const row of source.value) {
    const feedback = props.feedbackFor?.(row.slot)
    if (
      feedback?.tone === 'error' &&
      (feedback.action === 'cancel' || row.key === editing.value?.key)
    )
      return feedback.text
  }
  return ''
})
const actions = ['hire', 'rush']
const supplies = computed(() =>
  resourceItems.value.map((item, i) => ({ ...item, action: actions[i], tip: stockTip(item) }))
)
const { mode, held, ghost, begin, move, end, click, cancel } = usePermitDrag(pick, board, root)
const checking = computed(() => mode.value === 'check')
const checkStatus = computed(() =>
  checking.value ? notice.value.text : activeError.value || notice.value?.text
)
function canUse(row, action) {
  if (props.loading || props.submitting || row.executing || !action) return false
  if (action === 'check') return row.canCheck && !props.saving
  if (row.preview?.check) return false
  if (action === 'collect') return row.status === 'completed' && !row.preview
  if (action === 'cancel') return row.pending?.status === 'queued' && !props.saving
  if (action === 'refresh')
    return (
      row.canStart &&
      officeCount.value !== null &&
      officeCount.value > Object.values(previews.value).filter((p) => p.refresh).length
    )
  const available = resourceItems.value[actions.indexOf(action)]?.value
  if (available === 0) return false
  return action === 'rush' ? row.canRush : row.canStart
}
function enabled(action) {
  return (
    !settingsOpen.value &&
    !editing.value &&
    !request.value &&
    rows.value.some((row) => canUse(row, action))
  )
}
function startEdit(row) {
  if (mode.value || request.value || editing.value) return
  if (props.activeSlot === row.slot) emit('open-pending', row.slot)
  editing.value = { key: row.key }
}
function pick(slot) {
  const row = rows.value.find((r) => r.slot === slot)
  const action = mode.value
  if (!row || !canUse(row, action)) return
  cancel()
  if (action === 'check') return preview(row, action)
  if (action === 'hire') return startEdit(row)
  if (action === 'refresh' && !row.tags.some(isRareTag)) return preview(row, 'refresh')
  ask(row, action)
}
function ask(row, action) {
  if (!canUse(row, action)) return
  cancel()
  request.value = { key: row.key, action }
  nextTick(() => decline.value?.focus({ preventScroll: true }))
}
function decide(accept) {
  const row = confirmRow.value,
    action = request.value?.action
  request.value = null
  if (!row) return
  if (accept && canUse(row, action)) {
    if (action === 'cancel') emit('cancel-order', row.pending.id)
    else preview(row, action)
    if (focused.value) cancelEdit(row)
  }
  nextTick(() => {
    const slot = board.value?.querySelector('.live-slot[data-slot="' + row.slot + '"]')
    const focus =
      board.value?.querySelector('.slot-focus .submit') ||
      slot?.querySelector(accept ? '.undo' : '.live__row')
    focus?.focus({ preventScroll: true })
  })
}
function preview(row, action, choice) {
  if (props.submitting || row.executing) return
  if (action === 'undo' ? !row.preview : !canUse(row, action)) return
  if (previewTransition(row, action, choice) === row.preview) return
  emit('command', { row, action, choice })
}
function details(row) {
  editing.value = null
  emit('open-pending', row.slot)
}
function confirm(row, choice) {
  if (row.key !== editing.value?.key) return
  if (row.pending) {
    if (
      props.saving ||
      row.pending.status !== 'awaiting_choice' ||
      !canSubmitManualChoice(row.pending.combinations, choice.tags, choice.minutes)
    )
      return
    drafts[row.pending.id] = choice.tags
    emit('choose', { id: row.pending.id, tags: [...choice.tags], minutes: choice.minutes })
    return
  }
  preview(row, 'hire', choice)
  cancelEdit(row)
}
function cancelEdit(row) {
  editing.value = null
  nextTick(() =>
    board.value
      ?.querySelector('.live-slot[data-slot="' + row.slot + '"] .open-slot')
      ?.focus({ preventScroll: true })
  )
}
// 以实际格子为起点裁切整块面板，移动底纹数字时不缩放正文。
function animateSlot(el, done, leaving = false) {
  const slot = board.value?.querySelector('.live-slot[data-slot="' + el.dataset.slot + '"]')
  if (
    !props.active ||
    (!leaving && restoring) ||
    !slot ||
    !el.animate ||
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  )
    return done()
  const a = slot.getBoundingClientRect(),
    b = el.getBoundingClientRect()
  const clip = [a.top - b.top, b.right - a.right, b.bottom - a.bottom, a.left - b.left]
    .map((x) => Math.max(0, x) + 'px')
    .join(' ')
  const first = slot.querySelector('.slot-number').getBoundingClientRect()
  const numeral = el.querySelector('.slot-number'),
    last = numeral.getBoundingClientRect()
  const duration = leaving ? 400 : 500
  const easing = leaving ? 'cubic-bezier(.45,.02,.2,1)' : 'cubic-bezier(.2,.78,.16,1)'
  function play(target, frames, span = 1, delay = 0) {
    return target.animate(leaving ? frames.reverse() : frames, {
      duration: duration * span,
      delay: duration * delay,
      easing,
      fill: 'both'
    })
  }
  const effects = [
    play(el, [{ clipPath: 'inset(' + clip + ')' }, { clipPath: 'inset(0px 0px 0px 0px)' }]),
    play(el, [{ opacity: 0 }, { opacity: 1 }], 0.32, leaving ? 0.68 : 0),
    play(numeral, [
      {
        transform:
          'translate(' +
          (first.left - last.left) +
          'px,' +
          (first.top - last.top) +
          'px) scale(' +
          first.height / last.height +
          ')'
      },
      { transform: 'none' }
    ])
  ]
  const x = (a.left - b.left + (a.width - b.width) / 2) * 0.26,
    y = (a.top - b.top + (a.height - b.height) / 2) * 0.22
  Array.from(el.children)
    .filter((c) => c !== numeral)
    .forEach((part, j) => {
      effects.push(
        play(
          part,
          [
            { opacity: 0, transform: 'translate(' + x + 'px,' + y + 'px) scale(.93)' },
            { opacity: 1, transform: 'none' }
          ],
          0.66,
          leaving ? 0 : 0.12 + j * 0.055
        )
      )
    })
  el.finishMotion = () => {
    effects.forEach((effect) => effect.cancel())
    delete el.finishMotion
  }
  effects[0].onfinish = () => {
    el.finishMotion?.()
    done()
  }
}
function leave(el, done) {
  el.inert = true
  animateSlot(el, done, true)
}
watch(source, (slots) => {
  if (!slots.some((s) => s.key === editing.value?.key)) editing.value = null
})
watch(
  () => props.expanded,
  () => {
    cancel()
  }
)
watch(rows, (list) => {
  if (
    request.value &&
    !list.some((r) => r.key === request.value.key && canUse(r, request.value.action))
  )
    request.value = null
  if (mode.value && !enabled(mode.value)) cancel()
})
watch(
  () => props.active,
  (active) => {
    if (active) now.value = Math.floor(Date.now() / 1000)
  }
)
let timer
onMounted(() => {
  const motion = window.matchMedia('(prefers-reduced-motion: reduce)')
  let ticks = 0
  let lastSlot = 0
  timer = setInterval(() => {
    if (!props.active || document.hidden) return
    now.value = Math.floor(Date.now() / 1000)
    const slots = liveSlots.value
    if (
      motion.matches ||
      settingsOpen.value ||
      request.value ||
      mode.value ||
      editing.value ||
      props.expanded ||
      !board.value
    ) {
      ticks = 0
      return
    }
    if (++ticks < 3) return
    ticks = 0
    lastSlot = rotateNextSlot(slots, lastSlot)
  }, 1000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>
<template>
  <section ref="root" class="current" aria-label="当前公招">
    <div class="cmd rc-panel">
      <header class="cmd__head">
        <div class="summary">
          <h2 :data-tip="policyTip" tabindex="0">公开招募</h2>
          <button
            type="button"
            class="check-slot"
            data-permit="check"
            :aria-label="checking ? '取消选择公招位' : '检查公招位'"
            :aria-pressed="checking"
            :class="{ 'has-status': checkStatus, held: held && checking }"
            :disabled="!enabled('check')"
            :data-tip="activeError || undefined"
            @pointerdown="begin($event, 'check')"
            @pointermove="move"
            @pointerup="end"
            @pointercancel="cancel"
            @click="click($event, 'check')"
            @contextmenu.prevent
          >
            <span
              v-if="checkStatus"
              class="slot-notice"
              :class="{ 'submit-error': activeError && !checking }"
              :style="{ color: activeError ? undefined : slotTagColor(notice?.tag) }"
              :role="activeError && !checking ? 'alert' : 'status'"
              ><span :key="checkStatus" class="rc-reveal">{{ checkStatus }}</span></span
            >
            <span class="check-label"><ZoomCheck aria-hidden="true" />检查公招位</span>
          </button>
        </div>
        <ul id="recruit-resources" class="cmd__stock" aria-label="公招物资库存">
          <li v-for="item in supplies" :key="item.label" :data-tip="item.tip">
            <component
              :is="item.action ? 'button' : 'span'"
              class="supply"
              :type="item.action ? 'button' : undefined"
              :aria-label="item.label + ' ' + (item.value ?? '暂无记录')"
              :data-permit="item.action"
              :class="{ held: held && item.action === mode, moving: ghost && item.action === mode }"
              @pointerenter="
                item.action && $event.pointerType === 'mouse' && (hoveredPermit = item.action)
              "
              @pointerleave="hoveredPermit = null"
              :aria-pressed="item.action ? mode === item.action : undefined"
              :disabled="item.action && !enabled(item.action)"
              @pointerdown="item.action && enabled(item.action) && begin($event, item.action)"
              @pointermove="move"
              @pointerup="end"
              @pointercancel="cancel"
              @click="item.action && enabled(item.action) && click($event, item.action)"
              @contextmenu="item.action && $event.preventDefault()"
            >
              <img
                v-if="!brokenIcons.has(item.label)"
                :src="itemIconUrl(item.label)"
                alt=""
                draggable="false"
                @error="markIconBroken(item.label)"
              />
              <span v-else>{{ item.label }}</span>
              <strong v-if="item.value !== null || !(loading || statsLoading)">{{
                item.value === null ? '—' : number(item.value)
              }}</strong>
            </component>
          </li>
        </ul>
      </header>
      <div
        v-if="loading"
        class="cmd__loading rc-skeleton"
        role="status"
        aria-label="正在读取公招位"
      />
      <div v-else ref="board" class="board" :inert="settingsOpen">
        <RecruitLiveSlot
          v-for="row in rows"
          :key="row.slot"
          :row="row"
          :roster="overview.base?.pool_roster"
          :events="overview.recent_events"
          :inert="!!focused || !!request || (!!mode && !canUse(row, mode))"
          ref="liveSlots"
          :limited="limited"
          :target="editing?.key !== row.key && canUse(row, mode) ? mode : null"
          :over="ghost?.slot === row.slot"
          @rush="ask(row, 'rush')"
          @cancel-order="ask(row, 'cancel')"
          :allow-rush="canUse(row, 'rush')"
          :allow-hire="canUse(row, 'hire')"
          @calculate="calculate(row)"
          @details="startEdit(row)"
          @preview="preview(row, $event)"
          @pick="pick(row.slot)"
          @settings="openSettings"
        />
        <Transition
          :css="false"
          @enter="animateSlot"
          @leave="leave"
          @enter-cancelled="$event.finishMotion?.()"
          @leave-cancelled="$event.finishMotion?.()"
        >
          <RecruitQuickChoice
            v-if="focused"
            :key="focused.key"
            :data-slot="focused.slot"
            :row="focused"
            :inert="!!request"
            :roster="overview.base?.pool_roster"
            :events="overview.recent_events"
            :initial="editing.tags ?? drafts[focused.pending?.id]"
            :initial-minutes="editing.minutes"
            @calculate="calculate(focused)"
            :saving="saving && !!focused.pending"
            :unavailable="!focused.pending && !canUse(focused, 'hire')"
            :allow-rush="canUse(focused, 'rush')"
            @cancel="cancelEdit(focused)"
            @pending="details(focused)"
            @confirm="confirm(focused, $event)"
            @change-choice="emit('change-choice', focused.slot)"
            @preview="preview(focused, $event)"
            @rush="ask(focused, 'rush')"
          />
        </Transition>
        <Transition name="prompt">
          <div
            v-if="confirmRow"
            class="confirm-action"
            role="alertdialog"
            aria-labelledby="confirm-action-title"
            @keydown.esc.stop.prevent="decide(false)"
          >
            <strong id="confirm-action-title">{{
              request.action === 'cancel'
                ? '取消 ' + confirmRow.slot + ' 号位的招募请求？'
                : request.action === 'refresh'
                  ? '刷新将失去「' + confirmRow.tags.find(isRareTag) + '」'
                  : confirmRow.queued
                    ? '为 ' + confirmRow.slot + ' 号位追加加急许可？'
                    : '使用加急许可并收取干员？'
            }}</strong>
            <div>
              <button ref="decline" type="button" @click="decide(false)">
                {{ request.action === 'cancel' ? '返回' : '取消' }}
              </button>
              <button type="button" class="yes" @click="decide(true)">
                {{
                  request.action === 'cancel'
                    ? '确认取消'
                    : request.action === 'refresh'
                      ? '确认刷新'
                      : '确认加急'
                }}
              </button>
            </div>
          </div>
        </Transition>
      </div>
      <Transition name="preferences">
        <RecruitSettings v-if="settingsOpen" @close="closeSettings" />
      </Transition>
    </div>
    <RecruitBaseStaffing
      :loading="loading || statsLoading"
      :base="overview.base"
      :office="office"
      :can-refresh="enabled('refresh')"
      :choosing="mode === 'refresh'"
      @begin="begin($event, 'refresh')"
      @move="move"
      @end="end"
      @cancel="cancel"
      @refresh="click($event, 'refresh')"
    />
    <Teleport v-if="ghost" to="body">
      <span
        v-if="mode === 'refresh'"
        class="dragging refresh-icon"
        :style="{ left: ghost.x + 'px', top: ghost.y + 'px' }"
      />
      <ZoomCheck
        v-else-if="mode === 'check'"
        class="dragging scan-ghost"
        aria-hidden="true"
        :style="{ left: ghost.x + 'px', top: ghost.y + 'px' }"
      />
      <img
        v-else
        :src="itemIconUrl(mode === 'hire' ? '招聘许可' : '加急许可')"
        class="dragging"
        :style="{ left: ghost.x + 'px', top: ghost.y + 'px' }"
        alt=""
      />
    </Teleport>
  </section>
</template>

<style scoped>
.current {
  display: grid;
  position: relative;
  grid-template-columns: minmax(0, 1fr);
  align-items: stretch;
  min-width: 0;
  gap: var(--rc-gap);
  --refresh-icon: url('../assets/recruitment/refresh.png') 48.19% 1.89%/185.567% auto no-repeat;
  --office-blue: #007eae;
  --office-contact-height: 166px;
  --office-details-height: 181px;
  --slot-soft: #f3f7f5;
  --slot-rare: #a85514;
  --slot-tag: #415150;
  --slot-fill: #26ab7e;
}
:global(html:is([data-mower-theme='dark'], [data-window-shell-theme='dark']) .rc-page .current) {
  --refresh-color: #50c9f6;
  --office-blue: #60d2fd;
  --slot-soft: #2b3436;
  --slot-rare: #ffc474;
  --slot-tag: #3c4d4d;
  --slot-fill: #51c598;
}
.cmd {
  grid-area: 1/1;
  container: recruit-live / inline-size;
  position: relative;
  overflow: clip;

  font:
    14px/1.4 -apple-system,
    BlinkMacSystemFont,
    'Segoe UI',
    'PingFang SC',
    'Microsoft YaHei',
    sans-serif;
  font-variant-numeric: tabular-nums;
}
.cmd__head,
.summary,
.cmd__stock {
  display: flex;
  align-items: center;
}
.cmd__head {
  gap: 12px;
  padding: 0 clamp(12px, 3cqi, 21px);
  height: 64px;
  justify-content: space-between;
}

.summary {
  min-width: 0;
  gap: 3px 13px;
}
.summary h2 {
  margin: 0;
  font-size: 17px;
  font-weight: 680;
  line-height: 24px;
  white-space: nowrap;
}
.check-slot {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  align-items: center;
  justify-items: start;
  position: relative;
  min-width: 0;
  min-height: 40px;
  padding: 0;
  border: 0;
  background: none;
  font: inherit;
  text-align: left;
  color: var(--rc-accent-ink);
  font-size: 13px;
  line-height: 20px;
  white-space: nowrap;
  perspective: 280px;
  touch-action: none;
  user-select: none;
  -webkit-touch-callout: none;
}
.check-slot:enabled {
  cursor: pointer;
}
.check-slot.held:enabled {
  cursor: grabbing;
}
.check-slot > span {
  grid-area: 1/1;
  pointer-events: none;
  transition:
    transform 355ms cubic-bezier(0.22, 0.78, 0.19, 1),
    opacity 255ms;
  backface-visibility: hidden;
}
.check-slot .slot-notice {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
}
.check-label {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-weight: 600;
}
.check-label svg {
  display: block;
  width: 1.28em;
  height: 1.28em;
  transition: transform 320ms var(--rc-ease);
}
.check-slot.has-status .check-label {
  opacity: 0;
  transform: translateY(67%) rotateX(-66deg);
}
.check-slot.has-status:enabled[aria-pressed='false']:is(:hover, :focus-visible) .slot-notice {
  opacity: 0;
  transform: translateY(-65%) rotateX(65deg);
}
.check-slot.has-status:enabled[aria-pressed='false']:is(:hover, :focus-visible) .check-label {
  opacity: 1;
  transform: none;
}
.check-slot:not(.has-status):enabled:is(:hover, :focus-visible) .check-label {
  transform: translateX(2px);
}
.check-slot:enabled:is(:hover, :focus-visible) svg {
  transform: rotate(-9deg) scale(1.15);
}
.check-label::before {
  content: '';
  position: absolute;
  inset: -5px -8px;
  background: currentColor;
  border-radius: 6px;
  opacity: 0;
  transition: opacity 0.22s;
}
.check-slot:not(.has-status):enabled:is(:hover, :focus-visible) .check-label::before {
  opacity: 0.08;
}
.cmd__stock {
  margin: 0 0 0 auto;
  padding: 0;
  list-style: none;
  gap: clamp(7px, 2cqi, 20px);
}
.cmd__stock > li {
  min-width: 54px;
}
.dragging.scan-ghost {
  width: 32px;
  color: var(--mower-primary, #07805c);
}
.preferences-enter-active,
.preferences-leave-active {
  transition:
    opacity 210ms,
    transform 320ms var(--rc-ease);
}
.preferences-enter-from,
.preferences-leave-to {
  opacity: 0;
  transform: translateY(-9px);
}
.cmd__stock > li:last-child {
  min-width: 72px;
}
.supply {
  position: relative;
  display: flex;
  align-items: flex-end;
  width: 100%;
  height: 44px;
  white-space: nowrap;
  background: none;
  color: inherit;
  border: none;
  font: inherit;
  padding: 0;
  user-select: none;
  opacity: 1;
  cursor: default;
}
.supply img {
  width: clamp(26px, 6.5cqi, 42px);
  aspect-ratio: 1;
  object-fit: contain;
  transition:
    transform 0.2s ease,
    opacity 0.16s ease;
  transform-origin: bottom center;
  pointer-events: none;
}
.supply strong {
  position: relative;
  margin: 0 0 1px clamp(-19px, -3cqi, -13px);
  min-width: 1.65em;
  padding: 1px 4px;
  border-radius: 6px;
  font-variant-numeric: tabular-nums;
  text-align: center;
  background: color-mix(in srgb, var(--rc-panel) 90%, transparent);
  backdrop-filter: blur(5px);
  box-shadow:
    0 1px 4px rgb(13 30 27 / 15%),
    inset 0 0 0 1px color-mix(in srgb, currentColor 8%, transparent);
  font-size: 12px;
  font-weight: 650;
  line-height: 15px;
}
button.supply:enabled {
  cursor: pointer;
  touch-action: none;
}
button.supply:is(:enabled:hover, [aria-pressed='true']) img {
  transform: scale(1.1) rotate(-5deg);
  filter: drop-shadow(0 3px 3px #0002);
}
button.supply.held:enabled img {
  transform: translateY(-4px) scale(1.14) rotate(-7deg);
  filter: drop-shadow(0 4px 3px #0002);
}
button.supply.moving:enabled img {
  transform: none;
  opacity: 0.28;
}
.supply[aria-pressed='true'] strong {
  color: var(--rc-accent-ink);
}
.dragging {
  position: fixed;
  z-index: 5000;
  width: 48px;
  transform: translate(-50%, -56%) rotate(-9deg);
  pointer-events: none;
  filter: drop-shadow(1px 5px 6px #0003);
}
.board {
  position: relative;
  isolation: isolate;
  grid-template-rows: repeat(2, minmax(0, 1fr));
  height: 314px;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 1px;
  padding-top: 1px;
  background: var(--rc-line);
}
.cmd__loading {
  height: 314px;
}
.summary .submit-error {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--rc-error-ink);
}
@container recruit-page (min-width:805px) {
  .current {
    grid-template-columns: minmax(0, 1fr) clamp(262px, 34%, 420px);
  }
  .board,
  .cmd__loading {
    height: calc(var(--office-contact-height) + var(--office-details-height));
  }
  .board {
    grid-template-rows: calc(var(--office-contact-height) - 1px) 1fr;
  }
}
.confirm-action {
  position: absolute;
  inset: 1px 0 0;
  z-index: 6;
  display: grid;
  align-content: center;
  justify-items: center;
  gap: 20px;
  background: color-mix(in srgb, var(--rc-panel) 93%, transparent);
  backdrop-filter: blur(8px);
  font-size: 17px;
}
.confirm-action > div {
  display: flex;
  gap: 12px;
}
.confirm-action button {
  min-height: 44px;
  font-size: 15px;
  font-weight: 600;
  color: var(--rc-muted);
  border: 0;
  border-radius: 7px;
  padding: 0 18px;
  background: none;
  cursor: pointer;
}
.confirm-action .yes {
  background: var(--rc-accent-ink);
  color: var(--rc-panel);
}
.prompt-enter-active,
.prompt-leave-active {
  transition:
    opacity 0.22s,
    transform 0.28s var(--rc-ease);
}
.prompt-enter-from,
.prompt-leave-to {
  opacity: 0;
  transform: scale(0.96);
}
.dragging.refresh-icon {
  width: 32px;
  height: 32px;
  border-radius: 50%;
  background: url('../assets/recruitment/refresh.png') 48.19% 1.89%/185.567% auto no-repeat;
}
@container recruit-live (max-width:580px) {
  .summary {
    flex-direction: column;
    align-items: flex-start;
    gap: 0;
  }
  .check-slot {
    max-width: 100%;
    min-height: 28px;
    font-size: 12px;
  }
  .cmd__stock {
    gap: 5px;
  }
}
@container recruit-live (max-width:503px) {
  .board {
    grid-template-columns: 1fr;
    grid-template-rows: repeat(4, minmax(0, 1fr));
    height: 536px;
  }
  .cmd__head {
    height: 84px;
    display: grid;
    gap: 1px;
    padding: 6px clamp(8px, 3cqi, 16px);
    grid-template-columns: minmax(0, 1fr);
    align-content: center;
  }
  .cmd__stock {
    width: 100%;
    justify-content: space-between;
  }
  .cmd__stock > li {
    min-width: 0;
  }
  .summary {
    flex-direction: row;
    gap: 10px;
    align-items: center;
  }
  .check-slot {
    min-height: 34px;
    font-size: clamp(11px, 3.4cqi, 12px);
  }
  .supply {
    height: 38px;
  }
  .supply img {
    width: 36px;
  }
  .supply strong {
    font-size: 13px;
  }
  .cmd__loading {
    height: 536px;
  }
}
</style>
