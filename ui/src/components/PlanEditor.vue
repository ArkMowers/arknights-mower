<script setup>
import { tipProps } from '@/utils/hoverTips'
import { publicAsset } from '@/utils/publicAsset'
import PlanFacilityLevels from './PlanFacilityLevels.vue'
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import { useResolvedTheme } from '@/composables/theme'
import { usePlanStore } from '@/stores/plan'
import {
  planBindings,
  addPlanBinding,
  removePlanBinding,
  bindingColorStyle
} from '@/utils/plan_bindings'
import { plan_facility_type_options } from '@/utils/base_facilities'
import { createDragPreview } from '@/utils/dragPreview'
import { ref, computed, h, watch, inject, onBeforeUnmount } from 'vue'
// 排班读到之前（救急排班第一次读取）只画基建平面图的房间框：控制中枢、宿舍和右侧房间照常显示
// 房间名和空的头像格，左侧九个房间的设施名和头像先占位。这时不访问排班数据。
const props = defineProps({ placeholder: Boolean })
const config_store = useConfigStore()
const plan_store = inject('planStore', null) || usePlanStore()
const { operators, group_colors, current_plan, workaholic, sub_plan } = storeToRefs(plan_store)
const { facility_operator_limit } = plan_store
const { theme: themePreference, right_side_room_order } = storeToRefs(config_store)
const theme = useResolvedTheme(themePreference)
const right_room_names = { contact: '办公室', train: '训练室', recycle: '回收站' }
const right_room_drag_type = 'application/x-mower-right-room'

const outer = ref(null)
const dragged_facility = ref('')
const hovered_facility = ref('')
const drag_preview = createDragPreview()

function finish_drag() {
  dragged_facility.value = ''
  hovered_facility.value = ''
  drag_preview.clear()
}

function hover_facility(room, event) {
  const source = dragged_facility.value
  if (!source || source === room || source.startsWith('room_') !== room.startsWith('room_')) return
  event.dataTransfer.dropEffect = 'move'
  hovered_facility.value = room
}

function leave_facility(room, event) {
  if (event.currentTarget.contains(event.relatedTarget)) return
  if (hovered_facility.value === room) hovered_facility.value = ''
}

onBeforeUnmount(finish_drag)

const facility_types = plan_facility_type_options

const facility = inject('facility')
const edit_locked = inject('planEditLocked', ref(false))

const button_type = {
  贸易站: 'info',
  制造站: 'warning',
  发电站: 'primary'
}

const operator_limit = computed(() => {
  if (facility.value.startsWith('room') && current_plan.value[facility.value].name == '发电站') {
    return 1
  }
  return facility_operator_limit[facility.value] || 0
})

function clear() {
  if (edit_locked.value) return
  const room = current_plan.value[facility.value]
  room.name = ''
  room.plans = Array.from({ length: operator_limit.value }, () => ({
    agent: '',
    group: '',
    replacement: []
  }))
}

watch(
  () => [
    facility.value,
    facility.value.startsWith('room') ? current_plan.value[facility.value].name : ''
  ],
  ([room, new_name], [old_room, old_name]) => {
    // Browsing another room must never reflow its operator slots.
    if (edit_locked.value || room !== old_room || !room.startsWith('room')) return
    if (new_name == '发电站') {
      const plans = current_plan.value[facility.value].plans
      while (plans.length > operator_limit.value) {
        plans.pop()
      }
    } else if (old_name == '发电站') {
      const plans = current_plan.value[facility.value].plans
      while (plans.length < operator_limit.value) {
        plans.push({ agent: '', group: '', replacement: [] })
      }
    }
  }
)

const operators_with_none = computed(() => {
  return [{ value: '', label: '（无）' }].concat(operators.value)
})

const operators_with_none_free = computed(() => {
  return [{ value: 'Free', label: 'Free' }].concat(operators_with_none.value)
})

const operators_with_none_current = computed(() => {
  return [{ value: 'Current', label: 'Current' }].concat(operators_with_none.value)
})

