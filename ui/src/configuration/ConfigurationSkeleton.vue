<script setup>
import LoadingSkeleton from '@/components/LoadingSkeleton.vue'

// 任务配置或设置的页面模块加载期间的骨架：左边是一项的标题和两组参数，右边是搜索框和按分组
// 排列的导航行，与加载后的页面同一个版面；内容区较窄时只画左边。
defineProps({ label: { type: String, required: true } })

const groupRows = ['6em', '5em', '7em']
const navGroups = [4, 5, 3]
</script>

<template>
  <LoadingSkeleton class="configuration-skeleton" :label="label">
    <div class="configuration-skeleton-main">
      <div class="configuration-skeleton-head">
        <span class="skeleton-bone configuration-skeleton-icon" />
        <span class="configuration-skeleton-titles">
          <span class="skeleton-bone skeleton-line configuration-skeleton-title" />
          <span class="skeleton-bone skeleton-line" style="--skeleton-w: 14em" />
        </span>
      </div>
      <div v-for="group in 2" :key="group" class="configuration-skeleton-group">
        <span class="skeleton-bone skeleton-line" style="--skeleton-w: 4.5em" />
        <div class="skeleton-card configuration-skeleton-card">
          <div v-for="name in groupRows" :key="name" class="configuration-skeleton-row">
            <span class="skeleton-bone skeleton-line" :style="{ '--skeleton-w': name }" />
            <span class="skeleton-bone configuration-skeleton-control" />
          </div>
        </div>
      </div>
    </div>
    <div class="configuration-skeleton-aside">
      <span class="skeleton-bone configuration-skeleton-search" />
      <div v-for="(rows, group) in navGroups" :key="group" class="configuration-skeleton-nav">
        <span class="skeleton-bone skeleton-line" style="--skeleton-w: 4em" />
        <div v-for="row in rows" :key="row" class="configuration-skeleton-nav-row">
          <span class="skeleton-bone configuration-skeleton-nav-icon" />
          <span class="configuration-skeleton-nav-text">
            <span class="skeleton-bone skeleton-line" style="--skeleton-w: 5em" />
            <span class="skeleton-bone skeleton-line" style="--skeleton-w: 8.5em" />
          </span>
        </div>
      </div>
    </div>
  </LoadingSkeleton>
</template>

<style scoped>
/* 与页面相同：占满内容区，左边内容居中，右边导航贴边。 */
.configuration-skeleton {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 264px;
  flex: 1 1 0;
  align-self: stretch;
  width: 100%;
  min-height: 0;
  overflow: hidden;
}

.configuration-skeleton-main {
  display: grid;
  align-content: start;
  gap: 24px;
  box-sizing: border-box;
  width: 100%;
  max-width: calc(900px + 64px);
  margin: 0 auto;
  padding: 22px 32px;
}

.configuration-skeleton-head {
  display: flex;
  align-items: center;
  gap: 12px;
}

.configuration-skeleton-icon {
  width: 44px;
  height: 44px;
  border-radius: calc(12px * var(--mower-corner-scale, 1));
}

.configuration-skeleton-titles {
  display: grid;
  gap: 9px;
}

.configuration-skeleton-title {
  --skeleton-w: 7em;
  height: 16px;
}

.configuration-skeleton-group {
  display: grid;
  gap: 10px;
}

.configuration-skeleton-card {
  gap: 0;
  padding: 0;
}

.configuration-skeleton-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
  min-height: 52px;
  padding: 10px 18px;
}

.configuration-skeleton-row + .configuration-skeleton-row {
  border-top: 1px solid color-mix(in srgb, var(--mower-text, #333639) 8%, transparent);
}

.configuration-skeleton-control {
  width: 9rem;
  height: 28px;
  border-radius: calc(8px * var(--mower-corner-scale, 1));
}

.configuration-skeleton-aside {
  display: grid;
  align-content: start;
  gap: 16px;
  padding: 14px 12px 16px 16px;
  border-left: 1px solid color-mix(in srgb, var(--mower-text, #333639) 10%, transparent);
}

.configuration-skeleton-search {
  height: 34px;
  border-radius: calc(8px * var(--mower-corner-scale, 1));
}

.configuration-skeleton-nav {
  display: grid;
  gap: 12px;
  padding-left: 6px;
}

.configuration-skeleton-nav-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.configuration-skeleton-nav-icon {
  width: 18px;
  height: 18px;
  border-radius: 5px;
}

.configuration-skeleton-nav-text {
  display: grid;
  gap: 6px;
}

@container main-content (max-width: 760px) {
  .configuration-skeleton {
    grid-template-columns: minmax(0, 1fr);
  }

  .configuration-skeleton-aside {
    display: none;
  }

  .configuration-skeleton-main {
    padding: 16px 14px;
  }
}
</style>
