<script setup>
import RecruitStars from './RecruitStars.vue'
import { computed, ref, watch } from 'vue'
import { NInput, NSelect, NPagination } from 'naive-ui'
import RecruitDrawer from './RecruitDrawer.vue'
import RecruitOperator from './RecruitOperator.vue'
import { avatarUrl, countText, rateText } from './format'

const props = defineProps({
  stats: { type: Object, required: true },
  operator: { type: Object, default: null }
})
const emit = defineEmits(['update:operator', 'records', 'ledger', 'close-profile'])
const search = ref('')
const sort = ref('count')
const sortOptions = [
  { label: '按获得次数', value: 'count' },
  { label: '按星级', value: 'stars' }
]
const selected = ref(null)
const broken = ref(new Set())
const stars = computed(() =>
  (props.stats.summary?.stars || [])
    .filter((row) => row?.stars >= 1 && row.stars <= 6)
    .toSorted((a, b) => b.stars - a.stars)
)
const matches = computed(() => {
  const query = search.value.trim().toLocaleLowerCase()
  return (props.stats.operators || [])
    .filter(
      (op) =>
        (!selected.value || op.stars === selected.value) &&
        (!query || op.name?.toLocaleLowerCase().includes(query))
    )
    .toSorted((a, b) =>
      sort.value === 'stars'
        ? b.stars - a.stars || b.count - a.count
        : b.count - a.count || b.stars - a.stars
    )
})
const page = ref(0)
const pageSize = 6
const pages = computed(() => Math.ceil(matches.value.length / pageSize))
const visible = computed(() =>
  matches.value.slice(page.value * pageSize, (page.value + 1) * pageSize)
)

function same(op) {
  return (
    props.operator &&
    (op.char_id && props.operator.char_id
      ? op.char_id === props.operator.char_id
      : op.name === props.operator.name)
  )
}
function reset() {
  selected.value = null
  search.value = ''
}
function choose(star) {
  selected.value = selected.value === star ? null : star
}
watch([selected, search, sort, () => props.stats], () => {
  page.value = 0
  if (props.operator) emit('update:operator', null)
})
</script>
<template>
  <section class="rc-panel haul" aria-labelledby="haul-title">
    <header class="rc-panel-head">
      <h2 id="haul-title">招募结果</h2>
      <span class="rc-note" aria-live="polite" data-tip="重复获得同一名干员只计为一位">
        <RecruitStars v-if="selected" :stars="selected" /> {{ countText(matches.length) }} 位
      </span>
      <button v-if="selected || search" type="button" class="rc-link" @click="reset">
        清除筛选
      </button>
      <div v-if="stats.operators.length" class="haul__search">
        <n-input
          v-model:value="search"
          size="small"
          placeholder="搜索干员"
          clearable
          aria-label="搜索干员"
        />
        <n-select v-model:value="sort" size="small" :options="sortOptions" aria-label="干员排序" />
      </div>
    </header>
    <template v-if="stats.summary?.results">
      <div class="haul__distribution">
        <div role="group" aria-label="按星级筛选干员" class="haul__filters">
          <button
            v-for="row in stars"
            :key="row.stars"
            type="button"
            :aria-pressed="selected === row.stars"
            :data-tip="`${row.stars}星，获得 ${countText(row.count)} 次，占全部招募结果的 ${rateText(row.rate)}`"
            @click="choose(row.stars)"
          >
            <RecruitStars :stars="row.stars" />
            <strong>{{ countText(row.count) }}</strong>
            <span class="haul__share" aria-hidden="true">
              <span
                v-if="row.count"
                :style="{ width: (100 * row.count) / stats.summary.results + '%' }"
              />
            </span>
          </button>
        </div>
        <div class="haul__roster">
          <ol
            v-if="visible.length"
            :key="[page, sort, search, selected].join('-')"
            class="haul__people rc-reveal"
            aria-label="获得的干员及次数"
          >
            <template v-for="op in visible" :key="op.char_id || op.name">
              <li>
                <button
                  type="button"
                  class="hire"
                  @click="emit('update:operator', same(op) ? null : op)"
                  :aria-expanded="Boolean(same(op))"
                  aria-haspopup="dialog"
                  :aria-label="'查看' + op.name + '的招募记录'"
                >
                  <span class="rc-avatar rc-art">
                    <img
                      v-if="!broken.has(op.name)"
                      :src="avatarUrl(op.name)"
                      alt=""
                      @error="broken.add(op.name)"
                    />
                    <span v-else>{{ op.name?.slice(0, 1) }}</span>
                  </span>
                  <span class="haul__name">
                    <strong>{{ op.name }}</strong>
                    <RecruitStars v-if="op.stars" :stars="op.stars" />
                  </span>
                  <span class="haul__count">
                    <strong>{{ countText(op.count) }} <small>次</small></strong>
                    <span>{{ rateText(op.rate) }}</span>
                  </span>
                </button>
              </li>
            </template>
          </ol>
          <p v-else class="haul__empty">没有符合筛选条件的干员。</p>
          <div class="haul__pages" v-if="stats.operators.length > pageSize">
            <n-pagination
              v-if="pages > 1"
              size="small"
              :page="page + 1"
              :page-count="pages"
              :page-slot="5"
              @update:page="page = $event - 1"
            />
          </div>
        </div>
      </div>
    </template>
    <p v-else class="rc-empty">所选范围内暂无招募结果。</p>
    <RecruitDrawer :show="!!operator" title="干员招募记录" @close="emit('close-profile')">
      <RecruitOperator
        v-if="operator"
        :key="operator.name"
        :stats="stats"
        :operator="operator"
        @ledger="emit('ledger')"
        @records="emit('records', { kind: 'results', name: operator.name })"
      />
    </RecruitDrawer>
  </section>
