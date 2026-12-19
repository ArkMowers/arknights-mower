<script setup>
import { computed } from 'vue'
import { storeToRefs } from 'pinia'
import SKLand from '@/components/SKLand.vue'
import { useConfigStore } from '@/stores/config'
import DailyIntervalField from '../kit/DailyIntervalField.vue'
import TaskField from '../kit/TaskField.vue'
import TaskFields from '../kit/TaskFields.vue'

// 仓库物品混合读取：只读取第一个森空岛账号所选区服的数据。账号列表与设置中的是同一组，
// 在这里直接添加账号或调整顺序。
const { skland_info } = storeToRefs(useConfigStore())
const first = computed(() => skland_info.value?.[0] ?? null)
const serverOptions = [
  { value: 'official', label: '官服' },
  { value: 'bilibili', label: 'B服' }
]
const server = computed({
  get: () => (first.value?.cultivate_select === false ? 'bilibili' : 'official'),
  set: (value) => {
    if (first.value) first.value.cultivate_select = value === 'official'
  }
})
</script>

<template>
  <div class="depot-task">
    <TaskFields>
      <TaskField
        label="读取账号"
        help="只读取第一个森空岛账号；在下方的账号列表中调整顺序可以换用其他账号。"
      >
        <span v-if="first" class="depot-account">{{ first.account }}</span>
        <span v-else class="depot-account depot-account--missing">在下方添加森空岛账号</span>
      </TaskField>
      <TaskField v-if="first" label="区服" hint="也用于读取理智">
        <n-radio-group
          v-model:value="server"
          class="task-choices"
          name="depot-server"
          aria-label="仓库读取区服"
        >
          <n-radio v-for="option in serverOptions" :key="option.value" :value="option.value">
            {{ option.label }}
          </n-radio>
        </n-radio-group>
      </TaskField>
      <DailyIntervalField />
    </TaskFields>
    <SKLand />
  </div>
</template>

<style scoped>
.depot-task {
  display: grid;
  gap: 16px;
  min-width: 0;
}

.depot-account--missing {
  color: var(--mower-text-muted);
}

.depot-account {
  min-height: 34px;
  line-height: 34px;
  font-variant-numeric: tabular-nums;
}
</style>
