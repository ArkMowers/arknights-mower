<script setup>
import RecruitStars from './RecruitStars.vue'
import RecruitTags from './RecruitTags.vue'
import { ref } from 'vue'
import { avatarUrl, shortTime, starColor } from './format'

defineProps({ items: { type: Array, required: true } })
defineEmits(['simulate-tags'])
const sources = { first_seen: '首次记录', after_refresh: '刷新后', after_collection: '收取后' }
const broken = ref(new Set())
</script>

<template>
  <ol class="rc-surface rc-rows">
    <li
      v-for="(item, index) in items"
      :key="item.tag_group_id ?? item.key ?? index"
      class="rc-row history"
    >
      <span class="rc-note">{{ shortTime(item.occurred_at ?? item.observed_at) }} </span>
      <strong v-if="item.slot">{{ item.slot }} 号位</strong>
      <span v-if="item.result?.name" class="history__op">
        <span v-if="!broken.has(item.result.name)" class="rc-avatar rc-avatar--sm">
          <img
            :src="avatarUrl(item.result.name)"
            alt=""
            loading="lazy"
            @error="broken.add(item.result.name)"
          />
        </span>
        <strong :style="{ color: starColor(item.result.stars) }"
          >{{ item.result.name }} <RecruitStars v-if="item.result.stars" :stars="item.result.stars"
        /></strong>
      </span>
      <span v-else-if="sources[item.source]" class="rc-note">{{ sources[item.source] }}</span>
      <span v-else-if="!item.source" class="rc-note">未找到对应的招募结果</span>
      <button
        v-if="item.tags?.length"
        type="button"
        class="rc-link"
        @click="$emit('simulate-tags', item.tags)"
      >
        计算标签组合
      </button>
      <RecruitTags
        v-if="item.tags?.length || item.selected_tags?.length"
        :tags="item.tags?.length ? item.tags : item.selected_tags"
        :selected="item.selected_tags"
      />
    </li>
  </ol>
</template>

<style scoped>
.history {
  flex-wrap: wrap;
  padding-block: 14px;
  gap: 10px 16px;
}
.history__op {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.history__op strong {
  display: grid;
  --star-size: 15px;
}
.history .rc-chips {
  order: 1;
}
.history .rc-link {
  order: 2;
}
.history .rc-link {
  margin-left: auto;
}
@container recruit-page (max-width: 510px) {
  .history {
    gap: 8px;
  }
  .history .rc-note:first-child {
    width: 100%;
  }
}
</style>
