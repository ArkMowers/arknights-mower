<script setup>
import { computed, ref } from 'vue'
import moodIcon from '../assets/recruitment/mood.png'
import OfficeAvatar from './OfficeAvatar.vue'
import RecruitOfficeMetric from './RecruitOfficeMetric.vue'
import { efficiencyFacts, officeMetrics, officePages } from './officeDetails'
import { useOfficePager } from './useOfficePager'
import './officeDetails.css'

const props = defineProps({ state: { type: Object, required: true } })
const metrics = computed(() => officeMetrics(props.state))
const pages = computed(() => officePages(metrics.value))
const facts = computed(() => efficiencyFacts(props.state))
const root = ref(null)
const {
  opened,
  visible,
  position,
  current,
  selected,
  railPosition,
  near,
  moving,
  peek,
  open,
  close,
  jump,
  keydown,
  wheel,
  down,
  move,
  release,
  touchMove,
  suppressClick,
  resumeHover
} = useOfficePager(root, pages)
defineExpose({
  toggleEfficiency: (source) => open(0, source),
  efficiencyOpen: computed(() => opened.value && selected.value?.index === 0)
})
const duration = computed(() => Math.round(props.state.cycleSeconds / 60))
const savedTime = computed(() => {
  const minutes = 12 * 60 - duration.value
  const hours = Math.floor(minutes / 60)
  return [hours && hours + ' 小时', minutes % 60 && (minutes % 60) + ' 分']
    .filter(Boolean)
    .join(' ')
})
function headingStyle(i) {
  const delta = Math.min(1, Math.max(-1, i - position.value))
  return {
    transform: 'translate3d(0,' + delta * 38 + 'px,0)',
    opacity: Math.max(0, 1 - Math.abs(delta) * 1.3)
  }
}
function metricDescription(metric) {
  if (metric.key === 'speed')
    return [
      props.state.cycleText,
      ...metric.people.map((op) =>
        [
          op.name,
          op.progression,
          op.mood.text,
          op.rateLabel,
          op.skillName,
          op.skills?.map((s) => s.name).join('、'),
          op.detail,
          op.remainingText
        ]
          .filter(Boolean)
          .join('，')
      )
    ].join('。')
  if (metric.key === 'rest' || metric.key === 'idle')
    return metric.people
      .map((op) => [op.name, op.roleLabel, op.roomLabel, '心情 ' + op.mood.text].join('，'))
      .join('。')
  return props.state.synergyOperators
    .filter((op) => op.kind === 'mood')
    .map((op) => [op.name, op.skillName, op.detail].join('，'))
    .join('。')
}
</script>
<template>
  <div ref="root" class="office-details" @keydown="keydown">
    <div class="oi-list" :inert="opened" @pointermove="resumeHover" @pointerleave="resumeHover">
      <button
        type="button"
        class="oi-line"
        v-for="(metric, i) in metrics"
        :key="metric.key"
        :aria-description="metricDescription(metric)"
        :aria-controls="visible ? 'recruit-office-details' : undefined"
        :aria-expanded="opened && selected?.index === i"
        @click="open(i, $event.currentTarget)"
      >
        <RecruitOfficeMetric :metric="metric" />
      </button>
    </div>
    <div class="oc-clip" v-if="visible && selected">
      <div
        id="recruit-office-details"
        class="oi-inside"
        role="region"
        aria-label="办公室明细"
        :inert="!opened"
        data-native-wheel
        @wheel="wheel"
        @pointerdown="down"
        @pointermove="move"
        @pointerup="release"
        @pointercancel="release"
        @pointerleave="near = false"
        @touchmove="touchMove"
        @click.capture="suppressClick"
      >
        <button
          class="oi-inside-head"
          type="button"
          aria-label="返回人力办公室概览"
          @click="close()"
        >
          <span class="oc-handle" aria-hidden="true"></span>
          <span class="oc-caption" aria-hidden="true">
            <span
              class="oc-meta"
              v-for="(page, i) in pages"
              :key="page.key"
              :style="headingStyle(i)"
            >
              <RecruitOfficeMetric :metric="page.metric" />
            </span>
          </span>
        </button>
        <div class="oi-pages">
          <div
            class="office-strip"
            :style="{ transform: 'translate3d(0,' + -100 * position + '%,0)' }"
          >
            <section
              class="oi-page"
              v-for="(page, i) in pages"
              :key="page.key"
              :class="'oi-' + page.metric.key"
              :aria-hidden="current !== i"
              :aria-label="page.metric.label"
              :style="{ opacity: 1 - Math.min(1, Math.abs(i - position)) * 0.63 }"
            >
              <template v-if="page.metric.key === 'speed'">
                <template v-if="state.officeOccupied">
                  <div class="oi-summary">
                    <div>
                      <strong>
                        <span class="oc-prefix">联络</span>用时
                        <b>{{ Math.floor(duration / 60) }}</b> 小时
                        <span v-if="duration % 60"
                          ><b>{{ duration % 60 }}</b> 分</span
                        >
                      </strong>
                      <small v-if="savedTime"
                        ><span class="oc-prefix">每次</span>节省 {{ savedTime }}</small
                      >
                    </div>
                  </div>
                  <div class="oi-details">
                    <div class="oi-fact" v-for="(fact, j) in facts" :key="fact.label">
                      <i v-if="j === 0" class="oi-refresh" aria-hidden="true"></i>
                      <img
                        v-else-if="fact.icon"
                        :key="fact.icon"
                        :src="fact.icon"
                        alt=""
                        class="oi-mainpic"
                        draggable="false"
                        @error="$event.target.style.visibility = 'hidden'"
                      />
                      <span v-else class="oi-mainpic"></span>
                      <strong>{{ fact.label }}</strong>
                      <b>{{ j ? '+' : '' }}{{ fact.value }}%</b>
                    </div>
                  </div>
                </template>
                <div v-else class="office-empty">人力办公室无人进驻，暂停联络</div>
              </template>
              <div
                class="oi-resting"
                v-else-if="page.metric.key === 'rest' || page.metric.key === 'idle'"
              >
                <div class="oi-person" v-for="person in page.people" :key="person.key">
                  <OfficeAvatar class="oi-mainpic" :person="person" />
                  <div class="oi-rest-info">
                    <div class="oi-pair">
                      <strong>{{ person.name }}</strong>
                      <span class="oi-morale"
                        ><img :src="moodIcon" alt="心情" /><b>{{
                          person.mood.known ? person.mood.value.toFixed(1) : '—'
                        }}</b
                        >/ 24</span
                      >
                    </div>
                    <div class="oi-pair oi-assignment">
                      <span>{{ person.roomLabel }}</span><span>{{
                        person.roleLabel.replace(/(主力|替班)干员$/, '$1')
                      }}</span>
                    </div>
                    <div class="oi-gauge" v-if="person.mood.known">
                      <i
                        :class="{ recovering: current === i && page.metric.key === 'rest' }"
                        :style="{ width: (person.mood.value / 24) * 100 + '%' }"
                      ></i>
                    </div>
                  </div>
                </div>
              </div>
              <div class="oi-sources" v-else>
                <div v-if="page.metric.helper" class="oi-credit">
                  <OfficeAvatar class="oi-mainpic" :person="page.metric.helper" />
                  <div>
                    <div class="oi-owner">
                      <strong>{{ page.metric.helper.name }}</strong>
                    </div>
                    <span class="oi-skill"
                      ><img
                        v-if="page.metric.helper.skillIcon"
                        :key="page.metric.helper.skillIcon"
                        :src="page.metric.helper.skillIcon"
                        alt=""
                        @error="$event.target.hidden = true"
                      />{{ page.metric.helper.skillName }}</span
                    >
                  </div>
                  <strong class="oi-value"
                    >−{{ page.metric.helper.value.toFixed(2) }}<small>/h</small></strong
                  >
                </div>
                <div v-if="state.controlAura.count" class="oi-control">
                  <div class="oi-pair">
                    <div class="oi-owner">
                      <strong>控制中枢</strong
                      ><small>{{ state.controlAura.count }} 人 × 0.05</small>
                    </div>
                    <strong class="oi-value"
                      >−{{ state.controlAura.reductionPerHour.toFixed(2) }}<small>/h</small></strong
                    >
                  </div>
                  <div class="oi-team">
                    <span v-for="op in state.controlAura.operators" :key="op.name"
                      ><OfficeAvatar :person="op" />{{ op.name }}</span
                    >
                  </div>
                </div>
              </div>
            </section>
          </div>
        </div>
        <nav
          v-if="metrics.length > 1"
          aria-label="办公室明细导航"
          class="oc-rail"
          :class="{ 'oc-near': near, 'oc-moving': moving, 'oc-peek': peek }"
          :style="{
            '--indent': railPosition,
            '--count': metrics.length,
            '--mid': (metrics.length - 1) / 2
          }"
          @pointerenter="peek = $event.pointerType === 'mouse'"
          @pointerleave="peek = false"
        >
          <button
            v-for="(metric, i) in metrics"
            :key="metric.key"
            type="button"
            :style="{ '--index': i }"
            :aria-current="selected.index === i ? 'location' : undefined"
            @click="jump($event, i)"
          >
            <span>{{ metric.label }}</span>
          </button>
          <i aria-hidden="true"></i>
        </nav>
        <span class="oc-reader" aria-live="polite"
          >{{ selected.metric.label }} {{ selected.metric.value }}{{ selected.metric.unit }}</span
        >
      </div>
    </div>
  </div>
</template>