const operators_with_none_free_current = computed(() => {
  return [{ value: 'Current', label: 'Current' }].concat(operators_with_none_free.value)
})

function operator_options(facility) {
  if (sub_plan.value == 'main') {
    return facility.startsWith('dorm') ? operators_with_none_free.value : operators_with_none.value
  } else {
    return facility.startsWith('dorm')
      ? operators_with_none_free_current.value
      : operators_with_none_current.value
  }
}

const right_side_facility_name = computed(() => {
  if (facility.value.startsWith('dormitory')) {
    return '宿舍'
  } else if (facility.value == 'central') {
    return '控制中枢'
  } else if (facility.value == 'contact') {
    return '办公室'
  } else if (facility.value == 'meeting') {
    return '会客室'
  } else if (facility.value == 'factory') {
    return '加工站'
  } else if (facility.value == 'train') {
    return '训练室'
  } else if (facility.value == 'recycle') {
    return '回收站'
  } else if (facility.value.startsWith('gaming')) {
    return '活动室'
  } else {
    return '未知'
  }
})

const facility_empty = computed(() => {
  let empty = true
  for (const i of current_plan.value[facility.value].plans) {
    if (i.agent) {
      empty = false
      break
    }
  }
  return empty
})

function drag_facility(room, event) {
  if (edit_locked.value) {
    event.preventDefault()
    return
  }
  drag_preview.start(event, event.currentTarget.parentElement)
  dragged_facility.value = room
  event.dataTransfer.setData('text/plain', room)
  event.dataTransfer.effectAllowed = 'move'
  event.dataTransfer.dropEffect = 'move'
}

function drop_facility(target, event) {
  event.preventDefault()
  try {
    if (edit_locked.value) return
    const source = event.dataTransfer.getData('text/plain')
    if (!/^room_[1-3]_[1-3]$/.test(source)) return

    plan_store.swap_facilities(source, target, config_store)
  } finally {
    finish_drag()
  }
}

function drag_right_facility(room, event) {
  if (edit_locked.value) {
    event.preventDefault()
    return
  }
  drag_preview.start(event)
  dragged_facility.value = room
  event.dataTransfer.setData(right_room_drag_type, room)
  event.dataTransfer.effectAllowed = 'move'
}

function drop_right_facility(target, event) {
  event.preventDefault()
  try {
    if (edit_locked.value) return
    config_store.swap_right_side_facilities(
      event.dataTransfer.getData(right_room_drag_type),
      target
    )
  } finally {
    finish_drag()
  }
}

const avatar_bg = computed(() => {
  return theme.value == 'light' ? 'lightgrey' : 'grey'
})

const placeholder_mid_rooms = ['控制中枢', '宿舍1', '宿舍2', '宿舍3', '宿舍4']
const placeholder_right_rooms = computed(() =>
  props.placeholder
    ? [
        { key: 'meeting', name: '会客室' },
        { key: 'factory', name: '加工站' },
        ...(right_side_room_order.value || ['contact', 'train', 'recycle']).map((key) => ({
          key,
          name: right_room_names[key]
        }))
      ].map((room) => ({ ...room, slots: facility_operator_limit[room.key] || 1 }))
    : []
)

defineExpose({
  outer
})

import { render_op_option, render_op_label } from '@/utils/op_select'
import { pinyin_match } from '@/utils/common'
import { factory_product_options } from '@/utils/base_products'

function fill_with_free() {
  if (edit_locked.value) return
  for (let i = 0; i < operator_limit.value; ++i) {
    if (current_plan.value[facility.value].plans[i].agent == '') {
      current_plan.value[facility.value].plans[i].agent = 'Free'
    }
  }
}

const trading_products = [
  { label: '赤金订单', value: 'lmd' },
  { label: '合成玉订单', value: 'orundum' }
]

const factory_products = factory_product_options

import { NAvatar } from 'naive-ui'

