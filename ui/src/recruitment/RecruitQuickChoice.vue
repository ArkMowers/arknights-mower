<script setup>
import { computed, ref, nextTick, onMounted, watch } from 'vue'
import { comboKey, durationText, itemIconUrl, countdownText } from './format'
import { toggleTagSelection } from './manual'
import { isRareTag } from './tags'
import { canSubmitManualChoice, slotChoices, forecastOperators } from './liveSlots'
import RecruitChoicePager from './RecruitChoicePager.vue'
import RecruitStars from './RecruitStars.vue'
import RecruitPotential from './RecruitPotential.vue'
import RecruitSlotMark from './RecruitSlotMark.vue'
import { vTagEdges } from './tagEdges'

const props = defineProps({
  row: { type: Object, required: true },
  roster: Object,
  events: Array,
  initial: Array,
  initialMinutes: Number,
  saving: Boolean,
  unavailable: Boolean,
  allowRush: Boolean
})
const emit = defineEmits([
  'cancel',
  'confirm',
  'change-choice',
  'preview',
  'rush',
  'pending',
  'calculate'
])
const editing = computed(() => props.row.canStart)
const unavailableSlot = computed(
  () =>
    ['locked', 'unknown', 'available'].includes(props.row.status) &&
    !props.row.preview &&
    !editing.value
)
const tags = computed(() => props.row.tags)
const pending = computed(() => props.row.pending)
const rare = tags.value.find(isRareTag)
const chosen = ref(
  props.initial?.filter((t) => tags.value.includes(t)).slice(0, 3) ?? (rare ? [rare] : [])
)
const hint = ref(null),
  warned = ref(false),
  broken = ref(new Set()),
  back = ref(),
  tagBox = ref()
