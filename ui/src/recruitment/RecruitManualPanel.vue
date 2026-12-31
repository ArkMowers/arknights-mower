<script setup>
import RecruitPotential from './RecruitPotential.vue'
import RecruitTags from './RecruitTags.vue'
import RecruitStars from './RecruitStars.vue'
import { computed, inject, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { NButton } from 'naive-ui'
import {
  avatarUrl,
  combinationCandidates,
  comboKey,
  durationText,
  preferredCombination,
  rareTagStyle as rareStyle,
  starColor
} from './format'
import {
  bestCombinationForTags,
  MANUAL_CANDIDATE_LIMIT,
  manualDraftsKey,
  toggleTagSelection
} from './manual'
import { isRareTag } from './tags'

const props = defineProps({
  items: { type: Array, default: () => [] },
  poolRoster: { type: Object, default: () => ({}) },
  saving: { type: Boolean, default: false },
  refreshing: Boolean,
  choosingId: { type: Number, default: null },
  error: { type: String, default: '' },
  feedback: { type: Object, default: null }
})
const emit = defineEmits(['choose', 'cancel', 'close', 'edit', 'refresh'])

const OPTION_PREVIEW = 6
const showCombinations = reactive({})
const allOptions = reactive({})
const showCandidates = reactive({})

const selections = inject(manualDraftsKey, () => reactive({}), true)
const brokenAvatars = ref(new Set())
const skipConfirm = reactive({})
const skipTimers = new Map()
const statusRefs = {}

const feedbackText = computed(() =>
  typeof props.feedback?.text === 'string' ? props.feedback.text : ''
)
const feedbackTone = computed(() =>
  (feedbackText.value ? props.feedback.tone === 'error' : Boolean(props.error)) ? 'is-error' : ''
)

const awaitItems = computed(() =>
  (props.items || []).filter((item) => isAwaiting(item) || isDelivering(item))
)
const compactItems = computed(() =>
  (props.items || []).filter((item) => !isAwaiting(item) && !isDelivering(item))
)
const showTrailingFeedback = computed(
  () =>
    awaitItems.value.length === 0 &&
    (!compactItems.value.some(requested) || props.feedback?.tone === 'error') &&
    Boolean(feedbackText.value || props.error)
)

function preferredTags(item) {
  const combo = preferredCombination(item)
  if (Array.isArray(combo?.tags) && combo.tags.length) return combo.tags.slice(0, 3)
  if (Array.isArray(item?.selected_tags) && item.selected_tags.length) {
    return item.selected_tags.slice(0, 3)
  }
  return []
}

watch(
  () => props.items,
  (items) => {
    for (const item of items || []) {
      if (item?.status !== 'awaiting_choice' || !Number.isInteger(item.id)) continue
      if (!selections[item.id]) selections[item.id] = preferredTags(item)
    }
  },
  { immediate: true }
)

watch(
  () => [props.saving, props.choosingId],
  ([saving, choosingId]) => {
    if (saving && Number.isInteger(choosingId)) nextTick(() => focusStatus(choosingId))
  }
)

onBeforeUnmount(() => {
  for (const timer of skipTimers.values()) clearTimeout(timer)
  skipTimers.clear()
})

function selectedOf(item) {
  return selections[item?.id] || []
}

function selectedCount(item) {
  return selectedOf(item).length
}

function isSelected(item, tag) {
  return selectedOf(item).includes(tag)
}

function isSubmitting(item) {
  return props.saving && props.choosingId === item?.id
}

function isTagDisabled(item, tag) {
  return isSubmitting(item) || (!isSelected(item, tag) && selectedCount(item) >= 3)
}

function toggleTag(item, tag) {
  if (!item || isSubmitting(item)) return
  selections[item.id] = toggleTagSelection(selectedOf(item), tag)
  editChoice(item)
}

function matchOf(item) {
  if (!item || !selectedCount(item)) return null
  return bestCombinationForTags(item.combinations, selectedOf(item))
}

function comboOf(item) {
  return matchOf(item)?.combo || null
}

function previewMatch(item) {
  const match = matchOf(item)
  if (match) return match
  if (selectedCount(item)) return null
  const recommended = preferredCombination(item)
  return recommended ? { combo: recommended, fallback: false } : null
}

function previewCombo(item) {
  return previewMatch(item)?.combo || null
}

function previewIsFallback(item) {
  return Boolean(previewMatch(item)?.fallback)
}

function previewIsRecommended(item) {
  return !matchOf(item) && Boolean(previewMatch(item))
}

function comboDuration(combo) {
  return combo?.stars === 1 ? 230 : 540
}

function comboGuarantee(combo) {
  const tags = Array.isArray(combo?.tags) ? combo.tags : []
  const nineHours = comboDuration(combo) >= 540
  if (nineHours && tags.includes('高级资深干员')) {
    return {
      label: '必得',
      note: '招募 9 小时会保留「高级资深干员」标签'
    }
  }
  if (nineHours && tags.includes('资深干员')) {
    return {
      label: '必得',
      note: '招募 9 小时会保留「资深干员」标签'
    }
  }
  return {
    label: '保底',
    note: '保底星级按所选标签全部保留计算'
  }
}

function previewGuarantee(item) {
  return comboGuarantee(previewCombo(item))
}

function fallbackNote(item) {
  const combo = previewCombo(item)
  if (!combo || !previewIsFallback(item)) return ''
  return `未找到与全部所选标签匹配的组合。按「${(combo.tags || []).join('、')}」估算保底星级，提交时仍会使用全部所选标签。`
}

const optionsById = computed(() => {
  const options = {}
  for (const item of awaitItems.value) {
    const rows = [...(item.combinations || [])].sort(
      (a, b) => b.stars - a.stars || comboCount(a) - comboCount(b) || a.tags.length - b.tags.length
    )
    // 收起时也要保留推荐组合，展开后能选择同一公招位的其他组合。
    const recommended = preferredCombination(item)
    const index = rows.findIndex((combo) => comboKey(combo.tags) === comboKey(recommended?.tags))
    if (index >= OPTION_PREVIEW) rows.splice(OPTION_PREVIEW - 1, 0, ...rows.splice(index, 1))
    options[item.id] = rows
  }
  return options
})

function comboOptions(item) {
  const options = optionsById.value[item.id]
  return allOptions[item.id] ? options : options.slice(0, OPTION_PREVIEW)
}

function isRecommendedCombo(item, combo) {
  const recommended = preferredCombination(item)
  return Boolean(recommended) && comboKey(recommended.tags) === comboKey(combo?.tags)
}

function isCurrentCombo(item, combo) {
  return comboKey(combo?.tags) === comboKey(selectedOf(item))
}

function selectCombo(item, combo) {
  if (!item || isSubmitting(item) || !Array.isArray(combo?.tags)) return
  selections[item.id] = combo.tags.slice(0, 3)
  showCombinations[item.id] = false
  editChoice(item)
}

function useRecommended(item) {
  const combo = preferredCombination(item)
  if (combo?.tags) selectCombo(item, combo)
}

function editChoice(item) {
  resetSkip(item.id)
  showCandidates[item.id] = false
  if (feedbackText.value) emit('edit', item.slot)
}

function comboCount(combo) {
  return combinationCandidates(combo, MANUAL_CANDIDATE_LIMIT).length
}

function candidateText(combo) {
  const count = comboCount(combo)
  return (count >= MANUAL_CANDIDATE_LIMIT ? '已列出 ' : '') + count + ' 位'
}

function markAvatarBroken(name) {
  if (!name || brokenAvatars.value.has(name)) return
  brokenAvatars.value = new Set([...brokenAvatars.value, name])
}

function previewCandidates(item) {
  const all = combinationCandidates(previewCombo(item), MANUAL_CANDIDATE_LIMIT)
  return showCandidates[item.id] ? all : all.slice(0, 6)
}

function candidateCount(item) {
  return comboCount(previewCombo(item))
}

function canSubmit(item) {
  if (!item || item.status !== 'awaiting_choice' || props.saving) return false
  const count = selectedCount(item)
  return count >= 1 && count <= 3 && Boolean(comboOf(item))
}

function isAwaiting(item) {
  return item?.status === 'awaiting_choice' && !isSubmitting(item)
}

function isDelivering(item) {
  return item?.status === 'awaiting_choice' && isSubmitting(item)
}

function submit(item) {
  if (!canSubmit(item)) return
  emit('choose', { id: item.id, tags: [...selectedOf(item)] })
}

function executeNow(item) {
  if (!item || props.saving || requested(item)) return
  const tags =
    Array.isArray(item.selected_tags) && item.selected_tags.length
      ? item.selected_tags.slice(0, 3)
      : selectedOf(item).slice(0, 3)
  if (!tags.length) return
  emit('choose', { id: item.id, tags: [...tags], minutes: item.duration_minutes })
}

function cancel(item) {
  if (!item || isSubmitting(item)) return
  resetSkip(item.id)
  emit('cancel', item.id)
}

function requestSkip(item) {
  if (!item || isSubmitting(item)) return
  if (skipConfirm[item.id]) {
    cancel(item)
    return
  }
  skipConfirm[item.id] = true
  clearSkipTimer(item.id)
  skipTimers.set(
    item.id,
    setTimeout(() => {
      skipConfirm[item.id] = false
      delete skipConfirm[item.id]
      skipTimers.delete(item.id)
    }, 4000)
  )
}

function clearSkipTimer(id) {
  const timer = skipTimers.get(id)
  if (timer) clearTimeout(timer)
  skipTimers.delete(id)
}

function resetSkip(id) {
  clearSkipTimer(id)
  skipConfirm[id] = false
  delete skipConfirm[id]
}

function skipLabel(item) {
  if (item?.status === 'queued') return skipConfirm[item.id] ? '确认取消' : '取消招募请求'
  return skipConfirm[item?.id] ? '确认跳过' : '跳过这组标签'
}

function setStatusRef(id, element) {
  if (element) statusRefs[id] = element
  else delete statusRefs[id]
}

function focusStatus(id) {
  const element = statusRefs[id]
  if (element && typeof element.focus === 'function') element.focus()
}

function chainTags(item) {
  if (Array.isArray(item?.selected_tags) && item.selected_tags.length) return item.selected_tags
  return selectedOf(item)
}

function requested(item) {
  return (
    item.status_detail === 'starting' ||
    (props.feedback?.scheduled && props.feedback?.id === item.id)
  )
}

function compactState(item) {
  return item?.status_detail === 'no_permit' ? '招聘许可不足，已保存所选标签' : '等待下次公招'
}

function slotLabel(item) {
  return `${item?.slot} 号位`
}

function tagsLabel(item) {
  return `${slotLabel(item)}，选择标签，最多 3 个`
}

defineExpose({
  selections,
  skipConfirm,
  selectedOf,
  toggleTag,
  selectCombo,
  useRecommended,
  submit,
  executeNow,
  cancel,
  requestSkip
})
</script>

<template>
  <div v-if="items.length || showTrailingFeedback" id="recruit-manual-pending" class="manual">
    <section
      v-for="(item, index) in awaitItems"
      :id="`recruit-manual-slot-${item.slot}`"
      :key="item.id"
      class="rc-group"
    >
      <template v-if="isAwaiting(item)">
        <header class="rc-group__head">
          <h2 class="rc-group__title">{{ slotLabel(item) }} · 选择标签</h2>
          <span class="rc-group__meta">已选 {{ selectedCount(item) }}/3</span>
          <button
            class="rc-group__tools rc-link manual__close"
            type="button"
            @click="emit('close')"
          >
            收起
          </button>
        </header>

        <div class="rc-surface">
          <div class="rc-row manual__picker">
            <div class="rc-chips" role="group" :aria-label="tagsLabel(item)">
              <button
                v-for="tag in item.tags"
                :key="tag"
                type="button"
                class="rc-chip manual__tag"
                :class="{ 'is-rare': isRareTag(tag) }"
                :style="rareStyle(tag)"
                :aria-pressed="isSelected(item, tag)"
                :disabled="isTagDisabled(item, tag)"
                @click="toggleTag(item, tag)"
              >
                {{ tag }}
              </button>
            </div>
            <button
              v-if="preferredCombination(item) && !isCurrentCombo(item, preferredCombination(item))"
              type="button"
              class="rc-link"
              @click="useRecommended(item)"
            >
              使用推荐组合
            </button>
          </div>

          <div class="manual__body">
            <div
              v-if="comboOptions(item).length"
              class="manual__combos"
              :class="{ 'is-open': showCombinations[item.id] }"
            >
              <div class="manual__combo-head">
                <button
                  class="rc-link manual__toggle"
                  type="button"
                  :aria-expanded="!!showCombinations[item.id]"
                  @click="showCombinations[item.id] = !showCombinations[item.id]"
                >
                  {{ showCombinations[item.id] ? '收起组合' : '查看可选组合' }}
                </button>
                <h3 class="rc-label">可选组合</h3>
                <button
                  v-if="optionsById[item.id].length > OPTION_PREVIEW"
                  class="rc-link manual__all"
                  type="button"
                  :aria-expanded="!!allOptions[item.id]"
                  @click="allOptions[item.id] = !allOptions[item.id]"
                >
                  {{
                    allOptions[item.id]
                      ? '只看前 ' + OPTION_PREVIEW + ' 种'
                      : '查看全部 ' + optionsById[item.id].length + ' 种'
                  }}
                </button>
              </div>
              <ul class="rc-rows" :aria-label="slotLabel(item) + ' 可选组合'">
                <li v-for="combo in comboOptions(item)" :key="comboKey(combo.tags)">
                  <button
                    type="button"
                    class="manual__combo"
                    :aria-pressed="isCurrentCombo(item, combo)"
                    @click="selectCombo(item, combo)"
                  >
                    <RecruitTags class="manual__combo-tags" :tags="combo.tags" />
                    <span v-if="isRecommendedCombo(item, combo)" class="manual__badge">推荐</span>
                    <span class="manual__combo-meta"
                      ><RecruitStars :stars="combo.stars" /> {{ candidateText(combo) }}</span
                    >
                  </button>
                </li>
              </ul>
            </div>

            <div class="manual__preview" aria-live="polite">
              <template v-if="previewCombo(item)">
                <p class="manual__guarantee">
                  <strong :style="{ color: starColor(previewCombo(item).stars) }"
                    ><RecruitStars :stars="previewCombo(item).stars" />
                    {{ previewGuarantee(item).label }}</strong
                  >
                  <span>{{ durationText(comboDuration(previewCombo(item))) }}</span>
                </p>
                <p class="rc-note">
                  {{
                    previewIsRecommended(item)
                      ? '尚未选择标签，以下是推荐组合可能获得的干员'
                      : previewGuarantee(item).note
                  }}
                </p>
                <p v-if="fallbackNote(item)" class="rc-note">{{ fallbackNote(item) }}</p>
                <h4 v-if="candidateCount(item)" class="rc-label manual__pool-title">
                  可能获得的干员 {{ candidateText(previewCombo(item)) }}
                </h4>
                <ul
                  v-if="candidateCount(item)"
                  class="manual__candidates"
                  :aria-label="'干员名单 ' + candidateText(previewCombo(item))"
                >
                  <li
                    v-for="candidate in previewCandidates(item)"
                    :key="candidate.char_id || candidate.name"
                  >
                    <span class="rc-portrait"
                      ><span class="rc-avatar rc-art">
                        <img
                          v-if="!brokenAvatars.has(candidate.name)"
                          :src="avatarUrl(candidate.name)"
                          alt=""
                          loading="lazy"
                          @error="markAvatarBroken(candidate.name)"
                        />
                        <span v-else>{{ candidate.name.slice(0, 1) }}</span>
                      </span>
                      <RecruitPotential
                        :level="poolRoster[candidate.char_id]?.potential"
                        :unowned="poolRoster[candidate.char_id]?.owned === false"
                    /></span>
                    <span class="manual__name"
                      >{{ candidate.name
                      }}<RecruitStars v-if="candidate.stars" :stars="candidate.stars"
                    /></span>
                  </li>
                </ul>
                <button
                  v-if="candidateCount(item) > 6"
                  class="rc-link manual__more"
                  type="button"
                  :aria-expanded="!!showCandidates[item.id]"
                  @click="showCandidates[item.id] = !showCandidates[item.id]"
                >
                  {{
                    showCandidates[item.id]
                      ? '收起干员名单'
                      : '查看其余 ' + (candidateCount(item) - 6) + ' 位干员'
                  }}
                </button>
              </template>
              <p v-else class="rc-note">未找到符合条件的干员，请重新选择标签。</p>
            </div>
          </div>

          <div class="rc-row manual__actions">
            <div class="manual__review">
              <strong>{{ slotLabel(item) }}</strong>
              <RecruitTags v-if="selectedOf(item).length" :tags="selectedOf(item)" /><span v-else
                >尚未选择标签</span
              >
            </div>
            <n-button type="primary" :disabled="!canSubmit(item)" @click="submit(item)">
              {{
                feedback?.tone === 'error' && feedback?.action === 'choose'
                  ? '重新提交'
                  : '确认招募'
              }}
            </n-button>
            <n-button
              :type="skipConfirm[item.id] ? 'error' : 'default'"
              :secondary="Boolean(skipConfirm[item.id])"
              :disabled="saving"
              @click="requestSkip(item)"
            >
              {{ skipLabel(item) }}
            </n-button>
            <span
              v-if="index === 0 && (feedbackText || error)"
              class="manual__feedback"
              :class="feedbackTone"
              role="status"
            >
              {{ feedbackText || error }}
            </span>
          </div>
        </div>
      </template>
      <div
        v-else
        :ref="(element) => setStatusRef(item.id, element)"
        class="rc-surface rc-row manual__waiting"
        tabindex="-1"
        role="status"
        aria-busy="true"
      >
        <strong>正在提交招募请求…</strong>
        <span class="rc-note">{{ slotLabel(item) }}</span><RecruitTags :tags="chainTags(item)" />
      </div>
    </section>

    <section v-if="compactItems.length" class="rc-group" aria-label="等待执行的公招标签">
      <header class="rc-group__head">
        <h2 class="rc-group__title">已提交的标签组合</h2>
        <button type="button" class="rc-link rc-group__tools manual__close" @click="emit('close')">
          收起
        </button>
      </header>
      <ul class="rc-surface rc-rows">
        <li
          v-for="item in compactItems"
          :id="`recruit-manual-slot-${item.slot}`"
          :key="item.id"
          class="rc-row manual__compact"
        >
          <strong>{{ slotLabel(item) }}</strong>
          <RecruitTags :tags="chainTags(item)" />
          <span v-if="!requested(item) || item.status_detail === 'no_permit'" class="rc-note">{{
            compactState(item)
          }}</span>
          <span v-else role="status" class="rc-tone-accent">已提交，等待确认是否开始招募</span>
          <span class="manual__compact-actions">
            <n-button
              v-if="requested(item)"
              size="small"
              :loading="refreshing"
              :disabled="saving || refreshing"
              @click="emit('refresh', item)"
              >更新状态</n-button
            >
            <n-button
              v-else
              size="small"
              :loading="isSubmitting(item)"
              :disabled="saving"
              @click="executeNow(item)"
            >
              请求立即招募
            </n-button>
            <n-button
              v-if="item.status_detail !== 'starting'"
              size="small"
              :type="skipConfirm[item.id] ? 'error' : 'default'"
              :secondary="Boolean(skipConfirm[item.id])"
              :disabled="saving"
              @click="requestSkip(item)"
            >
              {{ skipLabel(item) }}
            </n-button>
          </span>
        </li>
      </ul>
    </section>

    <div v-if="showTrailingFeedback" class="manual__result">
      <p class="manual__feedback" :class="feedbackTone" role="status">
        {{ feedbackText || error }}
      </p>
      <button
        v-if="!compactItems.length"
        class="rc-link manual__close"
        type="button"
        @click="emit('close')"
      >
        收起
      </button>
    </div>
  </div>
</template>

<style scoped>
.manual {
  display: grid;
  gap: var(--rc-gap);
  min-width: 0;
}

.manual,
.manual [id] {
  scroll-margin-top: 64px;
}

.manual__picker {
  flex-wrap: wrap;
  padding-block: 12px;
  box-shadow: 0 1px 0 var(--rc-line);
}

.manual__combo-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 12px;
  justify-content: space-between;
}
.manual__combo-head h3 {
  margin: 0;
}
.manual__all {
  font-size: 13px;
}
.manual__toggle {
  display: none;
}
.manual__picker > button {
  margin-left: auto;
}
.manual__guarantee {
  display: flex;
  gap: 12px;
  align-items: baseline;
  margin: 0;
}
.manual__guarantee strong {
  font-size: 20px;
  line-height: 1.35;
}
.manual__guarantee span {
  font-size: 14px;
  font-weight: 600;
}
.manual__more {
  margin-top: 12px;
}
.manual__result {
  display: flex;
  gap: 10px;
  align-items: center;
  padding: 4px;
}
.manual__result p {
  margin: 0;
}

