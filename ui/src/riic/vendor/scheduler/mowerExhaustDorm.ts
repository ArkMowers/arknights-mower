// The queue may dispatch a higher priority return between computing an
// exhaust departure and entering its first room. Only its generated sleeper
// moves may be refreshed. All normal previews still run on the same task.
import { planMowerOrdinarySupportAdmission, type MowerRestingOptions } from './mowerOrdinaryPlanning'
import type { MowerSchedulingData } from './mowerSchedulingData'
import { MOWER_TASK_TYPES as T, type MowerTask, type MowerTaskPlan } from './mowerTaskQueue'

function generatedDeparture(task: MowerTask) {
  return task.type === T.SHIFT_OFF && task.coordinationRequestNames.length > 0 &&
    !task.exhaustSupport &&
    !task.arrangementStarted && !task.backupShiftActive && !task.productShiftLocked &&
    !task.backupExplicitSlots.size && !task.backupGroupRequest && !task.backupShiftIntent &&
    !task.backupShiftConditions && !task.dormRecoveryRestore.length &&
    !task.urgentRecoveryReservedNames.length && !task.urgentRecoveryReservedSlots.length &&
    !task.urgentRecoveryRequestNames.length && task.arrangementRetryRoom === undefined &&
    task.arrangementRetryDueMicros === undefined && !task.strictMoodLimit
}

function ownsArrangement(task: MowerTask, other: MowerTask) {
  if (other === task) return false
  // A resumed request may use independent beds alongside an unstarted ordinary
  // departure. Its reserved people and slots are still checked on the new plan.
  if (task.executionRetained && other.retainsExecution &&
      other.ordinaryCoordination && generatedDeparture(other)) return false
  return other.retainsExecution || other.arrangementStarted || other.backupShiftActive ||
    other.productShiftLocked || other.backupExplicitSlots.size ||
    other.dormRecoveryRestore.length || other.urgentRecoveryReservedNames.length ||
    other.urgentRecoveryReservedSlots.length ||
    (other.type === T.SHIFT_OFF && Object.keys(other.plan).length)
}

function dormNames(plan: MowerTaskPlan) {
  return Object.entries(plan).flatMap(([room, row]) => room.startsWith('dorm') ? row : [])
}

function work(plan: MowerTaskPlan) {
  return JSON.stringify(Object.entries(plan).filter(([room]) => !room.startsWith('dorm')))
}

export function rememberExhaustDorm(data: MowerSchedulingData, task: MowerTask, members: string[]) {
  if (!generatedDeparture(task) || task.ordinaryCoordination || task.retainsExecution) return
  const sleepers = dormNames(task.plan).filter(name =>
    !members.includes(name) && data.operators[name]?.isResting())
  if (!sleepers.length) return
  task.exhaustDormProposal = {
    plan: JSON.stringify(task.plan),
    origins: [...task.coordinationRequestNames], members: [...members], sleepers
  }
}

export function refreshExhaustDorm(
  data: MowerSchedulingData, task: MowerTask, options: () => MowerRestingOptions
) {
  const saved = task.exhaustDormProposal
  if (!saved || !generatedDeparture(task) || task.ordinaryCoordination || task.executionFailure ||
      saved.plan !== JSON.stringify(task.plan) ||
      JSON.stringify(task.coordinationRequestNames) !== JSON.stringify(saved.origins) ||
      !saved.sleepers.some(name => {
        const op = data.operators[name]
        return op?.currentRoom && !op.isResting()
      })) return
  const members = [...new Set(saved.origins.flatMap(name => {
    const op = data.operators[name]
    return op?.group ? data.shiftGroupMembers(op.group) : op ? [name] : []
  }))]
  if (JSON.stringify(members) !== JSON.stringify(saved.members)) return
  const context = options()
  if (context.tasks?.some(other => ownsArrangement(task, other))) return
  const fresh = planMowerOrdinarySupportAdmission(data, saved.origins, {
    ...context, urgentExhaust: true, onBlocked: undefined
  })
  if (!fresh || work(task.plan) !== work(fresh)) return
  for (const [room, row] of Object.entries(fresh)) {
    if (row.some((name, index) => name !== 'Current' && (
      context.reservedSlots?.has(room + '\0' + index) ||
      context.reservedNames?.has(name) ||
      context.reservedNames?.has(data.currentOperator(room, index)?.name ?? '')
    ))) return
  }
  const before = dormNames(task.plan), after = dormNames(fresh)
  if (members.some(name => before.includes(name) !== after.includes(name))) return
  if (after.some(name => !['Current','Free',''].includes(name) &&
      !members.includes(name) && !data.operators[name]?.isResting())) return
  return fresh
}
