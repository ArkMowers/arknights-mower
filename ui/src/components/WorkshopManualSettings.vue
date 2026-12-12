<script setup>
import { computed, h, inject, ref } from 'vue'
import AddOutline from '@vicons/ionicons5/es/AddOutline'
import ArrowBack from '@vicons/ionicons5/es/ArrowBack'
import CreateOutline from '@vicons/ionicons5/es/CreateOutline'
import TrashOutline from '@vicons/ionicons5/es/TrashOutline'
import { pinyin_match } from '@/utils/common'
import { publicAsset } from '@/utils/publicAsset'
import {
  filterMaterial,
  materialFallback,
  selectedMaterials,
  updateSelectedMaterials,
  normalizeTierSearch
} from '@/utils/workshopMaterialSelection'
import { render_op_option, render_op_label } from '@/utils/op_select'
import { renderItemTag } from '@/utils/item_select'
import { itemIconUrl } from '@/utils/itemIconUrl'
import SettingsNote from '@/configuration/kit/SettingsNote.vue'
import WorkshopTierStack from './WorkshopTierStack.vue'

// 加工配置：每条配置指定一名加工干员和要合成的材料，可以单独启用。
// 编辑在弹窗中进行，点击“保存”后才写入配置，取消或关闭弹窗不改变原配置。
const props = defineProps({ operators: Array, item_list: Array, migrationWarning: String })
const settings = defineModel({ type: Array, default: () => [] })
const mobile = inject('mobile', ref(false))
const materialTiers = [5, 4, 3, 2]
const tierOptions = materialTiers.map(materialFallback)

const materialOptions = computed(() => {
  const tiers = new Map(
    materialTiers.map((rarity) => [
      rarity,
      { type: 'group', key: `tier-${rarity}`, label: `T${rarity} 配方`, children: [] }
    ])
  )
  const other = { type: 'group', key: 'other', label: '其他材料', children: [] }
  const options = props.item_list ?? []
  for (const option of options) {
    const group = tiers.get(option.rarity) ?? other
    group.children.push(option)
  }
  return [
    ...(options.some((option) => 'rarity' in option) ? tierOptions : []),
    ...[...tiers.values(), other].filter((group) => group.children.length)
  ]
})

// 加工站配方：产物、原料与数量和产出数量，来自 /item?kind=workshop-materials。
const optionsByName = computed(
  () => new Map((props.item_list ?? []).map((option) => [option.value, option]))
)

// 配方的产物。家具零件有几种配方（家具零件_碳、家具零件_碳素组……），产物都是家具零件。
const productOf = (name) => optionsByName.value.get(name)?.item || name

function recipeOf(name) {
  const option = optionsByName.value.get(name)
  const costs = Object.entries(option?.costs ?? {})
  if (!costs.length) return null
  return {
    inputs: costs.map(([material, count]) => ({
      name: material,
      count,
      icon: itemIconUrl(material)
    })),
    count: Number(option.count) || 1
  }
}

// 选择框标签中的名称：同一产物有几种配方时在括号中写出原料，例如“家具零件（碳素组）”。
function materialLabel(value) {
  if (typeof value !== 'string') return materialFallback(value).label
  const product = productOf(value)
  const inputs = Object.keys(optionsByName.value.get(value)?.costs ?? {})
  return product === value || !inputs.length ? value : `${product}（${inputs.join('、')}）`
}

// 列表中每条配置的具体材料，一种一行：产物的图标、名称和产出数量，箭头，原料的图标和数量。
// 没有配方的名称只写名称。
function materialRows(item) {
  return selectedMaterials(item, materialTiers)
    .filter((value) => typeof value === 'string')
    .map((value) => {
      const product = productOf(value)
      return { value, label: product, icon: itemIconUrl(product), recipe: recipeOf(value) }
    })
}

// 选中的材料档位，以及资源中这一档的全部材料（按产物显示名称和图标）。
function materialTierStacks(item) {
  return selectedMaterials(item, materialTiers)
    .filter((value) => typeof value === 'number')
    .map((rarity) => ({
      value: rarity,
      label: materialFallback(rarity).label,
      materials: (props.item_list ?? [])
        .filter((option) => option.rarity === rarity)
        .map((option) => {
          const product = productOf(option.value)
          return { name: product, icon: itemIconUrl(product) }
        })
    }))
}

