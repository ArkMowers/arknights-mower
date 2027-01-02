<script setup>
import { computed, inject, onMounted, reactive, ref } from 'vue'
import { incomeAlgorithms, incomeSettingsUrl, loadIncomeSettings } from '@/utils/incomeSettings'
import SkeletonField from './SkeletonField.vue'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'
import { createSkeletonShape } from '@/utils/skeletonShape'
const axios = inject('axios')
const valuation = ref(null)
const ratios = reactive({ experience: 0.9568, gold: 0.76544, order: 0.23456, efficiency: 1 })
const settingsLoading = ref(false)
const settingsBusy = ref(false)
const settingsError = ref('')
// 首次读取：还没有读到材料价值，也没有读取失败。比例输入框只在自定义算法下可编辑，读取中按
// 上次读到的算法画成可编辑或禁用的外框，读完后不变色。
const placeholder = computed(() => !valuation.value && !settingsError.value)
const shapeCache = createSkeletonShape('income-settings', { custom: false })
const skeletonShape = shapeCache.read()
const settingsMessage = ref('')
const importInput = ref(null)
const settingsUrl = incomeSettingsUrl
const algorithm = ref(2)
function selectAlgorithm(value) {
  const preset = incomeAlgorithms.find((row) => row.value === value)
  if (preset?.ratios) Object.assign(ratios, preset.ratios)
}
function applySettings(value) {
  valuation.value = value
  Object.assign(ratios, value.ratios)
  algorithm.value = value.base_algorithm
  shapeCache.save({ custom: value.base_algorithm === -1 })
}
async function loadSettings() {
  if (settingsLoading.value || settingsBusy.value) return
  settingsLoading.value = true
  settingsError.value = ''
  try {
    applySettings(await loadIncomeSettings(axios))
  } catch {
    settingsError.value = '收益设置读取失败，请重试'
  } finally {
    settingsLoading.value = false
  }
}
async function updateSettings(action, file = null) {
  if (settingsBusy.value || settingsLoading.value || !valuation.value) return
  settingsBusy.value = true
  settingsError.value = ''
  settingsMessage.value = ''
  const submitted = { ...ratios }
  try {
    let response
    if (action === 'import') {
      const body = new FormData()
      body.append('file', file)
      response = await axios.post(`${settingsUrl}/import`, body)
    } else if (action === 'reset') {
      response = await axios.delete(settingsUrl)
    } else {
      response = await axios.put(settingsUrl, {
        ratios: submitted,
        base_algorithm: algorithm.value
      })
    }
    applySettings(response.data)
    settingsMessage.value =
      action === 'import'
        ? `已更新 ${response.data.last_import.updated} 项价值，新增 ${response.data.last_import.added} 项，其余 ${response.data.last_import.retained} 项保留原值；跳过 ${response.data.last_import.unpriced?.length || 0} 项无有效价格的项目`
        : '收益设置已保存'
  } catch (error) {
    settingsError.value = error.response?.data?.error || '收益设置保存失败，请重新读取设置确认'
  } finally {
    settingsBusy.value = false
  }
}
async function importValues(event) {
  const file = event.target.files?.[0]
  try {
    if (!file) return
    if (!file.name.toLowerCase().endsWith('.xlsx') || file.size > 2 * 1024 * 1024) {
      settingsError.value = '请选择不超过 2 MiB 的一图流 .xlsx 物品价值表'
      return
    }
    await updateSettings('import', file)
  } finally {
    event.target.value = ''
  }
}