const options = computed(() =>
  slotChoices(tags.value, props.roster, props.initial, props.initialMinutes)
)
const key = computed(() => comboKey(chosen.value))
const selected = computed(() => options.value.groups.find((g) => g.keys.includes(key.value)))
const result = computed(() => options.value.byTags.get(key.value))
const valid = computed(() =>
  pending.value
    ? !!result.value &&
      canSubmitManualChoice(pending.value.combinations, chosen.value, result.value.durationMinutes)
    : !chosen.value.length || !!result.value
)
const readTags = computed(() => (props.row.preview?.refresh ? tags.value : props.row.forecastTags))
const operators = computed(() => {
  if (!editing.value) {
    if (
      props.row.preview?.refresh ||
      (!props.row.queued && !['completed', 'recruiting'].includes(props.row.status))
    )
      return []
    return forecastOperators(
      props.row.forecastTags,
      props.row.forecastMinutes,
      props.roster,
      props.events
    )
  }
  if (!chosen.value.length) return forecastOperators([], 540, props.roster, props.events)
  return [...(result.value?.candidates ?? [])].sort((a, b) => a.stars - b.stars)
})
const status = computed(() => {
  const { status, preview, timing, queued } = props.row
  if (preview?.activity) return [preview.activity.detail, preview.activity.title]
  const progress = props.row.executing ? 'Mower 执行中' : '等待 Mower 执行'
  if (preview?.check) return [progress, '检查公招位']
  if (preview?.refresh) return [progress, '刷新标签']
  if (preview?.rush) return [progress, '立即完成']
  if (preview?.collect) return [progress, '收取干员']
  if (queued) return [progress, '开始招募']
  if (props.row.issue && status === 'unknown') return ['公招位 ' + props.row.slot, '状态未确认']
  if (status === 'completed') return ['等待收取', props.row.estimated ? '预计已完成' : '招募完成']
  if (status === 'recruiting')
    return ['招募中', timing.remaining > 0 ? countdownText(timing.remaining) : timing.text]
  if (status === 'locked') return ['公招位 ' + props.row.slot, '未解锁']
  if (status === 'available' && props.row.needsCheck && tags.value.length)
    return ['公招位 ' + props.row.slot, '标签未识别完整']
  if (status === 'available') return ['公招位 ' + props.row.slot, '空闲']
  return ['公招位 ' + props.row.slot, '暂无记录']
})
const detailAction = computed(() => {
  const { preview, status } = props.row
  if (props.row.executing) return null
  if (preview?.check) return { name: '撤回检查', event: 'undo' }
  if (preview)
    return {
      name:
        '撤回' +
        (preview.rush ? '加急' : preview.hire ? '招募' : preview.refresh ? '刷新' : '收取'),
      event: 'undo'
    }
  if (status === 'completed') return { name: '收取干员', event: 'collect' }
  if (props.row.issue && props.row.needsCheck) return { name: '检查公招位', event: 'check' }
  if (props.allowRush) return { name: props.row.queued ? '追加加急' : '立即完成', event: 'rush' }
  return null
})
const empty = computed(() => {
  if (editing.value) return '没有同时符合这些标签的干员'
  if (props.row.preview?.refresh) return '刷新后将重新识别标签'
  if (props.row.issue && props.row.needsCheck) return props.row.issue
  if (props.row.needsCheck && props.row.status === 'available')
    return '可在「公开招募」标题旁检查公招位'
  if (unavailableSlot.value) return props.row.timing.text
  if (!readTags.value) return '没有选中标签的记录'
  return '暂无干员记录'
})
watch(chosen, () => emit('change-choice'))
function toggle(tag) {
  hint.value = null
  chosen.value = toggleTagSelection(chosen.value, tag)
}
function choose(pick) {
  hint.value = null
  chosen.value = pick === selected.value ? [] : pick.tags.slice()
}
function focus() {
  const target =
    editing.value && !warned.value ? tagBox.value?.querySelector('button:enabled') : back.value
  target?.focus({ preventScroll: true })
}
function cancel() {
  if (props.saving) return
  if (warned.value) {
    warned.value = false
    nextTick(focus)
  } else emit('cancel')
}
function confirm() {
  if (!valid.value || props.saving || props.unavailable) return
  if (!warned.value && rare && !chosen.value.includes(rare)) {
    warned.value = true
    nextTick(focus)
    return
  }
  emit('confirm', { tags: [...chosen.value], minutes: result.value?.durationMinutes || 540 })
}
function act(action = detailAction.value?.event) {
  if (action === 'rush') emit('rush')
  else if (action) {
    emit('preview', action)
    emit('cancel')
  }
}
onMounted(focus)
</script>
<template>
  <section
    class="slot-focus"
    :class="{ inspect: !editing, guard: warned }"
    :style="{
      '--focus-color': row.preview?.refresh
        ? 'var(--office-blue)'
        : unavailableSlot
          ? 'var(--rc-muted)'
          : editing && chosen.some(isRareTag)
            ? 'var(--slot-rare)'
            : 'var(--rc-accent-ink)'
    }"
    :aria-label="row.slot + ' 号位' + (editing ? '选择招募标签' : '招募详情')"
    @keydown.esc.prevent.stop="cancel"
  >
    <RecruitSlotMark :number="row.slot" />
    <template v-if="editing && !warned">
      <RecruitChoicePager
        quick
        :items="options.groups"
        :active="selected"
        label="标签组合"
        @turn="hint = null"
      >
        <template #default="{ item: pick }">
          <button
            class="pick"
            type="button"
            :disabled="saving"
            :aria-label="
              pick.tags.join('、') +
              '，' +
              durationText(pick.durationMinutes) +
              '，保底' +
              pick.guaranteedStars +
              '星，' +
              pick.candidates.map((op) => op.name).join('、')
            "
            :aria-pressed="pick === selected"
            @pointerenter="$event.pointerType === 'mouse' && (hint = pick)"
            @pointerleave="hint = null"
            @focus="$event.target.matches(':focus-visible') && (hint = pick)"
            @blur="hint = null"
            @click="choose(pick)"
          >
            <span class="pick-stack">
              <span v-for="op in pick.faces" :key="op.charId" class="pick-face">
                <img
                  v-if="!broken.has(op.name)"
                  :src="op.avatar"
                  alt=""
                  draggable="false"
                  @error="broken.add(op.name)"
                />
                <template v-else>{{ op.name[0] }}</template>
                <RecruitPotential v-if="!op.unowned" :level="op.potential" />
              </span>
              <RecruitPotential v-if="pick.faces.some((op) => op.unowned)" unowned />
            </span>
            <RecruitStars :stars="pick.guaranteedStars" />
          </button>
        </template>
      </RecruitChoicePager>
      <div
        ref="tagBox"
        v-tag-edges="tags.join()"
        class="choices"
        :class="{ 'long-tags': tags.join('').length > 23 }"
      >
        <button
          v-for="(tag, index) in tags"
          :key="tag"
          type="button"
          :class="{ rare: isRareTag(tag), suggested: hint?.tags.includes(tag) }"
          :style="{
            '--span': tags.length > 3 ? (index < 2 ? 3 : 6 / (tags.length - 2)) : 6 / tags.length
          }"
          :aria-pressed="chosen.includes(tag)"
          :disabled="saving || (!chosen.includes(tag) && chosen.length >= 3)"
          @click="toggle(tag)"
        >
          {{ tag }}
        </button>
      </div>
    </template>
    <div v-else-if="warned" class="warning" role="alert">未选择「{{ rare }}」</div>
    <div v-else class="detail-summary">
      <div>
        <span>{{ status[0] }}</span><strong>{{ status[1] }}</strong>
      </div>
      <div v-if="!unavailableSlot && readTags" v-tag-edges="readTags.join()" class="detail-tags">
        <span v-for="tag in readTags" :key="tag" :class="{ rare: isRareTag(tag) }">{{ tag }}</span>
        <template v-if="!readTags.length">未选标签</template>
      </div>
    </div>
    <RecruitChoicePager v-if="!warned" :items="operators" label="可能获得的干员">
      <template #default="{ item: op }">
        <div class="candidate">
          <span class="rc-portrait">
            <img
              class="art"
              v-if="!broken.has(op.name)"
              :src="op.avatar"
              alt=""
              draggable="false"
              @error="broken.add(op.name)"
            />
            <span v-else class="art">{{ op.name[0] }}</span>
            <RecruitPotential :level="op.potential" :unowned="op.unowned" />
          </span>
          <strong :data-tip="op.name">{{ op.name }}</strong>
          <RecruitStars :stars="op.stars" />
        </div>
      </template>
      <template #empty
        ><span class="rc-note">{{ empty }}</span></template
      >
    </RecruitChoicePager>
    <div class="actions">
      <button
        v-if="editing && !warned"
        type="button"
        class="calculate"
        :disabled="saving"
        @click="emit('calculate')"
      >
        用这组标签计算
      </button>
      <button ref="back" type="button" :disabled="saving" @click="cancel">
        {{ warned ? '返回选择' : editing ? '取消' : '返回' }}
      </button>
      <button
        v-if="editing"
        type="button"
        class="submit"
        :disabled="!valid || saving || unavailable"
        @click="confirm"
      >
        {{ saving ? '提交中' : warned ? '仍要招募' : '确认招募' }}
        <span v-if="!saving && valid">{{ result?.durationLabel ?? '09:00' }}</span>
      </button>
      <template v-else>
        <button
          v-if="row.status === 'queued'"
          class="manual"
          type="button"
          @click="emit('pending')"
        >
          招募请求
        </button>
        <button v-if="detailAction" type="button" class="submit" @click="act()">
          <img v-if="detailAction.event === 'rush'" :src="itemIconUrl('加急许可')" alt="" />{{
            detailAction.name
          }}
        </button>
      </template>
    </div>
  </section>
