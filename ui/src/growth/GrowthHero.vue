<script setup>
import { tipProps } from '@/utils/hoverTips'
import { publicAsset } from '@/utils/publicAsset'
import { computed } from 'vue'
import { NButton, NIcon, NSwitch } from 'naive-ui'
import AddCircleOutline from '@vicons/ionicons5/es/AddCircleOutline'
import ListOutline from '@vicons/ionicons5/es/ListOutline'
import RefreshOutline from '@vicons/ionicons5/es/RefreshOutline'
import CloudDownloadOutline from '@vicons/ionicons5/es/CloudDownloadOutline'
import HelpText from '@/components/HelpText.vue'
import SessionLink from '@/components/SessionLink.vue'
import { configurationLocation } from '@/configuration/catalog'
import GrowthAvatar from './GrowthAvatar.vue'
import { planStatusLabel } from './growthFormatters'

const props = defineProps({
  totalGoals: { type: Number, default: 0 },
  planCount: { type: Number, default: 0 },
  training: { type: Object, default: null },
  nextUp: { type: Object, default: null },
  operators: { type: Array, default: () => [] },
  autoCrafting: { type: Boolean, default: false },
  masteryState: { type: Object, required: true },
  maaGrowth: { type: Boolean, default: false },
  loading: Boolean,
  syncing: Boolean,
  syncHint: { type: String, default: '' },
  missingKinds: { type: Number, default: 0 },
  readyGoals: { type: Number, default: 0 },
  compact: Boolean,
  // 首次读取时上次的版面：{ training, goals, roster }。给出时说明、当前训练、读数和已拥有干员
  // 都画成同样大小的占位块，读完后内容落在原处。
  placeholder: { type: Object, default: null }
})
const emit = defineEmits([
  'update:autoCrafting',
  'update:autoMastery',
  'update:maaGrowth',
  'add-target',
  'open-plan',
  'refresh',
  'sync'
])
const masteryLocation = configurationLocation('training')

const roster = computed(() => props.operators.filter((op) => op?.name).slice(0, 24))

const targetLevel = computed(() => props.training?.target || 3)
const currentLevel = computed(() => props.training?.rec?.current_level ?? 0)
const totalTime = computed(() => props.training?.totalTime ?? 0)
const trainingStatus = computed(() => props.training?.entry?.status || 'training')
const trainingStatusLabel = computed(() =>
  props.training ? planStatusLabel(trainingStatus.value) : '待命'
)

function formatTime(seconds) {
  if (!seconds) return '—'
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  if (hours > 0 && minutes > 0) return hours + ' 小时 ' + minutes + ' 分'
  if (hours > 0) return hours + ' 小时'
  return (minutes || 1) + ' 分钟'
}

const stateLine = computed(() => {
  if (props.training) {
    const name = props.training.op?.name || '干员'
    const skill = props.training.rec?.skill_name || props.training.entry?.skill_name || '技能'
    if (trainingStatus.value === 'waiting_collect') {
      return name + ' 的「' + skill + '」本阶段训练已完成，等待收取。'
    }
    if (trainingStatus.value === 'arranging') {
      return (
        name +
        ' 的「' +
        skill +
        '」正在安排，目标专' +
        ['', '一', '二', '三'][targetLevel.value] +
        '。'
      )
    }
    return (
      name + ' 正在训练「' + skill + '」，目标专' + ['', '一', '二', '三'][targetLevel.value] + '。'
    )
  }
  if (!props.totalGoals) return '还没有养成目标。从一位干员开始，定下这次要练的方向。'
  if (props.nextUp) {
    return (
      '队列里还有 ' +
      props.totalGoals +
      ' 项，下一项是 ' +
      props.nextUp.name +
      ' 的' +
      props.nextUp.label +
      '。'
    )
  }
  return '队列里还有 ' + props.totalGoals + ' 项目标等待安排。'
})

const syncLabel = computed(() => {
  if (props.syncing) return '正在同步森空岛'
  if (props.syncHint) return props.syncHint
  return '同步森空岛'
})
</script>