</template>
<style scoped>
.haul {
  display: flex;
  flex-direction: column;
  container: haul / inline-size;
}
.haul__filters {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  margin: 0 var(--rc-panel-pad) 20px;
  gap: clamp(4px, 1.4cqi, 12px);
}
.haul__filters button,
.hire {
  font: inherit;
  color: inherit;
  cursor: pointer;
  border: 0;
  border-radius: var(--rc-radius-sm);
  background: none;
  transition:
    background 180ms var(--rc-ease),
    color 180ms var(--rc-ease);
}
.haul__filters button {
  --star-size: 18px;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  justify-items: center;
  padding: 6px 0;
}
.haul__filters button strong {
  font-size: 21px;
  font-weight: 650;
}
.haul__share {
  margin-top: 4px;
  width: 78%;
  height: 3px;
  background: var(--rc-line);
}
.haul__share span {
  display: block;
  height: 100%;
  background: var(--rc-plot);
  transition: width 250ms var(--rc-ease);
}
.haul__filters button:hover,
.hire:hover {
  background: var(--rc-fill);
}
.haul__filters button[aria-pressed='true'] {
  background: var(--rc-accent-fill);
  color: var(--rc-accent-ink);
}
.haul__filters button:is(:hover, [aria-pressed='true']) .haul__share span {
  background: var(--rc-accent);
}
.haul__people {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px clamp(10px, 1.8cqi, 24px);
  grid-auto-flow: row dense;
  align-items: center;
  margin: 0 var(--rc-panel-pad) var(--rc-panel-pad);
  padding: 0;
  list-style: none;
}
.hire {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: 8px;
  width: 100%;
  --art-size: var(--haul-art);
  text-align: left;
  padding: 6px 8px 6px 0;
  background: color-mix(in srgb, var(--rc-fill) 50%, transparent);
}
.haul__name,
.haul__count {
  display: grid;
  --star-size: 17px;
  min-width: 0;
  gap: 2px;
}
.haul__count {
  color: var(--rc-muted);
  text-align: right;
  font-size: 12px;
}
.haul__count strong {
  font-size: clamp(20px, 3.4cqi, 26px);
  line-height: 1.2;
  font-weight: 650;
  letter-spacing: -0.035em;
  color: var(--rc-ink);
}
.haul__count small {
  font-size: 12px;
  font-weight: 450;
}
.haul__name strong {
  overflow-wrap: anywhere;
  font-weight: 620;
  font-size: 15px;
  line-height: 1.3;
}
.haul__empty {
  margin: 0;
  text-align: center;
  color: var(--rc-muted);
  padding-block: 16px;
}