function formatTime(at) {
  return new Date(at * 1000).toLocaleString('zh-CN', { hour12: false })
}
onMounted(loadSettings)
</script>
<template>
  <!-- 第一次读到设置之前，说明、按钮和标签照常显示，读到的数值和输入框画成同样大小的占位块；
       之后重新读取或保存时在原内容上转圈。 -->
  <n-spin :show="(settingsLoading && !placeholder) || settingsBusy" class="income-settings">
    <SettingsGroup
      anchor="income"
      title="材料价值与基报收益"
      description="基建报表、回收站材料统计和养成统计按这里的材料价值和算法计算收益。默认值适合大多数人。"
      :aria-busy="placeholder || null"
    >
      <SettingsRow label="材料价值" stacked>
        <template #description>
          <span v-if="placeholder" class="valuation-source">
            <span class="skeleton-bone skeleton-text" style="--skeleton-w: 9em" />
            <span
              ><span class="skeleton-bone skeleton-text" style="--skeleton-w: 2em" /> 项价值</span
            >
            <span class="skeleton-bone skeleton-text" style="--skeleton-w: 4em" />
          </span>
          <span v-else-if="valuation" class="valuation-source">
            <span>{{ valuation.source }}</span>
            <span>{{ Object.keys(valuation.prices).length }} 项价值</span>
            <span>{{
              valuation.imported_at ? formatTime(valuation.imported_at) : '内置快照'
            }}</span>
          </span>
          <span class="valuation-hint">
            默认采用 CE6 / 0.23456 算法与 SS
            活动计价（含代币折币）。导入一图流“物品价值表”可以更新价值或添加新材料，没有提供的项目保留原值。
          </span>
        </template>
        <!-- 第一次读取时按钮照常显示，只是不可操作，读完后不会从灰色变亮。 -->
        <div class="valuation-actions" :inert="placeholder || undefined">
          <input ref="importInput" type="file" accept=".xlsx" hidden @change="importValues" />
          <n-button
            secondary
            :disabled="!placeholder && (!valuation || settingsBusy || settingsLoading)"
            @click="importInput.click()"
            >导入一图流材料价值</n-button
          >
          <n-button
            quaternary
            :disabled="!placeholder && (!valuation || settingsBusy || settingsLoading)"
            @click="updateSettings('reset')"
            >恢复全部默认值</n-button
          >
          <n-button
            quaternary
            :disabled="!placeholder && (settingsBusy || settingsLoading)"
            @click="loadSettings"
            >重新读取</n-button
          >
        </div>
        <template #extra>
          <details class="valuation-method">
            <summary>默认估值口径</summary>
            <p>
              龙门币按 CE6、钱书按 0.23456 算法；蓝材料按 SS 活动计价，包含代币和龙门币价值。
              扭转醇、轻锰矿、研磨石、RMA70-12 按代币等价龙门币计价。
              绿→蓝按九色鹿因果价值联立计算，蓝→紫用蚀清（18%固定异铁组副产物），紫→金用年／芳汀（20%副产物）。
              紫糖、紫酯保留加工价值。电极单元按 SS 掉率 0.7
              预估，白材料等其他价值沿用所提供计算表。
            </p>
          </details>
          <p class="valuation-credit">
            <a
              class="settings-link"
              href="https://ark.yituliu.cn/material/value"
              target="_blank"
              rel="noopener noreferrer"
              >一图流物品价值表</a
            >
            ·
            <a
              class="settings-link"
              href="https://creativecommons.org/licenses/by-nc/4.0/deed.zh"
              target="_blank"
              rel="noopener noreferrer"
              >CC BY-NC 4.0</a
            >
          </p>
        </template>
      </SettingsRow>
      <SettingsRow
        label="基报收益算法"
        description="基建报表与回收站等效制造站效率使用同一组产物系数。回收站理论收益按固定效率估算，排班演算按实际驻员计算产出次数。"
      >
        <SkeletonField v-if="placeholder" kind="select" width="12em" />
        <n-select
          v-else
          v-model:value="algorithm"
          :options="incomeAlgorithms"
          :consistent-menu-width="false"
          :disabled="!valuation || settingsBusy || settingsLoading"
          aria-label="基报收益算法"
          @update:value="selectAlgorithm"
        />
      </SettingsRow>
      <SettingsRow
        label="产物价值比例"
        description="经验书、赤金和订单相对龙门币的价值。选择自定义算法后才能修改。"
        stacked
      >
        <div class="ratio-fields">
          <label
            v-for="field in [
              { key: 'experience', label: '经验书' },
              { key: 'gold', label: '赤金' },
              { key: 'order', label: '订单' }
            ]"
            :key="field.key"
          >
            <span>{{ field.label }}</span>
            <SkeletonField v-if="placeholder" width="3.5em" :disabled="!skeletonShape.custom" />
            <n-input-number
              v-else
              v-model:value="ratios[field.key]"
              :min="field.key === 'experience' ? 0.000001 : 0"
              :max="1000"
              :disabled="!valuation || settingsBusy || settingsLoading || algorithm !== -1"
              :show-button="false"
              :input-props="{ 'aria-label': `${field.label}价值比例` }"
            />
          </label>
        </div>
      </SettingsRow>
      <SettingsRow label="保存" description="算法和比例需要保存后才会用于报表。">
        <n-button
          type="primary"
          :loading="settingsBusy"
          :disabled="!placeholder && (!valuation || settingsLoading)"
          :inert="placeholder || undefined"
          @click="updateSettings('ratios')"
          >保存收益设置</n-button
        >
        <template v-if="settingsError || settingsMessage" #extra>
          <p v-if="settingsError" class="settings-output settings-output--error" role="alert">
            {{ settingsError }}
          </p>
          <p v-if="settingsMessage" class="settings-output" role="status">{{ settingsMessage }}</p>
        </template>
      </SettingsRow>
    </SettingsGroup>
  </n-spin>
</template>

<style scoped>
.valuation-source {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 12px;
  color: var(--mower-text);
}

.valuation-hint {
  display: block;
  margin-top: 2px;
}

.valuation-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.valuation-method {
  color: var(--mower-text-muted);
  font-size: 12.5px;
  line-height: 1.7;
}

.valuation-method summary {
  width: fit-content;
  cursor: pointer;
  color: var(--mower-text);
}

.valuation-method p {
  margin: 6px 0 0;
}

.valuation-credit {
  margin: 8px 0 0;
  color: var(--mower-text-muted);
  font-size: 12px;
}

.ratio-fields {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 9rem));
  gap: 12px 16px;
}

.ratio-fields label {
  display: grid;
  gap: 6px;
  min-width: 0;
  color: var(--mower-text-muted);
  font-size: 13px;
}

@container settings-group (max-width: 420px) {
  .ratio-fields {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