<template>
  <section
    class="growth-hero gp-crop"
    :class="{ 'growth-hero--compact': compact }"
    aria-labelledby="growth-hero-title"
  >
    <div
      class="growth-hero__art"
      :style="{ backgroundImage: `url(${publicAsset('/bg.webp')})` }"
      aria-hidden="true"
    />
    <div class="growth-hero__hatch" aria-hidden="true" />

    <div class="growth-hero__grid">
      <div class="growth-hero__lead">
        <span class="gp-kicker growth-hero__kicker">Training dossier · 训练档案</span>
        <h1 id="growth-hero-title" class="growth-hero__title gp-display">
          养成规划<span class="growth-hero__title-mark" aria-hidden="true">/</span>
        </h1>
        <p v-if="placeholder" class="growth-hero__state">
          <span class="skeleton-bone skeleton-text" style="--skeleton-w: 21em" />
        </p>
        <p v-else class="growth-hero__state">{{ stateLine }}</p>

        <div class="growth-hero__actions">
          <n-button class="gp-btn--paper" @click="emit('add-target')">
            <template #icon><n-icon :component="AddCircleOutline" /></template>
            选择养成目标
          </n-button>
          <n-button class="gp-btn--ghost-ink" @click="emit('open-plan')">
            <template #icon><n-icon :component="ListOutline" /></template>
            养成计划
            <span v-if="placeholder?.goals" class="growth-hero__count gp-mono"
              ><span class="skeleton-bone skeleton-text" style="--skeleton-w: 1.2em"
            /></span>
            <span v-else-if="!placeholder && totalGoals" class="growth-hero__count gp-mono">{{
              totalGoals
            }}</span>
          </n-button>
        </div>

        <div class="growth-hero__meta">
          <div class="growth-hero__toggle">
            <n-switch
              class="gp-switch"
              size="small"
              :value="autoCrafting"
              :loading="loading"
              aria-label="自动合成"
              @update:value="emit('update:autoCrafting', $event)"
            />
            <span>自动合成</span>
            <HelpText label="自动合成范围">
              按养成计划自动合成所需材料。关闭后，自动专精和 MAA
              干员培养暂停执行，保留原有勾选，并恢复手动加工配置；重新开启后按原有勾选继续。
            </HelpText>
          </div>
          <div class="growth-hero__toggle">
            <n-switch
              class="gp-switch"
              size="small"
              :value="masteryState.enabled"
              :disabled="masteryState.disabled"
              :loading="loading"
              aria-label="启用技能专精"
              v-bind="tipProps(masteryState.blockedReason || undefined)"
              @update:value="emit('update:autoMastery', $event)"
            />
            <SessionLink :to="masteryLocation">技能专精</SessionLink>
            <HelpText label="技能专精说明">
              须先开启自动合成。推荐先清空排班表中的训练室，或编写专精副表，再开启此功能。开启后，会自动执行已排队的专精。精英化和基础技能升级由旁边的
              MAA 干员培养开关控制，模组仍需手动完成。
            </HelpText>
          </div>
          <div class="growth-hero__toggle">
            <n-switch
              class="gp-switch"
              size="small"
              :value="maaGrowth"
              :disabled="!autoCrafting"
              :loading="loading"
              aria-label="MAA 干员培养"
              @update:value="emit('update:maaGrowth', $event)"
            />
            <span>MAA 干员培养</span>
            <HelpText label="MAA 干员培养范围">
              须先开启自动合成，默认关闭。开启后，Mower 在成品材料、龙门币和所需作战记录齐全时调用
              MAA 完成计划中的精英化和基础技能升级；基础技能 7 级须先精一。缺少双芯片时由 Mower
              优先借用没有“用尽”驻员的制造站，再选最快完成当前产物的设施；全部都有“用尽”驻员时沿用最快完成的选择。
              按职业统一制造，整批结束后恢复原产物，不换干员。合成和专精仍由 Mower
              执行。芯片组和其他材料齐全、助剂不足且采购凭证足够时，通过 MAA
              统一兑换所需缺口，每个消耗 90
              采购凭证；制造后逐个干员培养。晋升后继续提升等级及模组仍需手动完成。
            </HelpText>
          </div>
          <span class="growth-hero__meta-sep" aria-hidden="true" />
          <button type="button" class="growth-hero__sync" :disabled="syncing" @click="emit('sync')">
            <n-icon :component="CloudDownloadOutline" />
            {{ syncLabel }}
          </button>
          <button
            type="button"
            class="growth-hero__sync"
            :disabled="loading"
            @click="emit('refresh')"
          >
            <n-icon :component="RefreshOutline" />
            刷新
          </button>
        </div>
      </div>

      <aside class="growth-hero__current" aria-label="当前训练">
        <div class="growth-hero__current-head">
          <span class="gp-kicker growth-hero__current-kicker">Current training</span>
          <span v-if="placeholder" class="gp-stamp growth-hero__stamp gp-stamp--ink"
            ><span><span class="skeleton-bone skeleton-text" style="--skeleton-w: 2.4em" /></span
          ></span>
          <span
            v-else
            class="gp-stamp growth-hero__stamp"
            :class="training ? 'gp-stamp--warn' : 'gp-stamp--ink'"
            >{{ trainingStatusLabel }}</span
          >
        </div>

        <template v-if="placeholder?.training">
          <div class="growth-hero__current-body">
            <span class="skeleton-bone growth-hero__avatar-placeholder" />
            <div class="growth-hero__current-who">
              <h2><span class="skeleton-bone skeleton-text" style="--skeleton-w: 3.5em" /></h2>
              <p class="growth-hero__current-skill">
                <span class="skeleton-bone skeleton-text" style="--skeleton-w: 9em" />
              </p>
              <p class="growth-hero__current-sub">
                <span class="skeleton-bone skeleton-text" style="--skeleton-w: 4em" />
              </p>
            </div>
          </div>
          <div class="growth-hero__track">
            <div v-for="label in ['专一', '专二', '专三']" :key="label" class="growth-hero__seg">
              <i aria-hidden="true" />
              <span>{{ label }}</span>
            </div>
          </div>
        </template>

        <template v-else-if="placeholder">
          <div class="growth-hero__idle">
            <div class="growth-hero__idle-mark gp-display" aria-hidden="true">W</div>
            <div>
              <h2><span class="skeleton-bone skeleton-text" style="--skeleton-w: 5em" /></h2>
              <p class="growth-hero__current-sub">
                <span class="skeleton-bone skeleton-text" style="--skeleton-w: 12em" />
              </p>
            </div>
          </div>
          <n-button class="gp-btn--ghost-ink growth-hero__idle-action" size="small" inert>
            安排训练
          </n-button>
        </template>

        <template v-else-if="training">
          <div class="growth-hero__current-body">
            <GrowthAvatar :name="training.op?.name" :rarity="training.op?.rarity" :size="76" />
            <div class="growth-hero__current-who">
              <h2>{{ training.op?.name || training.entry?.name }}</h2>
              <p class="growth-hero__current-skill">
                {{ training.rec?.skill_name || training.entry?.skill_name }}
                <span class="gp-mono">→ 专{{ ['', '一', '二', '三'][targetLevel] }}</span>
              </p>
              <p class="growth-hero__current-sub">
                <template v-if="totalTime">预计 {{ formatTime(totalTime) }} · </template>还剩
                {{ Math.max(0, targetLevel - currentLevel) }} 级
              </p>
            </div>
          </div>
          <div
            class="growth-hero__track"
            role="img"
            :aria-label="'专精进度：当前专' + currentLevel + '，目标专' + targetLevel"
          >
            <div
              v-for="level in 3"
              :key="level"
              class="growth-hero__seg"
              :class="{
                'is-done': level <= currentLevel,
                'is-next': level === currentLevel + 1 && level <= targetLevel
              }"
            >
              <i aria-hidden="true" />
              <span>{{ ['专一', '专二', '专三'][level - 1] }}</span>
            </div>
          </div>
        </template>

        <template v-else>
          <div class="growth-hero__idle">
            <div class="growth-hero__idle-mark gp-display" aria-hidden="true">W</div>
            <div>
              <h2>训练室空闲</h2>
              <p v-if="nextUp" class="growth-hero__current-sub">
                下一项 · {{ nextUp.name }} · {{ nextUp.label }}
              </p>
              <p v-else class="growth-hero__current-sub">从右侧「养成计划」安排下一项训练。</p>
            </div>
          </div>
          <n-button
            class="gp-btn--ghost-ink growth-hero__idle-action"
            size="small"
            @click="emit('open-plan')"
          >
            安排训练
          </n-button>
        </template>

        <dl class="growth-hero__readout">
          <div>
            <dt>目标</dt>
            <dd class="gp-num">
              <span
                v-if="placeholder"
                class="skeleton-bone skeleton-text"
                style="--skeleton-w: 1em"
              />
              <template v-else>{{ totalGoals }}</template>
            </dd>
          </div>
          <div>
            <dt>材料备齐</dt>
            <dd class="gp-num">
              <span
                v-if="placeholder"
                class="skeleton-bone skeleton-text"
                style="--skeleton-w: 1em"
              />
              <template v-else>{{ readyGoals }}</template>
            </dd>
          </div>
          <div>
            <dt>缺口</dt>
            <dd class="gp-num" :class="{ 'is-signal': !placeholder && missingKinds > 0 }">
              <span
                v-if="placeholder"
                class="skeleton-bone skeleton-text"
                style="--skeleton-w: 1em"
              />
              <template v-else>{{ missingKinds }}</template>
            </dd>
          </div>
        </dl>
      </aside>
    </div>

    <div v-if="placeholder?.roster" class="growth-hero__roster" aria-hidden="true">
      <span class="growth-hero__roster-label gp-mono"
        >OWNED <span class="skeleton-bone skeleton-text" style="--skeleton-w: 1.4em"
      /></span>
      <div class="growth-hero__roster-strip">
        <span
          v-for="index in placeholder.roster"
          :key="index"
          class="skeleton-bone growth-hero__roster-placeholder"
        />
      </div>
    </div>
    <div v-else-if="roster.length" class="growth-hero__roster" aria-label="已拥有的干员">
      <span class="growth-hero__roster-label gp-mono">OWNED {{ operators.length }}</span>
      <div class="growth-hero__roster-strip" aria-hidden="true">
        <GrowthAvatar
          v-for="op in roster"
          :key="op.char_id || op.name"
          :name="op.name"
          :rarity="op.rarity"
          :size="26"
        />
      </div>
    </div>
  </section>
