<script setup>
import RecruitStars from './RecruitStars.vue'
import { computed, ref } from 'vue'
import RecruitDrawer from './RecruitDrawer.vue'
import RecruitAccount from './RecruitAccount.vue'
import { DASH, countText, itemIconUrl, rangeText, number } from './format'

const props = defineProps({
  stats: { type: Object, required: true },
  account: { type: Object, default: null },
  accountLoading: Boolean,
  accountError: { type: String, default: '' },
  expanded: Boolean
})
const emit = defineEmits(['bind-account', 'clear-account', 'update:expanded'])
const rewards = computed(() => props.stats.rewards)
const coverage = computed(() => rewards.value?.coverage)
const brokenImages = ref(new Set())

const CERT_RULES = [
  { tier: 2, first: '黄票 ×1', dup: '绿票 ×1', token: '绿票 ×1' },
  { tier: 3, first: '黄票 ×1', dup: '绿票 ×5', token: '绿票 ×5' },
  { tier: 4, first: '黄票 ×1', dup: '绿票 ×30', token: '黄票 ×1' },
  { tier: 5, first: '黄票 ×1', dup: '黄票 ×5', later: '黄票 ×8', token: '黄票 ×5' },
  { tier: 6, first: '黄票 ×1', dup: '黄票 ×10', later: '黄票 ×15', token: '黄票 ×10' }
]

function certText(range) {
  const text = rangeText(range)
  return text === DASH ? '未记录' : text
}

const certificates = [
  { key: 'yellow', name: '高级凭证' },
  { key: 'green', name: '资质凭证' }
]
const tokenValue = computed(() => rewards.value?.certificates?.token_value || null)
const tokenAvailable = computed(
  () =>
    Number.isInteger(tokenValue.value?.eligible_results) && tokenValue.value.eligible_results > 0
)

function imageBroken(key) {
  return brokenImages.value.has(key)
}

function markBroken(key) {
  if (!key || brokenImages.value.has(key)) return
  brokenImages.value = new Set([...brokenImages.value, key])
}
</script>
<template>
  <section class="ledger rc-panel" aria-labelledby="ledger-title">
    <header class="ledger__head rc-panel-head">
      <h2 id="ledger-title">凭证估算</h2>

      <span v-if="rewards?.account_bound && coverage" class="rc-note"
        >{{ countText(coverage.results) }} 条结果</span
      >
      <button
        class="rc-link"
        type="button"
        aria-haspopup="dialog"
        :aria-expanded="expanded"
        @click="emit('update:expanded', true)"
      >
        账号与规则
      </button>
    </header>
    <div class="ledger__certs">
      <template v-if="rewards?.account_bound">
        <div v-for="item in certificates" :key="item.key" class="cert">
          <img
            v-if="!imageBroken(item.name)"
            :src="itemIconUrl(item.name)"
            alt=""
            @error="markBroken(item.name)"
          />
          <div>
            <span>{{ item.name }}</span>
            <strong>{{ certText(rewards.certificates?.[item.key]) }}</strong>
          </div>
        </div>
        <div v-if="tokenAvailable" class="exchange">
          <span>信物可兑换（另计）</span>
          <div class="exchange__values">
            <strong v-for="item in certificates" :key="item.key">
              <img
                v-if="!imageBroken(item.name)"
                :src="itemIconUrl(item.name)"
                :alt="item.name"
                @error="markBroken(item.name)"
              />
              <span v-else>{{ item.name }}</span>
              {{ number(tokenValue[item.key]) }}
            </strong>
          </div>
        </div>
      </template>
      <p v-else-if="account?.binding" class="rc-note">
        {{ accountLoading ? '正在读取凭证明细…' : '所选范围内暂无此账号的凭证明细。' }}
      </p>
      <p v-else class="rc-note">绑定森空岛账号后，可估算今后每次公招获得的黄票和绿票。</p>
    </div>
    <RecruitDrawer
      :show="expanded"
      title="统计账号与凭证规则"
      :width="620"
      @close="emit('update:expanded', false)"
    >
      <div class="ledger__body">
        <div>
          <h3>统计账号</h3>
          <RecruitAccount
            :account="account"
            :loading="accountLoading"
            :error="accountError"
            @bind-account="emit('bind-account', $event)"
            @clear-account="emit('clear-account')"
          />
          <template v-if="rewards?.account_bound && coverage">
            <h3>凭证估算范围</h3>
            <p>
              所选范围内，当前账号有 {{ countText(coverage.results) }} 条招募结果。其中
              {{ countText(coverage.exact_certificate_results) }} 条能确定凭证数量，{{
                countText(coverage.uncertain_certificate_results)
              }}
              条只能估算范围。
            </p>
            <p v-if="coverage.unattributed_results">
              另有 {{ countText(coverage.unattributed_results) }} 条招募结果未绑定账号，未计入估算。
            </p>
            <p v-if="tokenAvailable">
              有 {{ number(tokenValue.eligible_results) }}
              次重复获得满潜干员。信物可兑换的凭证另计，实际兑换数量未知。
            </p>
          </template>
        </div>
        <div>
          <h3 id="certificate-rules">凭证获取规则</h3>
          <table class="rules" aria-labelledby="certificate-rules">
            <thead>
              <tr>
                <th scope="col">星级</th>
                <th scope="col">首次获得</th>
                <th scope="col">第 2–6 次</th>
                <th scope="col">第 7 次起</th>
                <th scope="col">信物兑换</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in CERT_RULES" :key="row.tier">
                <th scope="row">
                  <template v-if="row.tier === 2"><RecruitStars :stars="1" />–</template
                  ><RecruitStars :stars="row.tier" />
                </th>
                <td>{{ row.first }}</td>
                <td>{{ row.dup }}</td>
                <td>{{ row.later ?? row.dup }}</td>
                <td>{{ row.token }}</td>
              </tr>
            </tbody>
          </table>
          <p class="rc-note">
            同一名干员通过标准寻访和公开招募获得的次数合并计算。干员满潜后，多余的信物可兑换凭证。
          </p>
        </div>
      </div>
    </RecruitDrawer>
  </section>