.manual__body {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr);
}

.manual__combos,
.manual__preview {
  min-width: 0;
  padding: 14px var(--rc-pad) 16px;
}

.manual__preview {
  background: color-mix(in srgb, var(--rc-page) 60%, transparent);
  border-left: 1px solid var(--rc-line);
}

.manual__preview:only-child {
  grid-column: 1 / -1;
  border: none;
}

.manual__combos .rc-rows > li {
  border: 0;
}
.manual__combos .rc-rows {
  margin-top: 6px;
}

.manual__combo {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-height: 44px;
  padding: 7px 8px;
  transition: background-color 160ms;
  border: 0;
  border-radius: var(--rc-radius-sm);
  outline-offset: -4px;
  background: none;
  color: var(--rc-ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.manual__combo:hover {
  background: var(--rc-fill);
}

.manual__combo[aria-pressed='true'] {
  background: var(--rc-accent-fill);
}

.manual__combo-tags :deep(.rc-chip) {
  font-size: 12px;
  padding-inline: 7px;
}

.manual__badge {
  flex: none;
  color: var(--rc-accent-ink);
  font-size: 13px;
}

.manual__combo-meta {
  --star-size: 15px;
  margin-left: auto;
  color: var(--rc-muted);
  font-size: 13px;
  white-space: nowrap;
}

.manual__preview .rc-note {
  margin-top: 2px;
}

.manual__pool-title {
  margin-top: 12px;
}

.manual__candidates {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(145px, 100%), 1fr));
  align-items: center;
  gap: 20px 12px;
  margin: 12px 0 0;
  padding: 0;
  list-style: none;
}

