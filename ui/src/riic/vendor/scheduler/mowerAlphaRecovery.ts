import {toMowerMicros} from './mowerTaskQueue'
import {hasObservedFullMood,restingThresholdFor} from './mowerOperatorState'
import {projectMowerArrangements} from './mowerObservations'
import {mowerForcedWorkGroups,mowerHeldRestGroups} from './mowerBackupGroupTasks'
import {mowerRestingBindingGroups} from './mowerSharedGroups'
import {mowerGroupRecoveryDeadline,mowerRecoveryMoodComplete,mowerReturningMood} from './mowerGroupRecovery'
import {mowerExhaustGroups} from './mowerExhaustPolicy'
import {alphaPosition,alphaRestingTier} from './mowerAlphaDorm'
import type {MowerDormBatch} from './mowerDormTasks'
import type {MowerSchedulingData,MowerDormState} from './mowerSchedulingData'

/**
 * A bed already full on arrival cannot time a rest. The ordinary lead can
 * also send a newly resting group back before its last confirmed return.
 * If another member still meets the ordinary rest threshold, retain the
 * current clock without its lead. Only a completed clock needs another bed.
 * Explicit and gap waits are handled separately.
 */
function guardedOrdinaryDeadline(data:MowerSchedulingData,group:string,nearest:MowerDormState,ordinary:MowerDormState[]):number|undefined {
 const now=data.nowMicros,lead=toMowerMicros(8/60),due=nearest.timeMicros!,clock=data.operators[nearest.name]!
 if(due-now>lead||clock.restMoodLimit||clock.moodIsPrediction||clock.currentRoom!==nearest.position[0]||clock.currentIndex!==nearest.position[1])return
 const fullOnArrival=due===now&&clock.timeStampMicros===now&&clock.mood>=clock.upperLimit
 const last=data.recentShiftOnByRestUnit.get('group:'+group)
 if(!fullOnArrival&&(last===undefined||last>now||last<due-lead||clock.timeStampMicros===undefined||last>clock.timeStampMicros))return
 if(mowerForcedWorkGroups(data).has(group)||mowerExhaustGroups(data).has(group))return
 const future=ordinary.filter(bed=>{
  const op=data.operators[bed.name]!
  return bed.timeMicros!==undefined&&bed.timeMicros-now>lead&&op.currentRoom===bed.position[0]&&op.currentIndex===bed.position[1]&&data.isGroupShiftAnchor(op,group)
 })
 if(!future.some(bed=>{
  const op=data.operators[bed.name]!,mood=mowerReturningMood(data,op)
  if(mood===undefined||op.independentRest||op.room==='factory'||op.room==='train'||data.busyRestingNames.has(op.name)||data.reservedProductReplacements.has(op.name)||alphaRestingTier(data,op.name)===7)return false
  const line=op.lowerLimit+(op.upperLimit-op.lowerLimit)*restingThresholdFor(op,data.policy)
  return op.customMoodLimit?mood<op.upperLimit&&mood<=line:op.upperLimit-mood>=2&&mood<=Math.floor(line)
 }))return
 if(due>now)return due
 const priority=future.filter(b=>data.operators[b.name]!.restingPriority==='high')
 return Math.min(...(priority.length?priority:future).map(b=>b.timeMicros!))
}

/** Releasing a completed bed can immediately command the same group back to work. */
function releaseForcesReturn(data:MowerSchedulingData,bed:MowerDormState):boolean{
 const [room,index]=bed.position,op=data.operators[bed.name]!
 if(!data.evaluateBackup||!hasObservedFullMood(op)||!data.backupExplicitTasks.some((task,i)=>data.planConditions[i]&&task[room]?.[index]===op.name))return false
 const row=Array(data.plan[room]!.length).fill('Current');row[index]='Free'
 const released=projectMowerArrangements(data,[{[room]:row}])
 return data.evaluateBackup(released).some((active,i)=>active&&!data.planConditions[i]&&data.backupExplicitTasks[i]?.[op.room]?.[op.index]===op.name)
}

