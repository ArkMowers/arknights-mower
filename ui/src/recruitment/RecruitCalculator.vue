<script setup>
import { computed, ref, watch, onMounted, onBeforeUnmount, onActivated, onDeactivated } from 'vue'
import { RECRUIT_POOL, annotateCandidate, calculateRecruitCombinations } from './calculator'
import {
  normalizeTags,
  selectionLimit,
  tagGroups,
  tagAppearance,
  groupCombinations,
  byRarity
} from './calculatorView'
import { useCalculatorMotion, rotateWay } from './useCalculatorMotion'
import CalculatorPortrait from './CalculatorPortrait.vue'
import CalculatorIcon from './CalculatorIcon.vue'
import RecruitStars from './RecruitStars.vue'
import './recruitCalculator.css'

const props = defineProps({
  initialTags: { type: Array, default: () => [] },
  initialKey: String,
  revision: Number,
  slots: { type: Array, default: () => [] },
  poolRoster: { type: Object, default: () => ({}) },
  dark: Boolean
})
const emit = defineEmits(['update:tags', 'carry'])
const main = ref(),
  overlay = ref(),
  root = ref()
const animate = useCalculatorMotion(main, overlay)
const mobile = ref(false)
const category = ref(3)
const selectedTags = ref(normalizeTags(props.initialTags))
const sourceKey = ref(props.initialKey)
const filterMode = ref('all'),
  sort = ref(0),
  menu = ref('')
const reverse = ref(false),
  only = ref(false),
  missingOnly = ref(true)
const search = ref(''),
  target = ref('')
const ways = ref(new Map()),
  highlighted = ref('')
const filters = [
  { value: 'all', label: '全部组合' },
  { value: 'lock', label: '四星起或支援机械' },
  { value: 'unowned', label: '含未持有' }
]
const sortOptions = ['默认顺序', '潜能从低到高', '潜能从高到低']
const slotImports = computed(() =>
  [1, 2, 3, 4].map((slot) => {
    const row = props.slots.find((s) => s.slot === slot)
    const tags = row?.status === 'locked' ? [] : normalizeTags(row?.tags)
    return { slot, key: row?.key ?? String(slot), tags, editable: row?.editable }
  })
)
const source = computed(() =>
  slotImports.value.find(
    (s) =>
      s.key === sourceKey.value &&
      s.tags.length &&
      selectedTags.value.every((t) => s.tags.includes(t))
  )
)