.haul__search {
  margin-left: auto;
  display: grid;
  grid-template-columns: minmax(0, 180px) 120px;
  gap: 10px;
}
.haul__pages {
  min-height: 36px;
  display: flex;
  align-items: flex-start;
  justify-content: center;
}
.haul__roster {
  --haul-art: clamp(58px, 9.8cqi, 82px);
  --haul-row: max(82px, calc(var(--haul-art) + 12px));
  min-width: 0;
}
.haul__people,
.haul__empty {
  min-height: calc(2 * var(--haul-row) + 10px);
  align-content: start;
}
.haul__empty {
  margin-bottom: var(--rc-panel-pad);
}
.hire {
  min-height: var(--haul-row);
}
.hire[aria-expanded='true'] {
  background: var(--rc-accent-fill);
}
@container haul (min-width:870px) {
  .haul__distribution {
    display: grid;
    grid-template-columns: clamp(160px, 17cqi, 215px) minmax(0, 1fr);
    gap: 8px;
    align-items: start;
    padding: 4px var(--rc-panel-pad) 0;
  }
  .haul__filters {
    grid-template-columns: minmax(0, 1fr);
    gap: 1px;
    margin: 0;
  }
  .haul__filters button {
    grid-template-columns: 68px minmax(0, 1fr) auto;
    gap: 8px;
    align-items: center;
    justify-items: start;
    padding: 4px 8px;
    --star-size: 17px;
    min-height: 33px;
  }
  .haul__filters button strong {
    grid-area: 1/3;
    font-size: 16px;
  }
  .haul__share {
    margin: 0;
    width: 100%;
  }
  .haul__people {
    margin-right: 0;
  }
  .haul__roster {
    --haul-art: clamp(62px, 8cqi, 88px);
    --haul-row: max(94px, calc(var(--haul-art) + 12px));
  }
}
@container haul (max-width:660px) {
  .haul__people,
  .haul__empty {
    min-height: calc(3 * var(--haul-row) + 20px);
  }
  .haul__people {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@container haul (max-width:620px) {
  .haul__search {
    width: 100%;
    grid-template-columns: minmax(0, 1fr) 116px;
    gap: 6px;
  }
}
@container haul (max-width:480px) {
  .haul__filters {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    margin-bottom: 10px;
  }
  .haul__filters button {
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    padding: 4px 8px;
  }
  .haul__filters button strong {
    font-size: 17px;
  }
  .haul__share {
    grid-column: 1/-1;
    width: 100%;
  }
  .haul__roster {
    --haul-art: clamp(48px, 14cqi, 66px);
  }
  .hire {
    grid-template-columns: auto minmax(0, 1fr);
    gap: 4px;
    padding-right: 4px;
  }
  .hire .rc-art {
    grid-row: span 2;
  }
  .haul__name {
    --star-size: 15px;
  }
  .haul__name strong {
    font-size: 14px;
  }
  .haul__count {
    display: flex;
    align-items: baseline;
    gap: 5px;
    flex-wrap: wrap;
  }
  .haul__count strong {
    font-size: 18px;
  }
}
@container haul (max-width:380px) {
  .haul__count span {
    display: none;
  }
  .haul__filters button {
    padding-inline: 4px;
    --star-size: 15px;
  }
  .haul__people {
    column-gap: 6px;
  }
}
</style>