const render_product = (option) => {
  return h(
    'div',
    {
      style: {
        display: 'flex',
        alignItems: 'center',
        gap: '12px'
      }
    },
    [
      h(NAvatar, {
        src: publicAsset('/product/' + (option.icon || option.value) + '.png'),
        round: true,
        size: 'small',
        style: { flexShrink: 0 }
      }),
      option.label
    ]
  )
}

const product_bg_opacity = computed(() => {
  return theme.value == 'light' ? 0.6 : 0.7
})

const fia_list = computed(() => {
  for (let i = 1; i <= 4; ++i) {
    for (let j = 0; j < 5; ++j) {
      if (current_plan.value[`dormitory_${i}`].plans[j].agent == '菲亚梅塔') {
        return current_plan.value[`dormitory_${i}`].plans[j].replacement
      }
    }
  }
  return []
})

function set_facility(e) {
  if (facility.value == e) {
    facility.value = ''
  } else {
    facility.value = e
  }
}
</script>

<template>
  <div v-if="placeholder" class="plan-container" aria-busy="true">
    <span class="loading-skeleton__label">正在读取救急排班</span>
    <div class="outer" inert>
      <div class="left_box">
        <div v-for="row in 3" :key="row" class="left_contain">
          <div v-for="column in 3" :key="column" class="room-placeholder">
            <div class="draggable">
              <div class="facility-name">
                <span class="skeleton-bone skeleton-text" style="--skeleton-w: 3em" />
              </div>
              <div class="avatars">
                <span v-for="slot in 3" :key="slot" class="skeleton-bone avatar-placeholder" />
              </div>
            </div>
          </div>
        </div>
      </div>
      <div class="mid_box">
        <div v-for="name in placeholder_mid_rooms" :key="name" class="mid_contain">
          <n-button secondary class="facility-5">
            <div>
              <div class="facility-name">{{ name }}</div>
              <div class="avatars">
                <span v-for="slot in 5" :key="slot" class="avatar-slot" />
              </div>
            </div>
          </n-button>
        </div>
      </div>
      <div class="right_box">
        <div v-for="room in placeholder_right_rooms" :key="room.key" class="right_contain">
          <n-button secondary class="facility-2">
            <div>
              <div class="facility-name">
                <template v-if="room.key === 'train'">
                  <div>协助位</div>
                  <div>训练位</div>
                </template>
                <template v-else>{{ room.name }}</template>
              </div>
              <div class="avatars">
                <span v-for="slot in room.slots" :key="slot" class="avatar-slot" />
              </div>
            </div>
          </n-button>
        </div>
      </div>
    </div>
  </div>
  <div v-else class="plan-container" ref="outer">
    <div class="outer" data-no-update-drop>
      <!-- 左 -->
      <div class="left_box">
        <div class="left_contain" v-for="row in 3" :key="row">
          <div
            v-for="r in [`room_${row}_1`, `room_${row}_2`, `room_${row}_3`]"
            :key="r"
            :data-income-room="r"
            @click="set_facility(r)"
            :class="[
              button_type[current_plan[r].name],
              r === facility ? 'true' : 'false',
              {
                'facility-drag-source': dragged_facility === r,
                'facility-drag-target': hovered_facility === r
              }
            ]"
          >
            <div
              class="product-bg"
              v-if="['制造站', '贸易站'].includes(current_plan[r].name)"
              :style="{
                'background-image': `url(${publicAsset(`/product/${current_plan[r].product}.png`)})`
              }"
            ></div>
            <div
              v-show="current_plan[r].name"
              :draggable="!edit_locked"
              @dragstart="drag_facility(r, $event)"
              @dragover.prevent="hover_facility(r, $event)"
              @dragenter.prevent="hover_facility(r, $event)"
              @dragleave="leave_facility(r, $event)"
              @drop="drop_facility(r, $event)"
              @dragend="finish_drag"
              class="draggable"
            >
              <div class="facility-name">
                {{ current_plan[r].name }}
              </div>
              <div class="avatars">
                <template v-for="(i, slot) in current_plan[r].plans" :key="slot">
                  <div class="avatar-wrapper" v-if="i.agent">
                    <img
                      :src="publicAsset(`avatar/${i.agent}.webp`)"
                      width="45"
                      height="45"
                      :style="bindingColorStyle(i, group_colors)"
                      draggable="false"
                    />
                    <div
                      class="workaholic"
                      v-if="workaholic.includes(i.agent) && !fia_list.includes(i.agent)"
                    ></div>
                  </div>
                </template>
              </div>
            </div>
            <div v-show="!current_plan[r].name" class="waiting">
              <div>待建造</div>
            </div>
          </div>
        </div>
      </div>
      <!-- 中 -->
      <div class="mid_box">
        <div class="mid_contain">
          <n-button
            :secondary="facility != 'central'"
            class="facility-5"
            @click="set_facility('central')"
          >
            <div>
              <div class="facility-name">控制中枢</div>
              <div class="avatars">
                <img
                  v-for="(i, slot) in current_plan.central.plans"
                  :key="slot"
                  :src="publicAsset(`avatar/${i.agent}.webp`)"
                  width="45"
                  height="45"
                  :style="bindingColorStyle(i, group_colors)"
                />
              </div>
            </div>
          </n-button>
        </div>
        <div class="mid_contain">
          <n-button
            :secondary="facility != 'dormitory_1'"
            class="facility-5"
            @click="set_facility('dormitory_1')"
          >
            <div>
              <div class="facility-name">宿舍1</div>
              <div class="avatars">
                <img
                  v-for="(i, slot) in current_plan.dormitory_1.plans"
                  :key="slot"
                  :src="publicAsset(`avatar/${i.agent}.webp`)"
                  width="45"
                  height="45"
                  :style="bindingColorStyle(i, group_colors)"
                />
              </div>
            </div>
          </n-button>
        </div>
        <div class="mid_contain">
          <n-button
            :secondary="facility != 'dormitory_2'"
            class="facility-5"
            @click="set_facility('dormitory_2')"
          >
            <div>
              <div class="facility-name">宿舍2</div>
              <div class="avatars">
                <img
                  v-for="(i, slot) in current_plan.dormitory_2.plans"
                  :key="slot"
                  :src="publicAsset(`avatar/${i.agent}.webp`)"
                  width="45"
                  height="45"
                  :style="bindingColorStyle(i, group_colors)"
                />
              </div>
            </div>
          </n-button>
        </div>
        <div class="mid_contain">
          <n-button
            :secondary="facility != 'dormitory_3'"
            class="facility-5"
            @click="set_facility('dormitory_3')"
          >
            <div>
              <div class="facility-name">宿舍3</div>
              <div class="avatars">
                <img
                  v-for="(i, slot) in current_plan.dormitory_3.plans"
                  :key="slot"
                  :src="publicAsset(`avatar/${i.agent}.webp`)"
                  width="45"
                  height="45"
                  :style="bindingColorStyle(i, group_colors)"
                />
              </div>
            </div>
          </n-button>
        </div>
        <div class="mid_contain">
          <n-button
            :secondary="facility != 'dormitory_4'"
            class="facility-5"
            @click="set_facility('dormitory_4')"
          >
            <div>
              <div class="facility-name">宿舍4</div>
              <div class="avatars">
                <img
                  v-for="(i, slot) in current_plan.dormitory_4.plans"
                  :key="slot"
                  :src="publicAsset(`avatar/${i.agent}.webp`)"
                  width="45"
                  height="45"
                  :style="bindingColorStyle(i, group_colors)"
                />
              </div>
            </div>
          </n-button>
        </div>
      </div>
      <!-- 右 -->
      <div class="right_box">
        <div class="right_contain">
          <n-button
            :secondary="facility != 'meeting'"
            class="facility-2"
            @click="set_facility('meeting')"
          >
            <div>
              <div class="facility-name">会客室</div>
              <div class="avatars">
                <img
                  v-for="(i, slot) in current_plan.meeting.plans"
                  :key="slot"
                  :src="publicAsset(`avatar/${i.agent}.webp`)"
                  width="45"
                  height="45"
                  :style="bindingColorStyle(i, group_colors)"
                />
              </div>
            </div>
          </n-button>
        </div>
        <div class="right_contain">
          <n-button
            :secondary="facility != 'factory'"
            class="facility-2"
            @click="set_facility('factory')"
          >
            <div>
              <div class="facility-name">加工站</div>
              <div class="avatars">
                <img
                  v-for="(i, slot) in current_plan.factory.plans"
                  :key="slot"
                  :src="publicAsset(`avatar/${i.agent}.webp`)"
                  width="45"
                  height="45"
                  :style="bindingColorStyle(i, group_colors)"
                />
              </div>
            </div>
          </n-button>
        </div>
        <div
          class="right_contain right-room-draggable"
          v-for="r in right_side_room_order"
          :key="r"
          :class="{
            'facility-drag-source': dragged_facility === r,
            'facility-drag-target': hovered_facility === r
          }"
          :draggable="!edit_locked"
          :aria-label="`${right_room_names[r]}，拖动交换设施位置`"
          v-bind="tipProps('拖动交换办公室、训练室与回收站位置；仅保存在本机，不随排班导出')"
          @dragstart="drag_right_facility(r, $event)"
          @dragover.prevent="hover_facility(r, $event)"
          @dragenter.prevent="hover_facility(r, $event)"
          @dragleave="leave_facility(r, $event)"
          @drop="drop_right_facility(r, $event)"
          @dragend="finish_drag"
        >
          <n-button
            :secondary="facility != r"
            :draggable="!edit_locked"
            class="facility-2"
            @click="set_facility(r)"
          >
            <div>
              <div class="facility-name">
                <template v-if="r === 'train'">
                  <div>协助位</div>
                  <div>训练位</div>
                </template>
                <template v-else>{{ right_room_names[r] }}</template>
              </div>
              <div class="avatars">
                <img
                  v-for="(i, index) in current_plan[r].plans"
                  :key="index"
                  :src="publicAsset(`avatar/${i.agent}.webp`)"
                  width="45"
                  height="45"
                  :style="bindingColorStyle(i, group_colors)"
                  draggable="false"
                />
              </div>
            </div>
          </n-button>
        </div>
      </div>
      <!-- <div class="extra_box">
        <div class="right_extra_contain">
          <n-button
            :secondary="facility != 'gaming_1'"
            class="facility-1"
            @click="set_facility('gaming_1')"
          >
            <div>
              <div class="facility-name">活动室1</div>
              <div class="avatars">
                <img
                  v-for="i in current_plan.gaming_1.plans"
                  :src="publicAsset(`avatar/${i.agent}.webp`)"
                  width="45"
                  height="45"
                  :style="bindingColorStyle(i, group_colors)"
                />
              </div>
            </div>
          </n-button>
        </div>
        <div>
          <n-button
            :secondary="facility != 'gaming_2'"
            class="facility-1"
            @click="set_facility('gaming_2')"
          >
            <div>
              <div class="facility-name">活动室2</div>
              <div class="avatars">
                <img
                  v-for="i in current_plan.gaming_2.plans"
                  :src="publicAsset(`avatar/${i.agent}.webp`)"
                  width="45"
                  height="45"
                  :style="bindingColorStyle(i, group_colors)"
                />
              </div>
            </div>
          </n-button>
        </div>
        <div>
          <n-button
            :secondary="facility != 'gaming_3'"
            class="facility-1"
            @click="set_facility('gaming_3')"
          >
            <div>
              <div class="facility-name">活动室3</div>
              <div class="avatars">
                <img
                  v-for="i in current_plan.gaming_3.plans"
                  :src="publicAsset(`avatar/${i.agent}.webp`)"
                  width="45"
                  height="45"
                  :style="bindingColorStyle(i, group_colors)"
                />
              </div>
            </div>
          </n-button>
        </div>
      </div> -->
    </div>
    <n-space justify="center" v-if="facility">
      <table class="facility-actions">
        <tbody>
          <tr>
            <td v-if="!facility.startsWith('gaming_')">
              <PlanFacilityLevels mode="level" :facility="facility" :locked="edit_locked" />
            </td>
            <td>设施类别：</td>
            <td>
              <n-select
                v-model:value="current_plan[facility].name"
                :disabled="edit_locked"
                :options="facility_types"
                class="type-select"
                v-if="facility.startsWith('room')"
              />
              <span v-else class="type-select">{{ right_side_facility_name }}</span>
            </td>
            <template v-if="['制造站', '贸易站'].includes(current_plan[facility].name)">
              <td>
                产物
                <help-text v-if="current_plan[facility].name == '制造站'">
                  制造站会随排班自动核对并切换产物。
                </help-text>
                <help-text v-else> 贸易站会随排班自动核对并切换订单类型。 </help-text>
              </td>
              <td>
                <n-select
                  v-model:value="current_plan[facility].product"
                  :disabled="edit_locked"
                  :options="
                    current_plan[facility].name == '制造站' ? factory_products : trading_products
                  "
                  class="product-select"
                  :render-label="render_product"
                />
              </td>
            </template>
            <td>
              <n-button
                ghost
                type="primary"
                @click="fill_with_free"
                :disabled="edit_locked"
                v-if="facility.startsWith('dorm')"
              >
                此宿舍内空位填充Free
              </n-button>
            </td>
            <td v-if="sub_plan !== 'main'">
              <n-button
                ghost
                :disabled="edit_locked"
                v-bind="tipProps('用主表此设施的配置覆盖当前副表的此设施')"
                @click="!edit_locked && plan_store.import_main_facility(facility)"
              >
                从主表导入此设施
              </n-button>
            </td>
            <td>
              <n-button ghost type="error" @click="clear" :disabled="edit_locked || facility_empty">
                清空此设施内干员
              </n-button>
            </td>
          </tr>
        </tbody>
      </table>
    </n-space>
    <n-space justify="center">
      <table>
        <tbody v-for="i in operator_limit" :key="i">
          <tr
            v-for="(binding, bindingIndex) in planBindings(current_plan[facility].plans[i - 1])"
            :key="bindingIndex"
          >
            <td
              v-if="bindingIndex === 0"
              class="select-label"
              :rowspan="planBindings(current_plan[facility].plans[i - 1]).length"
            >
              <template v-if="facility == 'train' && i == 1">协助位</template>
              <template v-else-if="facility == 'train' && i == 2">训练位</template>
              <template v-else>干员：</template>
            </td>
            <td
              v-if="bindingIndex === 0"
              class="table-space"
              :rowspan="planBindings(current_plan[facility].plans[i - 1]).length"
            >
              <n-select
                filterable
                :options="operator_options(facility)"
                class="operator-select"
                v-model:value="current_plan[facility].plans[i - 1].agent"
                :disabled="edit_locked"
                :filter="(p, o) => pinyin_match(o.label, p)"
                :render-label="render_op_label"
                :render-option="render_op_option"
              />
            </td>
            <td class="select-label">
              <span>组</span>
              <help-text>
                <p>同组一起上下班。宿舍成员随组由替班接岗，不额外占床。</p>
                <p>点击加号新增绑组，每列分别设置替班；组名不能重复，允许一列空绑组。</p>
                <p>
                  未绑组的0心情工作干员、整组均为0心情工作干员时可不填普通替班；混合组仍需为每位成员填写替班。
                </p>
                <p>多绑组干员使用所有在休绑组均兼容的替班，不参与组内心情和回班时间计算。</p>
                <p>
                  工作主班可填写一列空绑组，按自身心情独立轮休；其他绑组下班时优先使用对应替班，已在休息的干员继续恢复。宿舍候补仍可被更高优先级主班腾床。
                </p>
                <p>参与轮休的具名绑组至少需要一名参与心情计算的非宿舍干员。</p>
                <p>宿舍替班按已知心情从低到高选择，已在岗者保留。</p>
                <p>宿舍替换填 Free 可在下班时开放休息床位；具体替班可填写同组工作主班或非主班。</p>
              </help-text>
            </td>
            <td class="table-space group">
              <div class="binding-group">
                <n-input
                  v-model:value="binding.group"
                  :disabled="edit_locked || !current_plan[facility].plans[i - 1].agent"
                />
                <div class="binding-actions">
                  <n-button
                    v-if="bindingIndex === 0"
                    class="add-binding"
                    aria-label="新增绑组"
                    data-tip="新增绑组"
                    :disabled="
                      edit_locked ||
                      ['', 'Free', 'Current', '菲亚梅塔'].includes(
                        current_plan[facility].plans[i - 1].agent
                      )
                    "
                    @click="addPlanBinding(current_plan[facility].plans[i - 1])"
                    >+</n-button
                  >
                  <n-button
                    v-if="bindingIndex > 0"
                    class="remove-binding"
                    aria-label="删除此绑组"
                    data-tip="删除此绑组"
                    :disabled="edit_locked"
                    @click="removePlanBinding(current_plan[facility].plans[i - 1], bindingIndex)"
                    >−</n-button
                  >
                </div>
              </div>
            </td>
            <td class="select-label">替换：</td>
            <td>
              <n-form-item :show-label="false" :show-feedback="false">
                <slick-operator-select
                  :disabled="edit_locked || !current_plan[facility].plans[i - 1].agent"
                  :include-free="facility.startsWith('dorm')"
                  v-model="binding.replacement"
                  class="replacement-select"
                />
              </n-form-item>
            </td>
          </tr>
        </tbody>
      </table>
    </n-space>
  </div>