function switchInput(tags, key) {
  selectedTags.value = normalizeTags(tags)
  sourceKey.value = key
  target.value = ''
  search.value = ''
  filterMode.value = 'all'
  ways.value.clear()
  highlighted.value = ''
  only.value = false
}
watch(
  () => props.revision,
  () => {
    reverse.value = false
    switchInput(props.initialTags, props.initialKey)
    if (main.value) main.value.querySelector('.blocks')?.scrollTo(0, 0)
  }
)
watch(
  () => props.initialTags,
  (tags) => {
    if (
      props.initialKey !== sourceKey.value ||
      normalizeTags(tags).join() !== selectedTags.value.join()
    )
      switchInput(tags, props.initialKey)
  }
)
function applyTags(tags, key, reason = 'tag') {
  animate(reason)
  switchInput(tags, key)
  emit('update:tags', [...selectedTags.value], key)
}
function importSlot(s) {
  if (!s.tags.length) return
  if (s.key === source.value?.key) applyTags([], undefined, 'slot')
  else applyTags(s.tags, s.key, 'slot')
}
function toggleTag(tag) {
  const old = selectedTags.value
  if (!old.includes(tag) && old.length >= selectionLimit) return
  const next = old.includes(tag) ? old.filter((t) => t !== tag) : [...old, tag]
  applyTags(
    next,
    next.length && next.every((t) => source.value?.tags.includes(t)) ? source.value.key : undefined
  )
}
function clearTags() {
  applyTags([])
}
const pool = computed(() => RECRUIT_POOL.map((o) => annotateCandidate(o, props.poolRoster)))
const missing = computed(() => pool.value.filter((o) => o.unowned))
const known = computed(() => pool.value.some((o) => o.owned != null))
const unowned = computed(() => known.value && missingOnly.value)
const visibleNames = computed(() =>
  (unowned.value ? missing.value : pool.value).filter((o) =>
    o.name.toLowerCase().includes(search.value.trim().toLowerCase())
  )
)
const allCombinations = computed(() =>
  calculateRecruitCombinations(selectedTags.value, props.poolRoster)
)
const unit = computed(() => {
  if (!reverse.value) return null
  const people = visibleNames.value
  const byId = new Map(people.map((o) => [o.charId, o]))
  if (byId.has(target.value)) return byId.get(target.value)
  for (const c of allCombinations.value)
    for (const o of c.candidates) if (byId.has(o.charId)) return byId.get(o.charId)
  return people[0]
})
const filteredCombinations = computed(() => {
  if (reverse.value) {
    if (!unit.value) return []
    const rows = only.value
      ? allCombinations.value
      : calculateRecruitCombinations(unit.value.tags, props.poolRoster)
    return rows.filter((c) => c.candidates.some((o) => o.charId === unit.value.charId))
  }
  if (filterMode.value === 'lock')
    return allCombinations.value.filter((c) => c.guaranteedStars >= 4 || c.guaranteedStars === 1)
  if (filterMode.value === 'unowned')
    return allCombinations.value.filter((c) => c.candidates.some((o) => o.unowned))
  return allCombinations.value
})
const comboGroups = computed(() =>
  groupCombinations(filteredCombinations.value).map((group) => ({
    ...group,
    grades: byRarity(group.candidates, sort.value, unit.value?.charId)
  }))
)
const scopeLabel = computed(() => (source.value ? source.value.slot + ' 号位' : '已选标签'))
const empty = computed(() => {
  if (reverse.value)
    return !unit.value
      ? '请选择干员'
      : only.value
        ? scopeLabel.value + '没有能招募' + unit.value.name + '的组合'
        : '暂无匹配的标签组合'
  return !selectedTags.value.length
    ? '选择标签后可查看对应的干员'
    : filterMode.value !== 'all'
      ? '没有符合筛选条件的组合'
      : '没有同时符合这些标签的干员'
})
const indexFor = (g) => (ways.value.get(g.key) || 0) % g.choices.length
const current = (g) => g.choices[indexFor(g)]
const preview = computed(() => {
  const group = !reverse.value && comboGroups.value.find((g) => g.key === highlighted.value)
  return group ? current(group).tags : []
})
function swap(g, button) {
  ways.value.set(g.key, (indexFor(g) + 1) % g.choices.length)
  rotateWay(button)
}
function canReturn(g) {
  return (
    source.value?.editable &&
    (!reverse.value || only.value) &&
    current(g).tags.every((tag) => source.value.tags.includes(tag))
  )
}
function carry(g, button) {
  if (!canReturn(g)) return
  const choice = current(g)
  emit('carry', {
    key: source.value.key,
    slot: source.value.slot,
    tags: [...choice.tags],
    minutes: choice.durationMinutes,
    from: button?.closest('.pack')?.querySelector('.method[aria-hidden=false]')
  })
}
function change(reason, dir = 1) {
  animate(reason, dir)
  highlighted.value = ''
  if (!['order', 'mode', 'cat'].includes(reason)) ways.value.clear()
}
function tab(value) {
  if (value === reverse.value) return
  change('tab', value ? 1 : -1)
  reverse.value = value
  only.value = false
}
function setCategory(index) {
  change('cat', index > category.value ? 1 : -1)
  category.value = index
}
function setScope(value) {
  change('scope')
  only.value = value
}
function pick(op, fromList = false) {
  change(fromList ? 'pick' : 'target')
  if (fromList) {
    if (!reverse.value) {
      reverse.value = true
      only.value = true
    }
    missingOnly.value = op.unowned
    search.value = ''
  }
  target.value = op.charId
}
function ownership(value) {
  change('owned')
  missingOnly.value = value
  target.value = ''
}
watch(search, () => {
  if (reverse.value) change('search')
})
function toggleMenu(name) {
  animate(name)
  menu.value = menu.value === name ? '' : name
}
function closeMenu(e) {
  if (!menu.value) return
  if (e?.target?.closest?.('.menuWrap') && root.value.contains(e.target)) return
  menu.value = ''
}
function chooseMenu(value) {
  const trigger = root.value?.querySelector('.menuWrap button[aria-expanded=true]')
  if (typeof value === 'number') {
    change('order')
    sort.value = value
  } else {
    change('mode')
    filterMode.value = value
  }
  menu.value = ''
  trigger?.focus({ preventScroll: true })
}

