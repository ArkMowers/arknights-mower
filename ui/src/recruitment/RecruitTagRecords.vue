<script setup>
import { ref, computed, inject, watch, nextTick } from 'vue'
import { sources, hints, stamp } from './tagStatistics'
import { isRareTag } from './tags'
import TagPager from './TagPager.vue'
import { useTagMotion } from './useTagMotion'
const props = defineProps({ row: Object, stats: Object })
defineEmits(['records', 'open-calculator'])
const root = ref(null)
const axios = inject('axios', null)
const page = ref(0)
const cache = ref(null)
const failed = ref(false)
const pending = ref(false)
const retry = ref(0)
const { arrive } = useTagMotion(root)
const history = computed(() => props.stats.tag_history)
const count = computed(() => (history.value?.through ? props.row.n : props.row.records.length))
const summary = computed(() =>
  Object.entries(sources)
    .map(([key, label]) => ({ label, n: props.row.source_counts?.[key] }))
    .filter((item) => item.n)
)
const slice = computed(() => {
  const start = page.value * 2
  const end = Math.min(count.value, start + 2)
  if (end <= props.row.records.length) return props.row.records.slice(start, end)
  const from = cache.value?.offset
  if (start >= from && end <= from + cache.value.groups.length)
    return cache.value.groups.slice(start - from, end - from)
  return []
})
watch(
  () => props.row,
  () => {
    page.value = 0
    cache.value = null
  }
)
watch(
  [() => props.row, page, retry],
  async ([row, index], old, onCleanup) => {
    failed.value = false
    pending.value = false
    if (index * 2 >= count.value || slice.value.length) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    const offset = Math.floor(index / 10) * 20
    pending.value = true
    try {
      const { start, end, slot } = props.stats.filters || {}
      const response = await axios.get(import.meta.env.VITE_HTTP_URL + '/recruitment/tag-groups', {
        params: { tag: row.tag, through: history.value.through, start, end, slot, offset },
        timeout: 15000,
        signal: controller.signal
      })
      if (controller.signal.aborted) return
      const groups = response.data?.groups
      if (
        !Array.isArray(groups) ||
        groups.length !== Math.min(count.value - offset, 20) ||
        !groups.every((g) => Array.isArray(g.tags) && g.tags.includes(row.tag))
      )
        throw Error()
      cache.value = { offset, groups }
    } catch {
      if (!controller.signal.aborted) failed.value = true
    } finally {
      if (!controller.signal.aborted) pending.value = false
    }
  },
  { immediate: true }
)
let direction = 1
function turn(n) {
  direction = n
  page.value += n
}
watch(slice, async (rows) => {
  if (!rows.length) return
  await nextTick()
  root.value?.querySelectorAll('.event').forEach((el) => arrive(el, direction))
})
</script>
<template>
  <section ref="root" class="panel logs">
    <div class="row">
      <div class="pair">
        <h2>
          <button
            type="button"
            :data-tip="'查看' + row.tag + '的招募记录'"
            @click="$emit('records', { kind: 'tags', name: row.tag })"
          >
            出现记录
          </button>
        </h2>
        <span class="logtotal">共 {{ row.n }} 次</span>
      </div>
      <div class="navnote">
        <div class="source">
          <span v-for="s in summary" :key="s.label" :data-tip="hints[s.label]"
            >{{ s.label }} <b>{{ s.n }} 次</b></span
          >
        </div>
        <TagPager :page="page" :count="count" :size="2" @turn="turn" />
      </div>
    </div>
    <div v-if="failed" role="alert" class="emptymsg">
      读取标签记录失败 <button type="button" class="link" @click="retry++">重试</button>
    </div>
    <div v-else-if="pending" role="status" class="rc-skeleton" aria-label="正在读取标签记录" />
    <template v-else-if="slice.length">
      <div v-for="item in slice" :key="item.tag_group_id" class="event">
        <time
          >{{ stamp(item.occurred_at)[0] }}<span>{{ stamp(item.occurred_at)[1] }}</span></time
        ><span class="muted">{{ item.slot }} 号位</span>
        <span class="from" :data-tip="hints[sources[item.source] || sources.unknown]">{{
          sources[item.source] || sources.unknown
        }}</span>
        <button
          type="button"
          class="tags"
          data-tip="计算标签组合"
          @click="$emit('open-calculator', item.tags)"
        >
          <span
            v-for="tag in item.tags"
            :key="tag"
            class="chip"
            :class="{ match: tag === row.tag, gold: isRareTag(tag) }"
            >{{ tag }}</span
          >
        </button>
      </div>
    </template>
    <div v-else class="emptymsg">
      {{ row.n ? '暂无对应的标签记录' : '所选范围内未出现「' + row.tag + '」' }}
    </div>
  </section>
</template>
