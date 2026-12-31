<script setup>
import {
  computed,
  ref,
  watch,
  onMounted,
  onActivated,
  onDeactivated,
  onBeforeUnmount,
  nextTick
} from 'vue'
import { recordPages } from './recordTimeline'
import { attachPages, enterHistory } from './recordPaging'
import RecruitRecordStep from './RecruitRecordStep.vue'
import { avatarUrl } from './format'

const props = defineProps({
  visits: { type: Array, required: true },
  events: { type: Array, required: true },
  filter: String
})
const single = defineModel('single', { type: Boolean })
const main = ref(null)
const visitKey = ref(props.visits[0]?.key)
const slot = ref(1)
const pages = computed(() => recordPages(props.visits, single.value))
const broken = ref(new Set())
const lastFaces = computed(() => {
  const latest = {}
  for (const r of props.events) {
    if (r.kind === 'result_observed' && !latest[r.slot]) latest[r.slot] = r.payload?.name
  }
  return latest
})
const selected = computed(() => (single.value ? slot.value : visitKey.value))
let paging,
  active = false

// 轮询读到同一批记录时保留当前滚动位置和回放进度。
const pageIds = computed(() =>
  JSON.stringify(props.visits.map((v) => [v.key, ...v.entries.map((e) => e.row.id)]))
)
function detach() {
  paging?.destroy()
  paging = null
}
function bind(keepPosition = false) {
  if (!active || !main.value || !pages.value.length) return
  const position = keepPosition && paging?.position()
  detach()
  paging = attachPages(
    main.value,
    pages.value,
    selected.value,
    (key) => {
      if (single.value) slot.value = key
      else visitKey.value = key
    },
    position
  )
}
function activate() {
  if (active) return
  active = true
  bind()
}
function deactivate() {
  active = false
  detach()
}
onMounted(activate)
onActivated(activate)
onDeactivated(deactivate)
onBeforeUnmount(deactivate)
watch(
  [single, () => props.filter, pageIds],
  ([bySlot, filter], [wasSlot, previous]) => {
    if (!active) return
    const changed = bySlot !== wasSlot || previous !== filter
    bind(!changed)
    if (changed) enterHistory(main.value, bySlot === wasSlot ? 0 : bySlot ? 1 : -1)
  },
  { flush: 'post' }
)
watch(
  single,
  (bySlot) => {
    if (!bySlot) return
    const visit = props.visits.find((v) => v.key === visitKey.value)
    if (visit && !visit.branches.has(slot.value)) slot.value = visit.branches.keys().next().value
  },
  { flush: 'sync' }
)

async function cross(key, event) {
  if (single.value) visitKey.value = key
  else slot.value = key
  single.value = !single.value
  if (event.detail) return
  await nextTick()
  const target = [
    ...main.value.querySelectorAll('button[data-page-index][aria-pressed="true"]')
  ].find((b) => b.getClientRects().length)
  target?.focus({ preventScroll: true })
}
</script>

<template>
  <div ref="main" class="rh-main" :class="{ single }">
    <template v-if="!single">
      <aside aria-label="记录时间">
        <template v-for="(visit, i) in visits" :key="visit.key">
          <div v-if="!i || visits[i - 1].date !== visit.date" class="rh-date">{{ visit.day }}</div>
          <button
            type="button"
            class="rh-visit"
            :data-page-index="i"
            :aria-pressed="selected === visit.key"
            @click="paging.go(i)"
          >
            <span
              ><b>{{ visit.time }}</b
              ><span class="rh-faces">
                <template v-for="e in visit.faces" :key="e.row.id">
                  <img
                    v-if="!broken.has(e.opName)"
                    :src="avatarUrl(e.opName)"
                    alt=""
                    loading="lazy"
                    @error="broken.add(e.opName)"
                  />
                </template> </span
            ></span>
            <small>{{ visit.summary }}</small>
          </button>
        </template>
        <slot name="earlier" />
      </aside>
      <div class="rh-strip">
        <button
          v-for="(visit, i) in visits"
          :key="visit.key"
          :data-page-index="i"
          :aria-pressed="selected === visit.key"
          type="button"
          @click="paging.go(i)"
        >
          <small>{{ visit.short }}</small>{{ visit.time }}
        </button>
        <slot name="earlier" :compact="true" />
      </div>
    </template>
    <div v-else class="rh-agents">
      <button
        type="button"
        v-for="(page, i) in pages"
        :key="page.key"
        :data-page-index="i"
        :aria-pressed="selected === page.key"
        @click="paging.go(i)"
      >
        <b aria-hidden="true">{{ page.key }}</b><span>{{ page.label }}</span>
        <img
          v-if="lastFaces[page.key] && !broken.has(lastFaces[page.key])"
          :src="avatarUrl(lastFaces[page.key])"
          alt=""
          @error="broken.add(lastFaces[page.key])"
        />
      </button>
    </div>
    <div class="rh-deck">
      <div class="rh-scroll">
        <article
          v-for="page in pages"
          :key="page.key"
          :aria-label="page.label"
          :inert="selected !== page.key"
          :data-active="selected === page.key ? '' : undefined"
        >
          <div v-if="page.groups.length" :class="single ? 'rh-date' : 'rh-label'">
            <template v-if="single">{{ page.groups[0].day }}</template>
            <template v-else
              ><h3>{{ page.heading }}</h3>
              <span>{{ page.groups.length }} 个公招位</span></template
            >
            <button type="button" class="rh-replay" aria-label="回放 Mower 的操作">
              <svg
                viewBox="0 0 20 20"
                fill="none"
                stroke="currentColor"
                stroke-width="1.8"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="M3 3v5h5M3 8a7 7 0 1 1 .7 6" />
              </svg>
              <span>回放</span>
            </button>
          </div>
          <p v-else class="rh-empty">这段时间没有符合条件的记录</p>
          <template v-for="(group, j) in page.groups" :key="group.key">
            <div v-if="single && j && group.day" class="rh-date">{{ group.day }}</div>
            <section class="rh-group">
              <button
                type="button"
                class="rh-origin"
                :aria-label="
                  single
                    ? '查看 ' + group.time + ' 的全部记录'
                    : '查看 ' + group.key + ' 号位的历史'
                "
                @click="cross(group.key, $event)"
              >
                <b>{{ single ? group.time : group.key }}</b><template v-if="!single">
                  号位</template
                >
              </button>
              <ol>
                <RecruitRecordStep
                  v-for="entry in group.entries"
                  :key="entry.row.id"
                  :entry="entry"
                  :broken="broken.has(entry.opName)"
                  @missing="broken.add($event)"
                />
              </ol>
            </section>
          </template>
          <slot v-if="single" name="earlier" />
        </article>
      </div>
      <div v-if="!single && pages.length > 1" class="rh-rail">
        <button
          v-for="(page, i) in pages"
          :key="page.key"
          type="button"
          :aria-label="'转到 ' + page.label"
          :hidden="i >= 5"
          @click="paging.go(i)"
        >
          <span>{{ page.label }}</span>
        </button>
      </div>
      <span class="rh-live" aria-live="polite"></span>
    </div>
  </div>
</template>
