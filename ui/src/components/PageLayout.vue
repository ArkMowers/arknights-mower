<template>
  <div
    class="page"
    :class="{
      'page--fill': fill,
      'page--parent-scroll': parentScroll && !fill,
      'page--spacious': spacious && !fill
    }"
  >
    <div class="page__inner">
      <header v-if="$slots.header && !fill" class="page__header">
        <slot name="header" />
      </header>
      <div class="page__content">
        <slot />
      </div>
    </div>
  </div>
</template>

<script setup>
defineOptions({ name: 'PageLayout' })

defineProps({
  maxWidth: {
    type: String,
    default: 'var(--content-width-default)'
  },
  // 固定工具栏、视图切换和浮层共同跟随外层滚动时，页面随内容增高。
  parentScroll: Boolean,
  // 内容直接排在页面上时，用页边距和组间距代替每组的面板内边距。
  spacious: Boolean,
  // 填满内容区：去掉页头与外层留白，由页面自己管理内部滚动（股票模式等沉浸式页面）。
  fill: {
    type: Boolean,
    default: false
  }
})
</script>

<style scoped>
.page {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  overflow-y: auto;
  overflow-x: hidden;
}

.page--parent-scroll {
  flex: none;
  height: auto;
  min-height: 100%;
  overflow: visible;
}

/* 填满模式：页面铺满内容区且自身不滚动，滚动交给页面内部的面板。 */
.page--fill {
  overflow: hidden;
}

.page--fill .page__inner {
  display: flex;
  flex-direction: column;
  max-width: none;
  height: 100%;
  padding: 0;
}

.page--fill .page__content {
  flex: 1 1 auto;
  gap: 0;
  min-height: 0;
}

.page__inner {
  flex: 1 1 auto;
  width: 100%;
  max-width: v-bind(maxWidth);
  margin: 0 auto;
  padding: var(--page-padding);
  box-sizing: border-box;
}

.page__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--spacing-lg);
  margin-bottom: var(--spacing-lg);
  flex-wrap: wrap;
}

.page__content {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-md);
  min-height: 0;
}

.page--spacious .page__inner {
  padding: clamp(var(--spacing-lg), 2.6vw, var(--spacing-2xl));
}

.page--spacious .page__content {
  gap: clamp(var(--spacing-lg), 2vw, var(--spacing-xl));
}

@media (max-width: 640px) {
  .page__inner {
    padding: var(--page-padding-mobile);
  }

  .page__header {
    margin-bottom: var(--spacing-md);
    gap: var(--spacing-md);
  }

  .page__content {
    gap: var(--spacing-sm);
  }
}
</style>