/** Shared physical return policy for metadata and ordinary-recall forecasts. */
export function mowerAlphaRecoveryBatches(actual:MowerSchedulingData,data:MowerSchedulingData,excluded:{names:ReadonlySet<string>;groups:ReadonlySet<string>;slots:ReadonlySet<string>}={names:new Set(),groups:new Set(),slots:new Set()}):{batches:MowerDormBatch[];free:MowerDormState[]} {
 const {names,groups,slots}=excluded,now=data.nowMicros
 const waitingForActualGroup=(name:string)=>{const op=actual.operators[name];return !!op?.independentRest&&mowerRestingBindingGroups(actual,op).length>0}
 const grouped=new Map<string,MowerDormState[]>(),free:MowerDormState[]=[]
 for(const bed of data.allDorms()){
  const op=data.operators[bed.name]
  if(!op||!data.groupDorms.includes(bed)&&!data.effectiveFreeSlot(bed)||names.has(op.name)||groups.has(op.group)||slots.has(alphaPosition(...bed.position)))continue
  if(!waitingForActualGroup(op.name)&&(!op.multiGroup||op.independentRest||!!op.shiftGroup)&&(!op.group||data.isGroupShiftAnchor(op)||op.isHigh()&&!op.workaholic&&!op.room.startsWith('dorm')&&data.groupRecoveryFullMembers[op.group]?.includes(op.name)))grouped.set(op.group,[...(grouped.get(op.group)??[]),bed])
  if(data.dorms.includes(bed)&&!op.restMoodLimit&&!data.skipIdleDormRelease(op.name))free.push(bed)
 }
 const batches=new Map<number,MowerDormBatch>(),onTime:MowerDormBatch[]=[]
 const add=(time:number,beds:MowerDormState[],full:boolean)=>{const previous=batches.get(time);if(previous){previous.dorms.push(...beds);previous.restInFull=!!(previous.restInFull||full)}else batches.set(time,{timeMicros:time,dorms:[...beds],restInFull:full})}
 const held=mowerHeldRestGroups(data)
 for(const [group,beds] of grouped){
  if(held.has(group))continue
  const primaries=beds.filter(b=>(!data.operators[b.name]!.multiGroup||data.operators[b.name]!.independentRest||!!data.operators[b.name]!.shiftGroup)&&data.operators[b.name]!.isHigh())
  const priority=primaries.filter(b=>data.operators[b.name]!.restingPriority==='high'),ordinary=primaries.filter(b=>data.operators[b.name]!.restingPriority!=='standby')
  const high=group?(priority.length?priority:ordinary.length?ordinary:primaries.filter(b=>!data.canStandby(data.operators[b.name]!))):primaries
  if(group){
   const recovery=mowerGroupRecoveryDeadline(data,group)
   if(data.groupRecoveryFullMembers[group]&&data.groupIsResting(group)&&actual.groupIsResting(group)){actual.groupRecoveryFullMembers[group]=[...data.groupRecoveryFullMembers[group]!];if(data.groupRecoveryReturnMicros[group]!==undefined)actual.groupRecoveryReturnMicros[group]=data.groupRecoveryReturnMicros[group]!}
   if(recovery.requiredNames.length||recovery.timeMicros!==undefined){
    if(recovery.timeMicros!==undefined)add(recovery.timeMicros,high.length?high:beds.filter(b=>data.operators[b.name]!.isHigh()),true)
    continue
   }
   const nearest=high.filter(b=>b.timeMicros!==undefined).sort((a,b)=>a.timeMicros!-b.timeMicros!)[0]
   if(nearest){
    const deadline=guardedOrdinaryDeadline(data,group,nearest,ordinary)
    if(actual!==data&&nearest.timeMicros===now&&deadline!==undefined&&deadline>now&&releaseForcesReturn(data,nearest)){
     const index=free.indexOf(nearest)
     if(index>=0)free.splice(index,1)
    }
    if(deadline===nearest.timeMicros)onTime.push({timeMicros:nearest.timeMicros!,dorms:high,restInFull:false,skipReturnLead:true})
    else add(deadline??nearest.timeMicros!,high,false)
   }
  }
  if(high.length&&!group)for(const b of high){const op=data.operators[b.name]!,completed=mowerRecoveryMoodComplete(data,op);if(b.timeMicros!==undefined||completed)add(completed?now:b.timeMicros!,[b],op.restInFull)}
 }
 return {batches:[...batches.values(),...onTime],free}
}