</template>

<style scoped lang="scss">
.facility-actions {
  border-spacing: 8px 0;

  td {
    vertical-align: middle;
  }

  :deep(.n-button) {
    height: 36px;
    --n-border-radius: calc(6px * var(--mower-corner-scale)) !important;
    --n-border: 1px solid currentColor !important;
    --n-border-hover: 1px solid currentColor !important;
    --n-border-focus: 1px solid currentColor !important;
    --n-border-pressed: 1px solid currentColor !important;
    --n-border-disabled: 1px solid currentColor !important;
  }

  :deep(.n-base-selection) {
    --n-height: 36px !important;
  }
}

.binding-group {
  display: flex;
  align-items: center;
  gap: 4px;

  .n-input {
    min-width: 90px;
  }
  .binding-actions {
    width: 30px;
    flex-shrink: 0;
    display: flex;
    gap: 4px;
    justify-content: flex-end;
  }
  .n-button {
    padding: 0 9px;
  }
}

.select-label {
  width: 44px;
}

.type-select {
  width: 100px;
  margin-right: 8px;
}

.product-select {
  width: 180px;
  margin-right: 8px;
}

.operator-select {
  width: 220px;
}

.replacement-select {
  min-width: 400px;
}

.plan-container {
  width: 980px;
  min-width: 980px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  // Keep avatar and facility label z-index values inside the editor while scrolling.
  isolation: isolate;
}