</template>
<style scoped>
.slot-focus {
  position: absolute;
  inset: 1px 0 0;
  z-index: 4;
  isolation: isolate;
  overflow: hidden;
  display: grid;
  grid-template-rows: 72px 44px minmax(0, 1fr) 44px;
  padding: 9px 0 12px;
  gap: 5px;
  align-items: center;
  background: var(--rc-panel);
  --edge: clamp(14px, 3.6cqi, 25px);
  --num-size: 78px;
  --number-color: var(--focus-color);
}
.slot-focus :deep(.slot-number) {
  z-index: -1;
  opacity: 0.09;
  transform: none;
  left: -3px;
}
button {
  font: inherit;
  background: none;
  border: 0;
  color: inherit;
  padding: 0;
  cursor: pointer;
  transition:
    color 0.18s,
    background-color 0.2s;
}
button:disabled {
  cursor: default;
}
.pick {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 1px;
  width: 100%;
  min-height: 62px;
  --star-size: 16px;
}
.pick-stack {
  position: relative;
  display: flex;
  padding: 4px;
  border-radius: 99px;
  isolation: isolate;
  transition:
    box-shadow 0.25s,
    background-color 0.24s,
    transform 0.3s var(--rc-ease);
}
.pick[aria-pressed='true'] .pick-stack {
  box-shadow: inset 0 0 0 2.2px var(--focus-color);
}
.pick-face {
  position: relative;
  flex: none;
  width: clamp(32px, 5.75cqi, 38px);
  aspect-ratio: 1;
  display: grid;
  place-items: center;
  border-radius: 50%;
  background: var(--slot-soft);
  box-shadow:
    0 0 0 1.5px var(--rc-panel),
    0 1px 6px #0001;
  transition:
    margin-left 0.34s var(--rc-ease),
    filter 0.25s;
}
.pick-face :deep(.potential) {
  position: absolute;
  bottom: 0;
  right: 0;
  --potential-size: 14px;
}
.pick-face img:not(.potential) {
  border-radius: 50%;
  width: 100%;
  display: block;
}
.pick-face + .pick-face {
  margin-left: clamp(-20px, -3cqi, -17px);
}
.pick-face:first-child {
  z-index: 2;
}
.pick-face:nth-child(2) {
  z-index: 1;
}
.pick-stack :deep(.rc-new) {
  position: absolute;
  right: -3px;
  top: -3px;
  z-index: 3;
  font-size: 9px;
  height: 13px;
  padding: 0 3px;
  box-shadow: 0 0 0 1.5px var(--rc-panel);
}
.pick:is(:focus-visible, :hover) .pick-stack {
  transform: scale(1.045);
  background: color-mix(in srgb, var(--focus-color) 14%, transparent);
}
.pick:is(:focus-visible, :hover) .pick-face + .pick-face {
  margin-left: clamp(-16px, -2.25cqi, -13px);
}
.pick:is(:hover, :focus-visible) .pick-face {
  filter: saturate(1.15);
}
.pick:active .pick-stack {
  transform: scale(0.94);
}
.pick :deep(.recruit-stars) {
  transition: transform 0.28s;
}
.pick:hover :deep(.recruit-stars) {
  transform: scale(1.12);
}
.choices {
  display: flex;
  gap: 3px;
  margin-inline: var(--edge);
}
.choices button {
  flex: 1 0 auto;
  position: relative;
  isolation: isolate;
  min-height: 40px;
  padding: 0 9px;
  white-space: nowrap;
  font-size: clamp(13px, 2.5cqi, 16px);
  font-weight: 550;
  --tint: var(--rc-accent-ink);
}
.choices button::before {
  position: absolute;
  content: '';
  inset: 2px 0;
  z-index: -1;
  background: color-mix(in srgb, var(--rc-muted) 10%, var(--rc-panel));
  clip-path: polygon(var(--cut, 7px) 0, 100% 0, calc(100% - 7px) 100%, 0 100%);
  transition:
    background-color 0.18s,
    transform 0.32s var(--rc-ease);
}
.choices .rare {
  color: var(--slot-rare);
  --tint: var(--slot-rare);
}
.choices .rare::before {
  background: color-mix(in srgb, var(--tint) 13%, var(--rc-panel));
}
.choices button::after {
  content: '';
  position: absolute;
  bottom: 2px;
  inset-inline: 0 7px;
  height: 3px;
  background: var(--tint);
  transform: scaleX(0);
  transform-origin: left;
  transition: transform 0.3s var(--rc-ease);
}
.choices button.suggested,
.choices button:enabled:hover {
  color: var(--tint);
}
.choices button.suggested::before,
.choices button:enabled:hover::before {
  background: color-mix(in srgb, var(--tint) 20%, var(--rc-panel));
  transform: scaleY(1.07);
}
.choices button[aria-pressed='true'] {
  color: var(--rc-panel);
  font-weight: 650;
}
.choices button[aria-pressed='true']::before {
  background: var(--tint);
}
.choices button.suggested::after {
  transform: scaleX(1);
}
.choices button.suggested[aria-pressed='true']::after {
  background: color-mix(in srgb, var(--rc-panel) 72%, transparent);
}
.candidate {
  display: grid;
  width: 100%;
  justify-items: center;
  gap: 1px;
  min-width: 0;
  font-size: 13px;
  --star-size: 17px;
}
.candidate .rc-portrait {
  width: min(94%, 68px);
}
.candidate .art {
  display: grid;
  place-items: center;
  width: 100%;
  aspect-ratio: 1;
  mask-image: linear-gradient(black 77%, transparent);
  transition: transform 0.32s var(--rc-ease);
}
.candidate:hover .art {
  transform: scale(1.075);
}
.candidate :deep(.rc-new) {
  top: 0;
  right: 0;
  bottom: auto;
  box-shadow: 0 0 0 1.5px var(--rc-panel);
}
.candidate :deep(.potential) {
  bottom: 0;
  right: -1px;
  --potential-size: 22px;
}
.candidate strong {
  max-width: 100%;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  font-weight: 600;
}
.actions {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
  margin-inline: var(--edge);
  align-items: center;
}
.actions button {
  font-size: 15px;
  padding: 0 clamp(13px, 3.3cqi, 24px);
  min-height: 40px;
  border-radius: 7px;
  color: var(--rc-muted);
  font-weight: 600;
  white-space: nowrap;
}
.actions button:hover {
  background: var(--slot-soft);
}
.actions .calculate {
  margin-right: auto;
  padding-inline: 0;
  font-size: 13px;
  color: var(--rc-accent-ink);
}
@container recruit-live (max-width:420px) {
  .actions:has(.calculate) button {
    padding-inline: 4px;
    font-size: 12px;
  }
  .actions:has(.calculate) {
    gap: 3px;
    flex-wrap: wrap;
  }
}
.actions .submit {
  color: var(--rc-panel);
  background: var(--rc-accent-ink);
  display: flex;
  align-items: center;
  gap: 6px;
}
.actions .submit:hover {
  background: color-mix(in srgb, var(--rc-accent-ink) 87%, var(--rc-ink));
}
.submit:disabled {
  opacity: 0.5;
}
.submit img {
  width: 26px;
}
.guard {
  grid-template-rows: auto auto;
  align-content: center;
  justify-items: center;
  gap: 24px;
}
.warning {
  font-size: 18px;
  font-weight: 650;
  color: var(--slot-rare);
}
.guard .submit {
  background: var(--slot-rare);
}
.inspect {
  grid-template-rows: 82px minmax(0, 1fr) 51px;
  gap: 7px;
  padding: 14px 0 12px;
}
.inspect .actions button:first-child {
  margin-right: auto;
  padding-inline: 8px;
}
.detail-summary {
  display: flex;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
  padding-inline: var(--edge);
  color: var(--rc-muted);
}
.detail-summary strong {
  display: block;
  margin-top: 4px;
  font-size: 28px;
  color: var(--focus-color);
  line-height: 1.25;
}
.detail-tags {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  max-width: 61%;
  gap: 5px;
}
.detail-tags span {
  background: var(--slot-tag);
  color: white;
  padding: 2px 10px;
  line-height: 24px;
  clip-path: polygon(var(--cut, 5px) 0, 100% 0, calc(100% - 5px) 100%, 0 100%);
}
.choices button:is(:first-child, [data-row-start]),
.detail-tags span:is(:first-child, [data-row-start]) {
  --cut: 0px;
}
.detail-tags .rare {
  color: #553309;
  background: #ffd28d;
}
.inspect .rc-portrait {
  width: min(96%, 90px);
}
.inspect .candidate {
  font-size: 14px;
  gap: 3px;
}
.detail-summary strong {
  letter-spacing: -0.02em;
}
@container recruit-live (max-width:640px) {
  .choices.long-tags button {
    padding-inline: 6px;
    font-size: 12px;
  }
}
@container recruit-live (max-width:503px) {
  .slot-focus:not(.guard):not(.inspect) {
    grid-template-rows: 82px 94px minmax(0, 1fr) 48px;
    gap: 9px;
    padding-block: 14px 17px;
    --edge: clamp(14px, 4cqi, 22px);
  }
  .choices {
    display: grid;
    grid-template-columns: repeat(6, minmax(0, 1fr));
    gap: 1px 4px;
  }
  .choices button,
  .choices.long-tags button {
    grid-column: span var(--span);
    font-size: clamp(12px, 4cqi, 15px);
    min-height: 46px;
    padding: 0;
  }
  .pick-face {
    width: clamp(32px, 10.5cqi, 36px);
  }
  .pick-face + .pick-face {
    margin-left: -18px;
  }
  .candidate {
    font-size: 14px;
    --star-size: 18px;
  }
  .candidate .rc-portrait {
    width: min(92%, 70px);
  }
  .inspect {
    grid-template-rows: 140px 1fr 54px;
    gap: 10px;
    padding-block: 16px;
  }
  .detail-summary {
    display: grid;
    align-content: center;
    gap: 14px;
  }
  .detail-tags {
    max-width: 100%;
    justify-content: start;
  }
  .actions button {
    min-height: 44px;
  }
}
@container recruit-live (max-width:335px) {
  .actions button {
    font-size: 14px;
    padding-inline: 9px;
  }
  .actions .manual {
    padding-inline: 3px;
  }
  .candidate {
    font-size: 12px;
  }
}
</style>
