<script setup>
defineProps({
  // 相邻的同级读数，共用筛选范围。value 保留调用方的单位换算和精度。
  items: { type: Array, required: true },
  compact: Boolean,
  placeholder: Boolean
})
</script>

<template>
  <div class="metric-summary" :class="{ 'metric-summary--compact': compact }">
    <dl :style="{ '--count': items.length }">
      <div v-for="item in items" :key="item.label">
        <dt>{{ item.label }}</dt>
        <dd
          :class="{
            'is-highlighted': item.highlight,
            'is-up': item.change > 0,
            'is-down': item.change < 0
          }"
        >
          <span
            v-if="placeholder"
            class="skeleton-bone skeleton-text"
            style="--skeleton-w: 1.6em"
          />
          <template v-else>{{ item.value ?? '—' }}</template>
          <small v-if="item.unit">{{ item.unit }}</small>
        </dd>
        <dd v-if="'note' in item" class="metric-summary__note">
          <span
            v-if="placeholder && !item.note"
            class="skeleton-bone skeleton-text"
            style="--skeleton-w: 6em"
          />
          <template v-else>{{ item.note }}</template>
        </dd>
      </div>
    </dl>
  </div>
</template>

<style scoped>
.metric-summary {
  container: metrics / inline-size;
  min-width: 0;
}
.metric-summary dl {
  display: grid;
  grid-template-columns: repeat(var(--count), minmax(0, 1fr));
  gap: var(--spacing-lg);
  margin: 0;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.metric-summary dl > div {
  min-width: 0;
  padding: 15px 18px;
  border: 1px solid var(--mower-divider);
  border-radius: calc(10px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-surface);
}
.metric-summary dt,
.metric-summary__note,
.metric-summary small {
  color: var(--mower-supporting-ink);
  font-size: var(--caption-size);
  font-weight: 400;
}
.metric-summary dt {
  font-size: 13px;
}
.metric-summary dd {
  margin: var(--spacing-xs) 0 0;
}
.metric-summary dd:first-of-type {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0 var(--spacing-sm);
  font-size: var(--metric-value-size);
  line-height: 1.3;
  font-weight: 600;
}
.metric-summary dd.is-highlighted {
  color: var(--mower-primary-ink);
}
.metric-summary dd.is-up {
  color: var(--mower-success-ink);
}
.metric-summary dd.is-down {
  color: var(--mower-error-ink);
}
.metric-summary--compact dl {
  gap: var(--spacing-sm);
}
.metric-summary--compact dl > div {
  padding: 9px 10px;
  background: var(--mower-control-surface);
}
.metric-summary--compact dt {
  font-size: var(--caption-size);
}
.metric-summary--compact dd:first-of-type {
  font-size: clamp(14px, 4cqi, 18px);
}
@container metrics (max-width: 700px) {
  .metric-summary:not(.metric-summary--compact) dl {
    grid-template-columns: repeat(min(2, var(--count)), minmax(0, 1fr));
  }
}
@container metrics (max-width: 440px) {
  .metric-summary dl {
    gap: 8px;
  }
  .metric-summary dl > div {
    padding: 10px 12px;
  }
  .metric-summary--compact dl > div {
    padding: 8px 6px;
  }
  .metric-summary:not(.metric-summary--compact) dd:first-of-type {
    font-size: 22px;
  }
}
@container metrics (max-width: 300px) {
  .metric-summary dd.is-up {
    color: var(--mower-success-ink);
  }
  .metric-summary dd.is-down {
    color: var(--mower-error-ink);
  }
  .metric-summary--compact dl {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .metric-summary:not(.metric-summary--compact) dl {
    grid-template-columns: 1fr;
  }
}
</style>