</template>
<style scoped>
.ledger {
  container: ledger / inline-size;
  display: flex;
  flex-direction: column;
}
.ledger__certs {
  display: grid;
  grid-template-columns: minmax(0, 0.85fr) minmax(0, 1.15fr);
  gap: 16px 12px;
  align-items: center;
  padding: 4px var(--rc-panel-pad) var(--rc-panel-pad);
}
.ledger__certs > p {
  margin: 0;
  grid-column: 1/-1;
}
.cert,
.exchange__values,
.exchange strong {
  display: flex;
  align-items: center;
}
.cert {
  gap: clamp(6px, 1.2cqi, 16px);
}
.cert img {
  flex: none;
  width: clamp(42px, 8cqi, 66px);
}
.cert div,
.exchange {
  display: grid;
  gap: 4px;
  min-width: 0;
}
.ledger__certs span {
  font-size: 13px;
  color: var(--rc-muted);
}
.ledger__certs strong {
  font:
    650 clamp(20px, 3.4cqi, 28px)/1.25 'Segoe UI',
    Arial,
    sans-serif;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.02em;
  overflow-wrap: anywhere;
}
.exchange {
  grid-column: 1/-1;
}
.exchange__values {
  flex-wrap: wrap;
  gap: 4px clamp(14px, 2.5cqi, 34px);
}
.exchange strong {
  gap: 6px;
}
.exchange img {
  width: clamp(25px, 4.25cqi, 35px);
  flex: none;
}
.ledger__body {
  display: grid;
  gap: 18px;
}
.ledger__body h3 {
  margin: 0 0 10px;
  font-size: 15px;
}
.ledger__body p {
  margin: 10px 0;
  line-height: 1.7;
  text-wrap: pretty;
}
.ledger__body p + h3,
.ledger__body .account + h3 {
  margin-top: 20px;
}
.rules {
  width: 100%;
  border-collapse: collapse;
  text-align: left;
}
.rules th,
.rules td {
  padding: 12px var(--rc-pad);
  font-size: 13px;
}
.rules thead th {
  font-weight: 550;
  color: var(--rc-muted);
  background: var(--rc-fill);
}
.rules tbody th {
  --star-size: 14px;
  font-weight: 600;
}
.rules tr + tr > * {
  border-top: 1px solid var(--rc-line);
}
@container ledger (min-width:720px) {
  .ledger__certs:has(.exchange) {
    grid-template-columns: minmax(0, 0.9fr) minmax(0, 1.15fr) minmax(0, 1fr);
  }
  .exchange {
    grid-column: auto;
  }
}
@container ledger (min-width:420px) and (max-width:719px) {
  .exchange {
    display: flex;
    align-items: center;
    gap: 16px;
  }
}
@container ledger (max-width:419px) {
  .ledger__certs {
    grid-template-columns: minmax(0, 1fr);
    gap: 14px;
  }
  .cert {
    gap: 12px;
  }
  .cert div {
    flex: 1;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
  }
  .exchange {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 6px;
  }
  .exchange strong {
    font-size: 18px;
    gap: 4px;
  }
}
@container recruit-page (max-width:520px) {
  .rules th,
  .rules td {
    padding: 10px 2px;
    font-size: 12px;
  }
}
</style>