let observer
function activate() {
  if (observer) return
  if (root.value.clientWidth) mobile.value = root.value.clientWidth < 720
  observer = new ResizeObserver(([entry]) => {
    if (entry.contentRect.width) mobile.value = entry.contentRect.width < 720
  })
  observer.observe(root.value)
  document.addEventListener('pointerdown', closeMenu)
  document.addEventListener('focusin', closeMenu)
}
function deactivate() {
  observer?.disconnect()
  observer = null
  document.removeEventListener('pointerdown', closeMenu)
  document.removeEventListener('focusin', closeMenu)
  menu.value = ''
  highlighted.value = ''
}
onMounted(activate)
onActivated(activate)
onDeactivated(deactivate)
onBeforeUnmount(deactivate)
const vSticky = {
  mounted(el) {
    // 使用本轮布局的结果。逐个写入样式后再读 offsetHeight 会让每组都触发一次布局。
    el.observer = new ResizeObserver(([entry]) => {
      const height = entry.borderBoxSize[0]?.blockSize
      if (height) el.parentElement?.style.setProperty('--sticky', height + 'px')
    })
    el.observer.observe(el, { box: 'border-box' })
  },
  unmounted(el) {
    el.observer.disconnect()
  }
}
</script>
<template>
  <div ref="root" class="rc-calculator" :class="{ dark }" @keydown.esc="closeMenu()">
    <div class="screen">
      <div ref="main" class="inside">
        <div class="split">
          <section class="paper selector">
            <div class="head">
              <div class="pair">
                <div class="chooser" role="group" aria-label="查询方式" :data-reverse="reverse">
                  <button type="button" :aria-pressed="!reverse" @click="tab(false)">
                    选择标签
                  </button>
                  <button type="button" :aria-pressed="reverse" @click="tab(true)">干员反查</button>
                </div>
              </div>
              <div v-if="!reverse" class="pair">
                <span class="sub">已选 {{ selectedTags.length }}/{{ selectionLimit }}</span>
                <button
                  type="button"
                  class="soft"
                  :disabled="!selectedTags.length"
                  @click="clearTags"
                >
                  清空
                </button>
              </div>
            </div>
            <div v-if="!reverse" class="panelBody">
              <div class="inputBar">
                <div class="modes slots" role="group" aria-label="公招位">
                  <button
                    type="button"
                    v-for="s in slotImports"
                    :key="s.slot"
                    :data-slot="s.slot"
                    :aria-pressed="source?.key === s.key"
                    :disabled="!s.tags.length"
                    :aria-label="
                      (s.key === source?.key ? '取消选择' : '') +
                      s.slot +
                      ' 号位，' +
                      (s.tags.join('、') || '暂无可用标签')
                    "
                    @click="importSlot(s)"
                  >
                    {{ s.slot }} 号位
                  </button>
                </div>
              </div>
              <template v-if="mobile">
                <div class="tray">
                  <button
                    v-for="tag in selectedTags"
                    :key="tag"
                    type="button"
                    class="word"
                    :class="tagAppearance(tag)"
                    :aria-label="'移除' + tag"
                    @click="toggleTag(tag)"
                  >
                    {{ tag }}<CalculatorIcon name="close" />
                  </button>
                  <span v-if="!selectedTags.length" class="sub">选择公招位或下方标签</span>
                </div>
                <div class="tabs modes" role="group" aria-label="标签分类">
                  <button
                    type="button"
                    v-for="(g, i) in tagGroups"
                    :key="g.key"
                    :aria-pressed="category === i"
                    @click="setCategory(i)"
                  >
                    {{ g.label }}
                  </button>
                </div>
              </template>
              <div class="mainTags">
                <template v-for="(g, i) in tagGroups" :key="g.key">
                  <div v-if="!mobile || i === category" class="tagGroup" :class="'g' + i">
                    <span v-if="!mobile" class="sub">{{ g.label }}</span>
                    <div class="items">
                      <button
                        type="button"
                        v-for="t in g.tags"
                        :key="t.tag"
                        class="chip"
                        :class="[t.cls, { preview: preview.includes(t.tag) }]"
                        :aria-pressed="selectedTags.includes(t.tag)"
                        :aria-label="t.label"
                        :disabled="
                          selectedTags.length >= selectionLimit && !selectedTags.includes(t.tag)
                        "
                        @click="toggleTag(t.tag)"
                      >
                        <span v-if="g.key === 'profession'" class="careerName">{{ t.tag }}</span>
                        <template v-else>{{ t.tag }}</template>
                      </button>
                    </div>
                  </div>
                </template>
              </div>
            </div>
            <div v-else class="panelBody directory">
              <div class="searchBar">
                <div class="modes owner" role="group" aria-label="持有情况">
                  <button
                    type="button"
                    class="missing"
                    :disabled="!known"
                    :aria-pressed="unowned"
                    @click="ownership(true)"
                  >
                    未持有 {{ known ? missing.length : '—' }}
                  </button>
                  <button type="button" :aria-pressed="!unowned" @click="ownership(false)">
                    全部 {{ pool.length }}
                  </button>
                </div>
                <div class="query">
                  <input
                    v-model="search"
                    type="search"
                    placeholder="搜索干员"
                    autocomplete="off"
                    maxlength="32"
                    aria-label="搜索干员"
                  />
                </div>
              </div>
              <div v-if="visibleNames.length" class="people" role="region" aria-label="选择干员">
                <button
                  type="button"
                  v-for="op in visibleNames"
                  :key="op.charId"
                  class="person"
                  :aria-pressed="op.charId === unit?.charId"
                  @click="pick(op)"
                >
                  <CalculatorPortrait :op="op" /><RecruitStars class="stars" :stars="op.stars" />
                </button>
              </div>
              <div v-else class="empty">
                没有找到干员<button
                  v-if="unowned"
                  type="button"
                  class="soft"
                  @click="ownership(false)"
                >
                  在全部干员中查找
                </button>
              </div>
            </div>
          </section>
          <section class="paper listPane">
            <div class="head matchHead">
              <div class="pair" aria-live="polite">
                <h2>{{ reverse ? unit?.name || '干员反查' : '标签组合' }}</h2>
                <span class="sub">{{ filteredCombinations.length }} 组</span>
              </div>
              <div class="tools">
                <div v-if="reverse" class="modes scope" role="group" aria-label="反查范围">
                  <button type="button" :aria-pressed="!only" @click="setScope(false)">全部</button>
                  <button
                    type="button"
                    :aria-pressed="only"
                    :disabled="!selectedTags.length"
                    @click="setScope(true)"
                  >
                    {{ scopeLabel }}
                  </button>
                </div>
                <div v-else class="menuWrap">
                  <button
                    type="button"
                    :aria-expanded="menu === 'filter'"
                    @click="toggleMenu('filter')"
                  >
                    {{ filters.find((f) => f.value === filterMode).label
                    }}<CalculatorIcon name="down" />
                  </button>
                  <div v-if="menu === 'filter'" class="menu" role="group" aria-label="筛选组合">
                    <button
                      v-for="f in filters"
                      :key="f.value"
                      type="button"
                      :aria-pressed="filterMode === f.value"
                      :disabled="f.value === 'unowned' && !known"
                      @click="chooseMenu(f.value)"
                    >
                      {{ f.label }}<CalculatorIcon v-if="filterMode === f.value" name="check" />
                    </button>
                  </div>
                </div>
                <div class="menuWrap sortWrap">
                  <button
                    type="button"
                    class="orderButton"
                    :aria-label="'同星级排序，' + sortOptions[sort]"
                    :data-value="sort"
                    :aria-expanded="menu === 'sort'"
                    @click="toggleMenu('sort')"
                  >
                    <CalculatorIcon :name="sort === 1 ? 'ascending' : 'sort'" /><span>{{
                      sort ? '潜能' : '排序'
                    }}</span>
                  </button>
                  <div v-if="menu === 'sort'" class="menu" role="group" aria-label="同星级排序">
                    <button
                      type="button"
                      v-for="(opt, i) in sortOptions"
                      :key="opt"
                      :aria-pressed="sort === i"
                      @click="chooseMenu(i)"
                    >
                      {{ opt }}<CalculatorIcon v-if="sort === i" name="check" />
                    </button>
                  </div>
                </div>
              </div>
            </div>
            <div
              v-if="comboGroups.length"
              class="blocks"
              role="region"
              aria-label="标签组合和干员名单"
            >
              <section
                v-for="g in comboGroups"
                :key="g.key"
                class="pack"
                :data-min="g.stars"
                @pointerenter="highlighted = g.key"
                @pointerleave="highlighted = ''"
                @focusin="highlighted = g.key"
                @focusout="highlighted = ''"
              >
                <div v-sticky class="packTitle">
                  <h3 class="inlineTags" aria-live="polite">
                    <span
                      class="method"
                      v-for="(choice, i) in g.choices"
                      :key="choice.key"
                      :aria-hidden="i !== indexFor(g)"
                    >
                      <span class="combo"
                        ><span v-for="tag in choice.tags" :key="tag" :class="tagAppearance(tag)">{{
                          tag
                        }}</span></span
                      >
                    </span>
                  </h3>
                  <div class="packActions">
                    <button
                      v-if="canReturn(g)"
                      type="button"
                      class="carry"
                      :aria-label="
                        '将' + current(g).tags.join('、') + '带回' + source.slot + '号位'
                      "
                      @click="carry(g, $event.currentTarget)"
                    >
                      <CalculatorIcon name="undo" /><span
                        ><span class="carryText">带回 </span>{{ source.slot }} 号位</span
                      >
                    </button>
                    <button
                      v-if="g.choices.length > 1"
                      type="button"
                      class="another"
                      :aria-label="
                        '换个选法，当前第' + (indexFor(g) + 1) + '种，共' + g.choices.length + '种'
                      "
                      @click="swap(g, $event.currentTarget)"
                    >
                      <CalculatorIcon name="swap" /><span>换个选法</span
                      ><span class="fraction">{{ indexFor(g) + 1 }}/{{ g.choices.length }}</span>
                    </button>
                  </div>
                </div>
                <div class="tiers">
                  <div
                    v-for="level in g.grades"
                    :key="level.stars"
                    class="grade"
                    :class="{ lowest: level.stars === g.stars }"
                    :data-grade="level.stars"
                  >
                    <div class="rLabel">
                      <div
                        class="rating"
                        role="img"
                        :aria-label="
                          (level.stars === g.stars ? '标签全部保留时，最低为' : '') +
                          level.stars +
                          '星'
                        "
                      >
                        <RecruitStars class="stars" :stars="level.stars" /><span
                          v-if="level.stars === g.stars && g.grades.length > 1"
                          class="minNote"
                          >起</span
                        >
                      </div>
                    </div>
                    <div class="staff">
                      <button
                        type="button"
                        v-for="op in level.people"
                        :key="op.charId"
                        class="cellOp"
                        :class="{ found: op.charId === unit?.charId }"
                        :aria-label="
                          '反查' +
                          op.name +
                          (op.unowned ? '，未持有' : op.potential ? '，潜能 ' + op.potential : '')
                        "
                        @click="pick(op, true)"
                      >
                        <CalculatorPortrait :op="op" />
                      </button>
                    </div>
                  </div>
                </div>
              </section>
            </div>
            <div v-else class="empty">
              {{ empty }}
              <button
                v-if="reverse && only && unit"
                type="button"
                class="soft"
                @click="setScope(false)"
              >
                查看全部组合
              </button>
              <button
                v-else-if="!reverse && filterMode !== 'all'"
                type="button"
                class="soft"
                @click="chooseMenu('all')"
              >
                显示全部
              </button>
            </div>
          </section>
        </div>
        <div class="rule">每组最多 3 个标签，按标签全部保留计算</div>
      </div>
      <div ref="overlay" class="fade" inert aria-hidden="true"></div>
    </div>
  </div>
</template>