.manual__candidates li {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  font-size: 13px;
}

.manual__candidates .rc-portrait {
  --art-size: clamp(50px, 6cqi, 70px);
  --potential-size: 23px;
}
.manual__name {
  min-width: 0;
  overflow-wrap: anywhere;
  display: grid;
  --star-size: 17px;
  font-size: 15px;
  font-weight: 600;
}

.manual__review {
  display: flex;
  align-items: baseline;
  gap: 4px 12px;
  flex-wrap: wrap;
  margin-right: auto;
  color: var(--rc-muted);
  font-size: 13px;
}

.manual__review strong {
  color: var(--rc-ink);
}

.manual__actions {
  flex-wrap: wrap;
  padding-block: 12px;
  box-shadow: 0 -1px 0 var(--rc-line);
}

.manual__feedback {
  flex-basis: 100%;
  color: var(--rc-muted);
  font-size: 13px;
}

.manual__feedback.is-error {
  color: var(--rc-error-ink);
}

.manual__waiting {
  gap: 12px;
}

.manual__compact {
  flex-wrap: wrap;
}

.manual__compact-actions {
  display: flex;
  gap: 8px;
  margin-left: auto;
}

@container recruit-page (max-width: 760px) {
  .manual__body {
    grid-template-columns: minmax(0, 1fr);
  }

  .manual__picker {
    gap: 8px;
  }

  .manual__combos {
    padding-block: 0 8px;
  }
  .manual__combos h3,
  .manual__combos:not(.is-open) .manual__all,
  .manual__combos:not(.is-open) .rc-rows {
    display: none;
  }
  .manual__toggle {
    display: inline-flex;
    min-height: 32px;
  }

  .manual__candidates {
    grid-template-columns: repeat(auto-fit, minmax(min(135px, 100%), 1fr));
    gap: 10px 6px;
  }
  .manual__picker {
    box-shadow: none;
    padding-bottom: 4px;
  }
  .manual__picker > button {
    margin-left: 0;
  }
  .manual__picker .rc-chips {
    gap: 5px;
  }
  .manual__tag {
    padding-inline: 8px;
  }
  .manual__actions {
    gap: 8px;
  }
  .manual__name {
    overflow-wrap: anywhere;
    min-width: 0;
  }

  .manual__preview {
    border-top: 1px solid var(--rc-line);
    border-left: 0;
  }

  .manual__review {
    width: 100%;
  }

  .manual__combo {
    padding-inline: 6px;
    font-size: 13px;
  }

  .manual__actions .n-button {
    flex: auto;
  }
}
</style>
