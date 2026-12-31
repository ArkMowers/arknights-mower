<script setup>
import RecruitStars from './RecruitStars.vue'
import { avatarUrl, itemIconUrl } from './format'

defineProps({ entry: { type: Object, required: true }, broken: Boolean })
defineEmits(['missing'])
const icons = {
  start: 'url("' + itemIconUrl('招聘许可') + '")',
  rush: 'url("' + itemIconUrl('加急许可') + '")'
}
</script>
<template>
  <li class="rh-step" :class="{ earned: entry.opName }" :data-action="entry.icon">
    <i aria-hidden="true"></i>
    <time>{{ entry.time }}</time>
    <div class="rh-content">
      <div
        v-if="entry.opName"
        class="rh-result"
        :data-grade="entry.stars"
        :aria-label="entry.title"
      >
        <img
          v-if="!broken"
          :src="avatarUrl(entry.opName)"
          alt=""
          loading="lazy"
          @error="$emit('missing', entry.opName)"
        />
        <b v-else class="rh-fallback">{{ entry.opName.slice(0, 1) }}</b>
        <span>{{ entry.row.kind === 'result_reobserved' ? '再次识别到' : '获得' }}</span>
        <b>{{ entry.opName }}</b>
        <RecruitStars v-if="entry.stars" class="stars" :stars="entry.stars" />
      </div>
      <strong
        v-else-if="entry.showTitle"
        :class="{ 'rh-action': entry.icon }"
        :data-icon="entry.icon"
        :style="entry.icon ? { '--icon': icons[entry.icon] } : undefined"
        :data-tip="entry.icon === 'start' && entry.tags.length ? entry.detail : undefined"
      >
        {{ entry.title }}
        <template v-if="entry.repeat > 1 && entry.row.kind === 'slot_observed'">
          ×{{ entry.repeat }}</template
        >
      </strong>
      <div v-if="entry.discovery" class="rh-discovery">
        <strong :data-rank="entry.discovery.grade">{{ entry.discovery.title }}</strong>
        <div class="rh-chips">
          <span
            v-for="m in entry.discovery.examples"
            :key="m.tip"
            class="rh-match"
            :data-rank="entry.discovery.grade"
            :data-tip="m.tip"
            :aria-label="m.tip"
          >
            <em v-for="tag in m.tags" :key="tag">{{ tag }}</em>
          </span>
        </div>
        <div class="rh-chips rh-other" role="group" aria-label="本次识别的全部标签">
          <span
            v-for="(tag, i) in entry.tags"
            :key="i"
            :data-rank="entry.discovery.solo.get(tag)"
            >{{ tag }}</span
          >
        </div>
      </div>
      <div v-else-if="entry.tags.length" class="rh-chips">
        <span v-for="(tag, i) in entry.tags" :key="i">{{ tag }}</span>
      </div>
      <span v-if="entry.detail && !(entry.icon === 'start' && entry.tags.length)" class="rh-note">
        <RecruitStars v-if="!entry.opName && entry.stars" class="stars" :stars="entry.stars" />{{
          entry.detail
        }}
      </span>
      <span
        v-if="entry.unmatchedResult"
        class="rh-note warning"
        data-tip="已记录获得的干员，无法确认对应的开始招募记录和所选标签。"
        >未关联到开始记录</span
      >
      <span
        v-if="entry.repeat > 1 && entry.row.kind === 'tags_observed'"
        class="rh-note"
        data-tip="显示这组标签最近一次识别的时间。切到「全部」可查看每次识别。"
        >共识别 {{ entry.repeat }} 次</span
      >
    </div>
  </li>
</template>
