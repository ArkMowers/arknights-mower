<script setup>
import { countText, rateText } from './format'
defineProps({
  selected: { type: String, required: true },
  stats: { type: Object, required: true }
})
defineEmits(['open'])
</script>
<template>
  <section class="review" aria-labelledby="review-title">
    <header class="rc-panel-head">
      <h2 id="review-title">标签与招募结果</h2>
      <div role="group" class="rc-switch" aria-label="标签与招募结果">
        <button
          type="button"
          :aria-pressed="selected === 'quality'"
          @click="$emit('open', 'quality')"
        >
          保底组合
        </button>
        <button type="button" :aria-pressed="selected === 'drops'" @click="$emit('open', 'drops')">
          疑似掉标签 {{ rateText(stats.outcomes.suspected_drop_rate) }}
        </button>
      </div>
    </header>
    <div class="review__facts" v-if="selected === 'quality'">
      <span
        >已开始招募 <b>{{ countText(stats.opportunities.started_groups) }}</b> 组，其中
        <b>{{ countText(stats.opportunities.result_groups) }}</b> 组已有结果</span
      >
      <span
        >待手动选择 <b>{{ countText(stats.opportunities.manual_retained_groups) }}</b> 组</span
      >
      <span
        >未确认 <b>{{ countText(stats.opportunities.unknown_groups) }}</b> 组</span
      >
    </div>
    <div class="review__facts" v-else-if="stats.outcomes.drop_eligible_results">
      <span
        >与所选标签相符
        <b>{{
          countText(stats.outcomes.drop_eligible_results - stats.outcomes.suspected_drop_results)
        }}</b>
        条</span
      >
      <span
        >不符 <b>{{ countText(stats.outcomes.suspected_drop_results) }}</b> 条</span
      >
    </div>
  </section>
</template>
<style scoped>
.rc-panel-head {
  justify-content: space-between;
}
.review__facts {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 24px;
  color: var(--rc-muted);
  padding: 0 var(--rc-panel-pad);
}
.review__facts b {
  color: var(--rc-ink);
}
</style>
