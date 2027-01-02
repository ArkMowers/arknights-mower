<script setup>
import RecruitPotential from './RecruitPotential.vue'
import { computed, ref } from 'vue'
import { RECRUIT_POOL } from './calculator'
import { avatarUrl } from './format'
import RecruitSlotBoard from './RecruitSlotBoard.vue'

const props = defineProps({
  overview: { type: Object, default: () => ({ slots: [] }) },
  stats: { type: Object, default: () => ({}) },
  manual: { type: Object, default: () => ({ items: [] }) },
  robotsOnly: Boolean,
  overviewLoading: { type: Boolean, default: false }
})

const emit = defineEmits(['switch-view', 'open-pending', 'open-calculator'])

const brokenImages = ref(new Set())

const manualItems = computed(() => (Array.isArray(props.manual?.items) ? props.manual.items : []))
const poolRoster = computed(() => props.overview?.base?.pool_roster || {})

const robotRoster = computed(() => {
  const current = props.stats?.current_potential
  if (current?.available && Array.isArray(current.robots) && current.robots.length) {
    return current.robots.slice(0, 8).map((r) => ({
      charId: r.char_id || r.name,
      name: r.name,
      owned: r.owned,
      potential: Number.isInteger(r.potential) ? r.potential : null
    }))
  }
  const robotsFromPool = RECRUIT_POOL.filter((op) => op.tags.includes('支援机械'))
  return robotsFromPool.map((op) => {
    const rosterEntry = poolRoster.value?.[op.charId]
    return {
      charId: op.charId,
      name: op.name,
      owned: typeof rosterEntry?.owned === 'boolean' ? rosterEntry.owned : null,
      potential: Number.isInteger(rosterEntry?.potential) ? rosterEntry.potential : null
    }
  })
})

const robotSummaryText = computed(() => {
  const known = robotRoster.value.filter((r) => typeof r.owned === 'boolean')
  if (!known.length) return '同步森空岛干员数据后可查看潜能'
  const owned = known.filter((r) => r.owned).length
  const full = known.filter((r) => r.potential === 6).length
  return `已持有 ${owned}/${robotRoster.value.length}，${full} 位满潜`
})

function imageBroken(key) {
  return brokenImages.value.has(key)
}

function markBroken(key) {
  if (!key || brokenImages.value.has(key)) return
  brokenImages.value = new Set([...brokenImages.value, key])
}

function initialOf(name) {
  return typeof name === 'string' && name ? name.slice(0, 1).toUpperCase() : '?'
}
</script>

<template>
  <div class="ov">
    <section v-if="!robotsOnly" class="rc-group ov__slots" aria-labelledby="recruit-slots-heading">
      <header class="rc-group__head">
        <h2 id="recruit-slots-heading" class="rc-group__title">公招位</h2>
        <div class="rc-group__tools">
          <button
            type="button"
            class="rc-link"
            data-tip="查看所有时段和公招位的记录"
            @click="emit('switch-view', 'records')"
          >
            招募记录
          </button>
        </div>
      </header>
      <div v-if="overviewLoading" class="ov__loading" role="status" aria-label="正在读取公招位状态">
        <div v-for="slot in 4" :key="slot" class="rc-skeleton" />
      </div>
      <RecruitSlotBoard
        v-else
        :slots="overview?.slots || []"
        :manual-items="manualItems"
        :pool-roster="poolRoster"
        @open-pending="emit('open-pending', $event)"
        @simulate-tags="emit('open-calculator', $event.tags)"
      />
    </section>

    <section class="rc-group" aria-labelledby="recruit-robots-heading">
      <header class="rc-group__head">
        <h2 id="recruit-robots-heading" class="rc-group__title">支援机械潜能</h2>
        <span class="rc-group__meta">{{ robotSummaryText }}</span>
      </header>
      <ul class="rc-surface rc-cells robots">
        <li
          v-for="robot in robotRoster"
          :key="robot.charId"
          :class="{ 'is-unowned': robot.owned === false }"
        >
          <span class="rc-portrait"
            ><span class="rc-avatar rc-art">
              <img
                v-if="!imageBroken('robot:' + robot.name)"
                :src="avatarUrl(robot.name)"
                alt=""
                loading="lazy"
                @error="markBroken('robot:' + robot.name)"
              />
              <span v-else>{{ initialOf(robot.name) }}</span>
            </span>
            <RecruitPotential
              v-if="robot.owned === false || robot.potential"
              :level="robot.potential"
              :unowned="robot.owned === false"
            />
          </span>
          <span class="robots__name"
            >{{ robot.name
            }}<span v-if="robot.owned !== false && !robot.potential" class="rc-note"
              >待同步</span
            ></span
          >
        </li>
      </ul>
    </section>
  </div>
</template>

<style scoped>
.ov {
  display: grid;
  gap: var(--rc-gap);
  min-width: 0;
}
.ov__loading {
  display: grid;
  gap: 14px;
  padding: var(--rc-pad);
}

.ov__loading .rc-skeleton {
  height: 56px;
}

.robots {
  --art-size: clamp(42px, 6cqi, 68px);
  gap: 16px;
  padding: 16px var(--rc-pad) var(--rc-pad);
}
.robots li {
  display: flex;
  align-items: center;
  gap: 14px;
  box-shadow: none;
  padding: 0;
}
.robots .rc-portrait {
  --potential-size: calc(var(--art-size) * 0.44);
}
.robots li.is-unowned .rc-avatar {
  opacity: 0.6;
}
.robots__name {
  min-width: 0;
  overflow-wrap: anywhere;
  font-weight: 600;
}
.robots__name .rc-note {
  display: block;
}
@container recruit-page (max-width:720px) {
  .robots {
    --rc-cols: 2;
  }
}
@container recruit-page (max-width:380px) {
  .robots li {
    flex-direction: column;
    gap: 6px;
  }
  .robots__name {
    font-size: 13px;
  }
}
</style>