.group {
  width: 160px;
}

.facility-1 {
  width: 71px;
  height: 76px;
  margin: 2px 3px;
}

.facility-2 {
  width: 124px;
  height: 76px;
  margin: 2px 3px;
}

.right-room-draggable[draggable='true'] .n-button {
  cursor: grab;

  &:active {
    cursor: grabbing;
  }
}

.facility-3 {
  width: 175px;
  height: 76px;
  margin: 2px 3px;
}

.facility-5 {
  width: 277px;
  height: 76px;
  margin: 2px 3px;
}

.avatars {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  z-index: 5;

  & img {
    box-sizing: content-box;
    border-radius: 2px;
    background: v-bind(avatar_bg);
  }
}

/* 读取中的房间框：左侧设施是浅色底，头像位置与读完后的头像同样 45px 见方。 */
.room-placeholder {
  border-radius: 3px;
  background: color-mix(in srgb, var(--mower-text, #333639) 4%, transparent);
}

.avatar-slot,
.avatar-placeholder {
  flex: none;
  width: 45px;
  height: 45px;
  border-radius: 2px;
}

.avatar-slot {
  background: v-bind(avatar_bg);
}

.facility-name {
  margin-bottom: 4px;
  text-align: center;
  line-height: 1;
  display: flex;
  justify-content: space-around;
  z-index: 5;
}

.outer {
  display: flex;
  margin: 0 auto;
}

.right_extra_contain {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-top: 80px;
}

.left_box {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-top: 82px;
  padding-right: 2px;

  .left_contain {
    display: grid;
    grid-template-columns: 1fr 1fr 1fr;
    gap: 4px;

    & > div {
      box-sizing: border-box;
      width: 175px;
      height: 76px;
      cursor: pointer;
    }

    .info {
      background-color: rgba(32, 128, 240, 0.16);
      border-radius: 3px;
      border: 1px solid transparent;
      transition: all 0.3s;
      position: relative;

      &:hover {
        background-color: rgba(32, 128, 240, 0.22);
      }

      &.true {
        background-color: var(--n-color);
        border: 1px solid rgb(32, 128, 240);
      }

      .facility-name {
        color: #2080f0;
      }
    }

    .warning {
      background-color: rgba(240, 160, 32, 0.16);
      border-radius: 3px;
      border: 1px solid transparent;
      transition: all 0.3s;
      position: relative;

      &:hover {
        background-color: rgba(240, 160, 32, 0.22);
      }

      &.true {
        background-color: var(--n-color);
        border: 1px solid rgb(240, 160, 32);
      }

      .facility-name {
        color: #f0a020;
      }
    }

    .primary {
      background-color: rgba(24, 160, 88, 0.16);
      border-radius: 3px;
      border: 1px solid transparent;
      transition: all 0.3s;

      &:hover {
        background-color: rgba(24, 160, 88, 0.22);
      }

      &.true {
        background-color: var(--n-color);
        border: 1px solid rgb(24, 160, 88);
      }

      .facility-name {
        color: #18a058;
      }
    }
  }
}

.mid_box {
  display: flex;
  flex-direction: column;
}

.waiting {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 1px dashed rgb(51, 54, 57);
  opacity: 0.6;
  transition: all 0.3s;
  cursor: pointer;
  border-radius: 3px;

  &:hover {
    opacity: 1;
    border: 1px dashed rgb(54, 173, 106);
    color: rgb(54, 173, 106);
  }

  div {
    text-align: center;
  }
}

.draggable {
  width: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;

  &[draggable='true'] {
    user-select: none;
  }

  &[draggable='true']:active {
    cursor: grabbing;
  }
}

.right-room-draggable[draggable='true'] {
  user-select: none;
}

.facility-drag-source {
  opacity: 0.32;
}

.facility-drag-target {
  outline: 2px solid var(--mower-primary, #18a058);
  outline-offset: 2px;
  border-radius: calc(6px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  box-shadow: 0 0 0 5px color-mix(in srgb, var(--mower-primary, #18a058) 12%, transparent);
}

.product-bg {
  content: '';
  position: absolute;
  top: 0;
  left: 0;
  width: 173px;
  height: 74px;
  opacity: v-bind(product_bg_opacity);
  background-repeat: no-repeat;
  background-size: 100%;
  background-position: 110px -20px;
  z-index: 3;
  pointer-events: none;
}

.avatar-wrapper {
  position: relative;
}

.workaholic {
  position: absolute;
  content: '';
  top: 0;
  left: 0;
  width: 45px;
  height: 45px;
  opacity: 0.35;
  background-color: red;
  pointer-events: none;
}
</style>

<style>
.n-base-selection-placeholder .n-avatar {
  display: none;
}
</style>
