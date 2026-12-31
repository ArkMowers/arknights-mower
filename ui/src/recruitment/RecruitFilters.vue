<script setup>
import { NSelect } from 'naive-ui'
defineProps({ range: String, selectedSlot: [String, Number], ranges: Array, options: Array })
defineEmits(['range', 'slot'])
</script>
<template>
  <div
    class="report-filters"
    data-tip="所选时间和公招位适用于下方统计。人力办公室的刷新次数由所有公招位共用。"
  >
    <div class="report-period rc-switch" role="group" aria-label="按时间筛选下方所有统计">
      <button
        v-for="item in ranges"
        :key="item.value"
        type="button"
        :aria-pressed="range === item.value"
        :aria-label="item.label"
        @click="$emit('range', item.value)"
      >
        <template v-if="item.value !== 'all'"
          ><span class="period-prefix">近 </span>{{ item.value }} 天</template
        >
        <template v-else>全部</template>
      </button>
    </div>
    <n-select
      class="report-slot"
      :value="selectedSlot"
      size="small"
      :options="options"
      :consistent-menu-width="false"
      aria-label="按公招位筛选统计"
      @update:value="$emit('slot', $event)"
    />
  </div>
</template>
<style scoped>
.report-filters {
  display: flex;
  align-items: center;
  gap: 10px;
}
.report-slot {
  width: 124px;
}
@container recruit-page (max-width:570px) {
  .report-period {
    flex-wrap: nowrap;
  }
  .report-period button {
    padding-inline: 7px;
    font-size: 12px;
  }
  .report-slot {
    width: 110px;
  }

  .report-filters {
    width: 100%;
    justify-content: space-between;
    gap: 5px;
  }
}
@container recruit-page (max-width:355px) {
  .report-period {
    gap: 1px;
  }
  .report-period button {
    padding-inline: 3px;
  }
  .report-slot {
    width: 104px;
  }
  .period-prefix {
    display: none;
  }
  .report-filters {
    gap: 5px;
  }
}
</style>