</template>

<style scoped>
.growth-hero--compact {
  padding: 22px 26px 24px;
}

.growth-hero--compact .growth-hero__title {
  margin-top: 10px;
  font-size: clamp(32px, 3.4vw, 40px);
}

.growth-hero--compact .growth-hero__state {
  margin-top: 8px;
  font-size: 13px;
}

.growth-hero--compact .growth-hero__actions {
  margin-top: 14px;
}

.growth-hero--compact .growth-hero__meta {
  padding-top: 14px;
  margin-top: 12px;
  border-top: 1px solid var(--gp-hair-on-ink);
}

.growth-hero--compact .growth-hero__grid {
  grid-template-columns: minmax(0, 1fr);
  gap: 0;
}

.growth-hero--compact .growth-hero__current,
.growth-hero--compact .growth-hero__roster {
  display: none;
}

.growth-hero {
  position: relative;
  overflow: hidden;
  isolation: isolate;
  border-radius: calc(26px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: var(--gp-ink-panel);
  color: var(--gp-paper-on-ink);
  padding: 30px 32px 0;
}

.growth-hero__art {
  position: absolute;
  inset: -12% -6% -12% auto;
  width: 66%;
  background-size: cover;
  background-position: 52% 30%;
  filter: grayscale(1) contrast(1.05) brightness(0.82);
  mix-blend-mode: luminosity;
  opacity: 0.42;
  z-index: -2;
  mask-image: linear-gradient(90deg, transparent 0%, #000 42%, #000 100%);
  pointer-events: none;
}

.growth-hero__hatch {
  position: absolute;
  top: -40px;
  right: -40px;
  width: 40%;
  height: 70%;
  background-image: repeating-linear-gradient(
    135deg,
    rgba(244, 240, 229, 0.06) 0 1px,
    transparent 1px 10px
  );
  mask-image: linear-gradient(215deg, #000 10%, transparent 68%);
  z-index: -1;
  pointer-events: none;
}

.growth-hero__grid {
  position: relative;
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(320px, 400px);
  gap: 36px;
  align-items: start;
}

.growth-hero__lead {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  padding-bottom: 26px;
  min-width: 0;
}

.growth-hero__kicker {
  color: var(--gp-muted-on-ink);
}

.growth-hero__title {
  margin: 18px 0 0;
  font-size: clamp(44px, 5.4vw, 72px);
  font-weight: 700;
  letter-spacing: -0.035em;
  line-height: 0.94;
}

.growth-hero__title-mark {
  display: inline-block;
  margin-left: 6px;
  color: var(--gp-accent-on-ink);
  font-weight: 400;
  transform: skewX(-12deg);
}

.growth-hero__state {
  margin: 16px 0 0;
  max-width: 30em;
  font-size: 16px;
  line-height: 1.6;
  color: var(--gp-muted-on-ink);
}

.growth-hero__actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 22px;
}

.growth-hero__count {
  margin-left: 8px;
  padding: 0 6px;
  border-radius: calc(4px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: rgba(244, 240, 229, 0.14);
  font-size: 11px;
  line-height: 18px;
}

.growth-hero__meta {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: auto;
  padding-top: 26px;
  color: var(--gp-muted-on-ink);
  font-size: 12px;
}

.growth-hero__toggle {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--gp-paper-on-ink);
  font-weight: 600;
}

.growth-hero__toggle a {
  color: inherit;
  text-decoration: underline;
  text-underline-offset: 3px;
}

.growth-hero__meta-sep {
  width: 1px;
  height: 16px;
  background: var(--gp-hair-on-ink);
}

.growth-hero__sync {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 2px;
  border: 0;
  background: none;
  color: var(--gp-muted-on-ink);
  font: inherit;
  cursor: pointer;
  border-radius: calc(4px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  transition: color 160ms var(--gp-ease);
}

.growth-hero__sync:hover:not(:disabled) {
  color: var(--gp-paper-on-ink);
}

.growth-hero__sync:disabled {
  opacity: 0.6;
  cursor: default;
}

.growth-hero__sync:focus-visible {
  outline: 2px solid var(--gp-accent-on-ink);
  outline-offset: 2px;
}

/* 当前训练板 */
.growth-hero__current {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-height: 234px;
  padding: 18px 20px;
  border: 1px solid var(--gp-hair-on-ink);
  border-radius: calc(18px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: linear-gradient(155deg, rgba(244, 240, 229, 0.075), rgba(244, 240, 229, 0.025));
  backdrop-filter: blur(2px);
}

.growth-hero__current-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.growth-hero__current-kicker {
  color: var(--gp-muted-on-ink);
}

.growth-hero__stamp {
  color: var(--gp-accent-on-ink);
  border-color: currentColor;
  transform: rotate(2deg);
}

.growth-hero__current-body {
  display: flex;
  align-items: center;
  gap: 16px;
  min-width: 0;
}

.growth-hero__current-who {
  min-width: 0;
}

.growth-hero__current-who h2 {
  margin: 0;
  font-size: 24px;
  font-weight: 700;
  letter-spacing: -0.02em;
  line-height: 1.15;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.growth-hero__current-skill {
  margin: 6px 0 0;
  color: var(--gp-paper-on-ink);
  font-size: 13.5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.growth-hero__current-skill .gp-mono {
  color: var(--gp-accent-on-ink);
}

.growth-hero__current-sub {
  margin: 5px 0 0;
  color: var(--gp-muted-on-ink);
  font-size: 12px;
  line-height: 1.5;
}

.growth-hero__track {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
}

.growth-hero__seg {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 11px;
  color: var(--gp-muted-on-ink);
}

.growth-hero__seg i {
  display: block;
  height: 5px;
  border-radius: 999px;
  background: rgba(244, 240, 229, 0.14);
}

.growth-hero__seg.is-done i {
  background: var(--gp-accent-on-ink);
}

.growth-hero__seg.is-next i {
  background: repeating-linear-gradient(
    90deg,
    var(--gp-accent-on-ink) 0 6px,
    rgba(244, 240, 229, 0.14) 6px 10px
  );
}

.growth-hero__seg.is-done span,
.growth-hero__seg.is-next span {
  color: var(--gp-paper-on-ink);
}

.growth-hero__idle {
  display: flex;
  align-items: center;
  gap: 16px;
  min-height: 96px;
}

.growth-hero__idle h2 {
  margin: 0;
  font-size: 21px;
  font-weight: 700;
}

.growth-hero__idle-mark {
  display: grid;
  place-items: center;
  width: 64px;
  height: 64px;
  flex: none;
  border: 1px dashed var(--gp-hair-on-ink);
  border-radius: calc(12px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  color: var(--gp-muted-on-ink);
  font-size: 28px;
}

.growth-hero__idle-action {
  align-self: flex-start;
}

.growth-hero__readout {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
  margin: auto 0 0;
  padding-top: 14px;
  border-top: 1px solid var(--gp-hair-on-ink);
}

.growth-hero__readout dt {
  color: var(--gp-muted-on-ink);
  font-size: 11px;
  letter-spacing: 0.04em;
}

.growth-hero__readout dd {
  margin: 2px 0 0;
  font-size: 26px;
  color: var(--gp-paper-on-ink);
}

.growth-hero__readout dd.is-signal {
  color: #f0a58d;
}

/* 干员剪影条 */
.growth-hero__roster {
  position: relative;
  display: flex;
  align-items: center;
  gap: 16px;
  margin-top: 8px;
  padding: 14px 0 16px;
  border-top: 1px solid var(--gp-hair-on-ink);
  overflow: hidden;
}

.growth-hero__roster-label {
  flex: none;
  font-size: 10px;
  letter-spacing: 0.14em;
  color: var(--gp-muted-on-ink);
}

.growth-hero {
  --skeleton-color: color-mix(in srgb, var(--gp-paper-on-ink) 12%, transparent);
  --skeleton-sheen: color-mix(in srgb, var(--gp-paper-on-ink) 10%, transparent);
}

.growth-hero__avatar-placeholder {
  width: 76px;
  height: 76px;
  border-radius: calc(10px * var(--mower-corner-scale));
}

.growth-hero__roster-placeholder {
  width: 26px;
  height: 26px;
  border-radius: calc(6px * var(--mower-corner-scale));
}

.growth-hero__roster-strip {
  display: flex;
  gap: 6px;
  min-width: 0;
  mask-image: linear-gradient(90deg, #000 0%, #000 86%, transparent 100%);
}

.growth-hero__roster-strip :deep(.growth-avatar) {
  border-radius: calc(6px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  flex: none;
}

@media (max-width: 1080px) {
  .growth-hero {
    padding: 24px 24px 0;
  }
  .growth-hero__grid {
    grid-template-columns: 1fr;
    gap: 22px;
  }
  .growth-hero__current {
    min-height: 0;
  }
  .growth-hero__lead {
    padding-bottom: 0;
  }
  .growth-hero__meta {
    padding-top: 18px;
  }
}

@media (max-width: 620px) {
  .growth-hero {
    padding: 18px 16px 0;
    border-radius: calc(20px * var(--mower-corner-scale));
    corner-shape: var(--mower-corner-shape);
  }
  .growth-hero__title {
    font-size: 40px;
  }
  .growth-hero__roster {
    display: none;
  }
  .growth-hero__current {
    padding: 14px 15px;
    gap: 12px;
    border-radius: calc(14px * var(--mower-corner-scale));
    corner-shape: var(--mower-corner-shape);
  }
  .growth-hero__readout dd {
    font-size: 22px;
  }
  .growth-hero__lead {
    padding-bottom: 18px;
  }
  .growth-hero__state {
    font-size: 14.5px;
  }
  .growth-hero__art {
    width: 120%;
    opacity: 0.3;
  }
  .growth-hero__readout dd {
    font-size: 22px;
  }
  .growth-hero__roster-strip :deep(.growth-avatar:nth-child(n + 13)) {
    display: none;
  }
}
</style>
