import { createIncomeSegmentRecorder, timelineSamples } from './incomeSegments'
import { packIncomeResult } from './incomeTransfer'
import { incomeManufacturingCosts } from './incomeManufacturingCosts'
import { runCalculationBridge } from './vendor/workbench/calculationBridge'
import { incomeRequest } from './income'
import { incomeEventLog } from './incomeLogs'
import { incomeFailureMessage } from './incomeDiagnostics'
import { incomeOrderDistribution } from './incomeOrders'
import { createRecruitmentObservation } from './incomeRecruitment'
import { createClueObservation } from './incomeClues'
import { createDormRecoveryObservation } from './incomeDormRecovery'
import { incomeStability } from './incomeStability'
import { calculateIncomeSanity } from './incomeSanity'
import { buildTimelineData } from './vendor/workbench/timeline/timelineModel'
import { MOWER_FIAMMETTA_INITIAL_MORALE } from './vendor/scheduler/mowerInitialMorale'
import {
  revision,
  mowerReference,
  mowerCheckedRevision,
  schedulingSync
} from './vendor/source.json'

export function calculateIncome(plan, settings, onProgress, recorder) {
  const { workspace, options } = incomeRequest(plan, settings)
  if (recorder) options.simulationOptions.recordSegment = recorder.record
  const recruitment = createRecruitmentObservation(settings.warmupDays * 24)
  const dormRecovery = createDormRecoveryObservation(settings.warmupDays * 24)
  const clues = createClueObservation(
    settings.warmupDays * 24,
    options.simulationOptions.operatorInventory
  )
  options.simulationOptions.observeInterval = (config, start, end, workHours, evaluation) => {
    recruitment.observe(config, start, end)
    clues.observe(config, start, end, workHours)
    dormRecovery.observe(config, start, end, evaluation)
  }
  const result = runCalculationBridge(
    workspace,
    options,
    (p) =>
      onProgress?.({
        label: `${p.phase === 'warmup' ? '预热' : '统计'} ${(p.phase === 'warmup'
          ? p.elapsedHours
          : p.elapsedHours - p.warmupHours
        ).toFixed(
          1
        )} / ${p.phase === 'warmup' ? p.warmupHours : p.totalHours - p.warmupHours} 小时`,
        fraction: Math.min(0.99, p.elapsedHours / p.totalHours),
        activity: p.activity
      }),
    'summary'
  )
  const simulation = result.simulationReport
  const diagnostics = [...(result.validation?.issues ?? []), ...(simulation?.diagnostics ?? [])]
    .slice(0, 200)
    .map((d) => ({
      code: d.code,
      severity: d.severity,
      message:
        (d.code === 'MOWER_CLUE_OBSERVATION_MODEL'
          ? '线索产量按交流固定开启计算；调度侧 Party Time 仍为空，不执行线索待办及交流任务。'
          : d.message) +
        (d.code === 'FINITE_INVENTORY_MODEL' && settings.allowMaterialDebt
          ? ' 本次允许原材料亏空，负数表示材料缺口；外源补入不计收益。'
          : '')
    }))
  if (!result.success || !result.report)
    return {
      success: false,
      error: incomeFailureMessage(result, diagnostics, settings),
      diagnostics
    }
  const days = simulation.observedHours / 24
  const production = simulation.production
  const manufacturingCosts = incomeManufacturingCosts(simulation)
  const expected = production.assumptions.expectationMode && production.expected
  const netLmd =
    expected || production.assumptions.outputMode === 'potential'
      ? result.report.summary.orderLmd - manufacturingCosts.lmdConsumed
      : ((production.sample.net.lmd ?? 0) - (production.sample.external?.lmd ?? 0)) / days
  const summary = {
    ...result.report.summary,
    netLmd,
    recruitmentCount: recruitment.result(!!expected).completed / days,
    clueCount: clues.result(!!expected).completed / days,
    ...manufacturingCosts,
    recycleCount: (expected?.recycleCount ?? production.recycle?.sampleCompletedItems ?? 0) / days
  }
  if (settings.weightMode === 'sanity')
    summary.sanity = calculateIncomeSanity(summary, settings.sanityValuation, simulation)
  let timeline = simulation
  let stability
  if (recorder) {
    const packet = recorder.finish()
    const endpoints = []
    const segments = timelineSamples(packet, simulation.assumptions.warmupHours, endpoints)
    stability = incomeStability({ ...simulation, segments })
    timeline = { ...simulation, segments: endpoints }
    simulation.segments = packet
  } else stability = incomeStability(simulation)
  return {
    success: true,
    stability,
    initialConditions: { fiammettaMorale: MOWER_FIAMMETTA_INITIAL_MORALE },
    modelProvenance: {
      timingModel: production.assumptions.timingModel,
      ...(production.assumptions.droneAllocationModel
        ? { droneAllocationModel: production.assumptions.droneAllocationModel }
        : {}),
      calculatorBaseRevision: revision,
      calculatorSyncRevision: schedulingSync.calculatorRevision,
      mowerBaseReference: mowerReference,
      mowerCheckedRevision: mowerCheckedRevision,
      moodControlStrategyVersion: simulation.assumptions.moodControlStrategyVersion,
      predictiveMoodControl: simulation.assumptions.predictiveMoodControl,
      ordinaryRecallHorizon: 'ordinary-return-v1'
    },
    eventLog: incomeEventLog(simulation),
    orderDistribution: incomeOrderDistribution(simulation),
    simulationReport: simulation,
    timelineData: buildTimelineData(timeline),
    resources: production.sample,
    droneRooms: [
      ...new Set(
        production.events
          .filter((e) => e.roomId && /(?:^|-)drone$/.test(e.type) && e.amount > 0)
          .map((e) => e.roomId)
      )
    ],
    clueExchangeMode: 'always-on',
    dormRecovery: dormRecovery.result(simulation.observedHours),
    summary,
    diagnostics,
    observedHours: simulation.observedHours,
    rooms: simulation.rooms.map((r) => ({
      roomId: r.roomId,
      averageEfficiencyPercent: r.averageEfficiencyPercent,
      occupiedHours: r.occupiedHours
    })),
    assumptions: simulation.assumptions,
    inventoryMode: simulation.production?.assumptions.inventoryMode,
    goldInventory: {
      initial: simulation.production?.ledger.initial.gold ?? 0,
      sampleOpening: simulation.production?.sample.opening.gold ?? 0,
      closing: simulation.production?.sample.closing.gold ?? 0
    }
  }
}

if (typeof self !== 'undefined' && typeof document === 'undefined') {
  self.onmessage = ({ data }) => {
    try {
      self.postMessage({ type: 'progress', progress: { label: '正在准备旧版模拟', fraction: 0 } })
      const result = calculateIncome(
        data.plan,
        data.settings,
        (progress) => self.postMessage({ type: 'progress', progress }),
        createIncomeSegmentRecorder()
      )
      const transfers = packIncomeResult(result)
      self.postMessage({ type: 'complete', result }, transfers)
    } catch (error) {
      self.postMessage({ type: 'error', error: error.message || String(error) })
    }
  }
}