// 每条配置中每组材料：材料档位排在一行，具体材料排成配方表。都只有一种原料时，宽度足够就
// 两种一行；有三种原料的精英材料配方较宽，始终一种一行。
const entryItems = computed(() =>
  settings.value.map((setting) =>
    (setting?.items ?? []).map((item) => {
      const rows = materialRows(item)
      const pairs = rows.length > 1 && rows.every((row) => (row.recipe?.inputs.length ?? 0) <= 1)
      return { item, tiers: materialTierStacks(item), rows, pairs }
    })
  )
)

const hideBrokenIcon = (event) => {
  event.target.style.display = 'none'
}
const optionIcon = (name, size) =>
  h('img', {
    src: itemIconUrl(name),
    alt: '',
    loading: 'lazy',
    style: { width: `${size}px`, height: `${size}px`, objectFit: 'contain', flex: 'none' },
    onError: hideBrokenIcon
  })

// 合成材料的选项：产物的图标、名称和产出数量，后面用浅色写出它由什么合成。
function renderMaterialLabel(option) {
  if (typeof option?.value === 'number' || option?.type === 'group') return option.label
  const recipe = recipeOf(option.value)
  const product = productOf(option.value)
  const row = { display: 'inline-flex', alignItems: 'center', gap: '6px', minWidth: 0 }
  const muted = {
    display: 'inline-flex',
    alignItems: 'center',
    gap: '3px',
    marginLeft: '6px',
    color: 'var(--mower-text-muted)',
    fontSize: '12px'
  }
  return h('span', { style: row }, [
    optionIcon(product, 22),
    h('span', product === option.value ? option.label : product),
    recipe?.count > 1
      ? h(
          'span',
          { style: { color: 'var(--mower-text-muted)', fontSize: '12px' } },
          `×${recipe.count}`
        )
      : null,
    recipe
      ? h('span', { style: muted }, [
          '←',
          ...recipe.inputs.flatMap((input) => [
            optionIcon(input.name, 16),
            `${input.name}×${input.count}`
          ])
        ])
      : null
  ])
}

// 已选材料的标签：产物的图标；家具零件等同一产物的几种配方写出原料，便于区分。
function renderMaterialTag({ option, handleClose }) {
  if (typeof option?.value !== 'string') return renderItemTag({ option, handleClose })
  return renderItemTag({
    option: { ...option, label: materialLabel(option.value), item: productOf(option.value) },
    handleClose
  })
}

function createMaterialOption(name) {
  const option = { label: name, value: name }
  return props.item_list?.some(({ value }) => value === name) ||
    tierOptions.some(({ label }) => normalizeTierSearch(label) === normalizeTierSearch(name))
    ? { ...option, type: 'ignored' }
    : option
}

function createNewItem() {
  return {
    item_names: [],
    material_rarities: [],
    children_lower_limit: 20,
    self_upper_limit: 20
  }
}

const deepClone = (value) => JSON.parse(JSON.stringify(value))
const editing = ref(null)

function openNew() {
  editing.value = { index: null, value: { operator: '', items: [createNewItem()], enabled: true } }
}

function openEdit(index) {
  editing.value = { index, value: deepClone(settings.value[index]) }
}

function cancel() {
  editing.value = null
}

function save() {
  const { index, value } = editing.value
  if (index === null) settings.value.push(deepClone(value))
  else settings.value[index] = deepClone(value)
  editing.value = null
}

function remove(index) {
  settings.value.splice(index, 1)
}

function setEnabled(index, value) {
  settings.value[index].enabled = value
}

const avatar = (name) => publicAsset(`avatar/${name}.webp`)
const enabledCount = computed(() => settings.value.filter((setting) => setting?.enabled).length)
</script>

<template>
  <div class="workshop-settings">
    <SettingsNote v-if="migrationWarning" type="warning">{{ migrationWarning }}</SettingsNote>
    <div v-if="!settings.length" class="task-empty">
      <span>尚未添加加工配置。每条配置指定一名加工干员和要合成的材料，在宿舍安排完成后合成。</span>
      <n-button size="small" secondary type="primary" @click="openNew">
        <template #icon><n-icon :component="AddOutline" /></template>
        添加配置
      </n-button>
    </div>
    <div v-else class="workshop-toolbar">
      <span class="workshop-count">共 {{ settings.length }} 条，已启用 {{ enabledCount }} 条</span>
      <help-text label="加工配置说明">
        每条配置指定一名加工干员和要合成的材料，在宿舍安排完成后合成；自动专精备料期间，修改会保存并在备料结束后生效。
      </help-text>
      <n-button size="small" secondary type="primary" class="workshop-add" @click="openNew">
        <template #icon><n-icon :component="AddOutline" /></template>
        添加配置
      </n-button>
    </div>
    <ul v-if="settings.length" class="workshop-entries">
      <li
        v-for="(setting, index) in settings"
        :key="index"
        class="workshop-entry"
        :class="{ 'workshop-entry--off': !setting.enabled }"
      >
        <!-- 头像、干员名称和操作排成一行，材料写在下面，与名称左对齐。
             n-avatar 有文字内容时只显示文字，所以选了干员时不放任何内容，才会显示头像。 -->
        <div class="workshop-entry-head">
          <n-avatar
            v-if="setting.operator"
            class="workshop-entry-avatar"
            round
            :size="28"
            :src="avatar(setting.operator)"
          />
          <n-avatar v-else class="workshop-entry-avatar" round :size="28">?</n-avatar>
          <span class="workshop-entry-name">{{ setting.operator || '未选择干员' }}</span>
          <div class="workshop-entry-actions">
            <n-button
              quaternary
              circle
              size="small"
              :aria-label="`编辑${setting.operator || '加工'}配置`"
              @click="openEdit(index)"
            >
              <template #icon><n-icon :component="CreateOutline" /></template>
            </n-button>
            <n-popconfirm @positive-click="remove(index)">
              <template #trigger>
                <n-button
                  quaternary
                  circle
                  size="small"
                  :aria-label="`删除${setting.operator || '加工'}配置`"
                >
                  <template #icon><n-icon :component="TrashOutline" /></template>
                </n-button>
              </template>
              删除这条加工配置？
            </n-popconfirm>
            <n-switch
              :value="Boolean(setting.enabled)"
              :aria-label="`启用${setting.operator || ''}加工配置`"
              @update:value="(value) => setEnabled(index, value)"
            />
          </div>
        </div>
        <ul class="workshop-entry-items">
          <li
            v-for="({ item, tiers, rows, pairs }, itemIndex) in entryItems[index]"
            :key="itemIndex"
            class="workshop-entry-item"
          >
            <span v-if="!rows.length && !tiers.length" class="workshop-entry-empty"
              >未选择材料</span
            >
            <!-- 材料档位排在一行：档位名称和叠放的材料图标，悬停或点击显示这一档的全部材料。 -->
            <div v-if="tiers.length" class="workshop-tiers">
              <WorkshopTierStack
                v-for="tier in tiers"
                :key="tier.value"
                :label="tier.label"
                :materials="tier.materials"
              />
            </div>
            <ul
              v-if="rows.length"
              class="workshop-recipes"
              :class="{ 'workshop-recipes--pairs': pairs }"
            >
              <li v-for="row in rows" :key="String(row.value)" class="workshop-recipe">
                <span class="workshop-recipe-output">
                  <img
                    v-if="row.icon"
                    :src="row.icon"
                    alt=""
                    loading="lazy"
                    @error="hideBrokenIcon"
                  />
                  {{ row.label }}
                  <span v-if="row.recipe?.count > 1" class="workshop-recipe-count"
                    >×{{ row.recipe.count }}</span
                  >
                </span>
                <template v-if="row.recipe">
                  <n-icon
                    class="workshop-recipe-arrow"
                    :component="ArrowBack"
                    :size="13"
                    aria-hidden="true"
                  />
                  <span class="workshop-recipe-inputs">
                    <span class="workshop-visually-hidden">，原料：</span>
                    <span
                      v-for="input in row.recipe.inputs"
                      :key="input.name"
                      class="workshop-recipe-input"
                    >
                      <img :src="input.icon" alt="" loading="lazy" @error="hideBrokenIcon" />
                      {{ input.name }}
                      <span class="workshop-recipe-count">×{{ input.count }}</span>
                    </span>
                  </span>
                </template>
              </li>
            </ul>
            <span class="workshop-entry-limits">
              {{ item.self_upper_limit === 0 ? '成品无上限' : `成品上限 ${item.self_upper_limit}` }}
              · 子材料下限 {{ item.children_lower_limit }}
            </span>
          </li>
        </ul>
      </li>
    </ul>
  </div>

  <n-modal
    :show="Boolean(editing)"
    preset="card"
    :title="editing?.index === null ? '添加加工配置' : '编辑加工配置'"
    :style="{ width: 'min(600px, calc(100vw - 32px))' }"
    :mask-closable="false"
    @update:show="(show) => !show && cancel()"
  >
    <template v-if="editing">
      <div class="workshop-editor-operator">
        <label class="workshop-editor-label" for="workshop-operator">加工干员</label>
        <n-select
          v-model:value="editing.value.operator"
          filterable
          :options="operators"
          :filter="(pattern, option) => pinyin_match(option.label, pattern)"
          :render-label="render_op_label"
          :render-option="render_op_option"
          :input-props="{ id: 'workshop-operator' }"
          placeholder="选择干员"
        />
        <span class="workshop-editor-label">启用</span>
        <n-switch v-model:value="editing.value.enabled" aria-label="启用这条加工配置" />
      </div>
      <n-dynamic-input
        v-model:value="editing.value.items"
        class="workshop-editor-items"
        :on-create="createNewItem"
      >
        <template #default="{ value }">
          <div class="workshop-material-setting">
            <div class="workshop-material-field">
              <span class="workshop-editor-label">
                合成材料
                <help-text
                  >选择 T5 至 T2
                  材料档位后，资源更新新增的同档配方会自动纳入。也可逐项选择配方。</help-text
                >
              </span>
              <n-select
                multiple
                tag
                filterable
                :on-create="createMaterialOption"
                :options="materialOptions"
                :fallback-option="materialFallback"
                :max-tag-count="mobile ? 3 : 8"
                :value="selectedMaterials(value, materialTiers)"
                :filter="filterMaterial"
                :render-label="renderMaterialLabel"
                :render-tag="renderMaterialTag"
                placeholder="选择合成材料"
                :input-props="{ 'aria-label': '合成材料' }"
                @update:value="updateSelectedMaterials(value, $event)"
              />
            </div>
            <div class="workshop-material-limits">
              <div class="workshop-material-field">
                <span class="workshop-editor-label">成品库存上限</span>
                <mower-input-number
                  :value="value.self_upper_limit"
                  :min="0"
                  :input-props="{ 'aria-label': '成品库存上限' }"
                  @update:value="value.self_upper_limit = $event ?? value.self_upper_limit"
                />
                <span class="workshop-editor-hint"
                  >成品达到此数量后停止合成，设为 0 表示无上限</span
                >
              </div>
              <div class="workshop-material-field">
                <span class="workshop-editor-label">子材料库存下限</span>
                <mower-input-number
                  v-model:value="value.children_lower_limit"
                  :min="0"
                  :input-props="{ 'aria-label': '子材料库存下限' }"
                />
                <span class="workshop-editor-hint">合成不会把子材料消耗到低于此数量</span>
              </div>
            </div>
          </div>
        </template>
      </n-dynamic-input>
    </template>
    <template #footer>
      <div class="workshop-editor-footer">
        <n-button @click="cancel">取消</n-button>
        <n-button type="primary" :disabled="!editing?.value.operator" @click="save">保存</n-button>
      </div>
    </template>
  </n-modal>
</template>

<style scoped>
.workshop-settings {
  display: grid;
  gap: 10px;
  min-width: 0;
}

.workshop-toolbar {
  display: flex;
  align-items: center;
  gap: 6px;
}

.workshop-count {
  color: var(--mower-text-muted);
  font-size: 13px;
}

.workshop-add {
  margin-left: auto;
}

.workshop-entries {
  margin: 0;
  padding: 0;
  border: 1px solid var(--settings-border);
  border-radius: var(--settings-radius-small, 8px);
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-surface);
  list-style: none;
}

.workshop-entry {
  display: grid;
  gap: 6px;
  padding: 10px 12px 12px;
}

/* 头像、干员名称和操作排成一行；材料写在下面，与名称左对齐。 */
.workshop-entry-head {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.workshop-entry + .workshop-entry {
  border-top: 1px solid var(--settings-border);
}

.workshop-entry-avatar {
  flex: none;
}

.workshop-entry--off .workshop-entry-avatar {
  opacity: 0.55;
}

.workshop-entry-name {
  flex: 1 1 auto;
  min-width: 0;
  font-size: 13.5px;
  font-weight: 600;
  line-height: 20px;
  overflow-wrap: anywhere;
}

.workshop-entry--off .workshop-entry-name {
  color: var(--mower-text-muted);
}

/* 配方区域按自身宽度决定一行放一种还是两种材料。 */
.workshop-entry-items {
  display: grid;
  gap: 8px;
  margin: 0 0 0 38px;
  padding: 0;
  font-size: 12.5px;
  line-height: 20px;
  list-style: none;
  container-type: inline-size;
}

.workshop-entry-item {
  display: grid;
  gap: 6px;
  min-width: 0;
}

.workshop-tiers {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 8px;
}

.workshop-entry-empty,
.workshop-entry-limits {
  color: var(--mower-text-muted);
}

/* 配方排成表格：产物、箭头、原料各占一列，多种材料的箭头上下对齐，不加底色。 */
.workshop-recipes {
  display: grid;
  grid-template-columns: max-content max-content minmax(0, 1fr);
  gap: 3px 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.workshop-recipe {
  display: grid;
  grid-column: 1 / -1;
  grid-template-columns: subgrid;
  align-items: center;
  min-width: 0;
}

/* 都只有一种原料时两种一行，两组之间留出较宽的间隔。 */
@container (min-width: 480px) {
  .workshop-recipes--pairs {
    grid-template-columns: repeat(3, max-content) 18px repeat(3, max-content);
    justify-content: start;
  }

  .workshop-recipes--pairs .workshop-recipe:nth-child(odd) {
    grid-column: 1 / span 3;
  }

  .workshop-recipes--pairs .workshop-recipe:nth-child(even) {
    grid-column: 5 / span 3;
  }
}

@supports not (grid-template-columns: subgrid) {
  .workshop-recipe {
    display: flex;
    gap: 6px;
  }
}

.workshop-recipe-output,
.workshop-recipe-input {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}

.workshop-recipe-output {
  font-weight: 550;
}

.workshop-recipe-inputs {
  display: flex;
  flex-wrap: wrap;
  gap: 0 10px;
  min-width: 0;
  color: var(--mower-text-muted);
}

.workshop-recipe img {
  flex: none;
  width: 18px;
  height: 18px;
  object-fit: contain;
}

.workshop-recipe-count {
  color: var(--mower-text-muted);
  font-size: 11.5px;
  font-weight: 400;
  font-variant-numeric: tabular-nums;
}

.workshop-recipe-arrow {
  color: var(--mower-text-muted);
}

.workshop-visually-hidden {
  position: absolute;
  width: 1px;
  height: 1px;
  margin: -1px;
  padding: 0;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
  border: 0;
}

.workshop-entry-actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: 2px;
}

.workshop-entry-actions .n-switch {
  margin-left: 8px;
}

.workshop-editor-operator {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto auto;
  align-items: center;
  gap: 10px;
  margin-bottom: 16px;
}

.workshop-editor-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
}

.workshop-editor-items :deep(.n-dynamic-input-item) {
  padding: 12px 0;
  border-top: 1px solid var(--mower-divider);
}

.workshop-material-setting {
  display: grid;
  flex: 1;
  gap: 12px;
  min-width: 0;
}

.workshop-material-field {
  display: grid;
  gap: 6px;
  min-width: 0;
}

.workshop-material-limits {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 160px), 1fr));
  gap: 12px;
}

.workshop-editor-hint {
  color: var(--mower-text-muted);
  font-size: 12px;
  line-height: 1.5;
}

.workshop-editor-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

@media (max-width: 520px) {
  .workshop-entry-items {
    margin-left: 0;
  }
}
</style>
