import {mowerFreeSelectionReady} from './mowerArrangementRetry'
import {mowerPendingRecoveryTasks} from './mowerPreviewRecoveryWait'
import {prepareMowerCorrectionRecovery,refreshMowerDerivedCorrection} from './mowerCorrection'
import {mowerCompletedOrdinaryRestRequest,reconcileMowerRetainedRecovery} from './mowerRetainedRecovery'
// Port of base_schedule task failure snapshots, Mower alpha 3ad69f15 (MIT).
import {addMowerExhaustDependencies,mowerReplacementReservations} from './mowerReplacementCoordination'
import {MOWER_TASK_TYPES as T} from './mowerTaskQueue'
import type {MowerOperatorState} from './mowerOperatorState'
import type {RuntimeState} from './rosterRuntime'
import type {MowerSchedulingData} from './mowerSchedulingData'
import type {MowerTask,MowerTaskQueue} from './mowerTaskQueue'
import {mowerArrangementGroupTransitions,mowerRestingBindingGroups,mowerSharedReplacements} from './mowerSharedGroups'
import {mowerBackupRetentionFingerprint} from './mowerBackupRetention'

export interface MowerTaskFailureSnapshot {
 intent:string
 observations:Record<string,[string,number,number|null]>
}

// Cheap positive comparison. A miss falls back to the original snapshot
// serialization (including key enumeration and numeric normalization).
function sameObservations(operators:readonly MowerOperatorState[],observedRooms:ReadonlySet<string>,names:ReadonlySet<string>,previous:MowerTaskFailureSnapshot['observations'],keys:readonly string[]):boolean{
 let index=0
 for(const op of operators){
  if(!names.has(op.name)&&!observedRooms.has(op.currentRoom))continue
  if(keys[index++]!==op.name)return false
  const row=previous[op.name]
  if(row?.length!==3||row[0]!==op.currentRoom||row[1]!==op.currentIndex||row[2]!==(op.moodIsPrediction?null:op.timeStampMicros??null))return false
 }
 return index===keys.length
}

// Only the simulator owns these freshly compiled plans. Seal the full tree
// (including binding lists) once before using identity as evidence. Other
// callers may edit in place and always compare the serialized plan.
type SourcePlan=NonNullable<RuntimeState['config']['mowerSourcePlan']>
const simulationPlans=new WeakMap<RuntimeState,WeakSet<object>>()
export function enableMowerFailurePlanReuse(state:RuntimeState):void{
 simulationPlans.set(state,new WeakSet())
}
function freezeSource(value:object,seen:WeakSet<object>):void{
 if(seen.has(value))return
 seen.add(value)
 for(const child of Object.values(value))if(child&&typeof child==='object')freezeSource(child,seen)
 Object.freeze(value)
}
const knownPlans=new WeakMap<MowerTaskFailureSnapshot,{signature:string;plan:SourcePlan;rooms:string[];intent:string}>()
function snapshot(state:RuntimeState,data:MowerSchedulingData,task:MowerTask,rooms:readonly string[],observationNames:readonly string[]=[],previous?:MowerTaskFailureSnapshot):MowerTaskFailureSnapshot {
 // A prediction replacing a measurement does not constitute new evidence.
 const keys=previous&&Object.keys(previous.observations)
 if(previous&&keys)for(const name of keys)if(data.operators[name]?.moodIsPrediction)previous.observations[name]![2]=null
 const pending=state.mowerSource?mowerPendingRecoveryTasks(state.mowerSource).filter(other=>other!==task):[]
 if(task.backupRetentionWait)return {intent:JSON.stringify([task.plan,task.metadata,mowerBackupRetentionFingerprint(data,pending,task.backupRetentionWait.names,state.mowerShiftModel?.select?.(data))]),observations:{}}
 const operators=Object.values(data.operators)
 const names=new Set([...Object.values(task.plan).flat(),...observationNames])
 if(task.type===T.EXHAUST_OFF)addMowerExhaustDependencies(data,operators,task,names)
 const reservations=mowerReplacementReservations(data,pending)
 const transitions={...mowerArrangementGroupTransitions(data,task.plan),...task.groupShiftTransitions}
 // A rejected normalization leaves implicit shared rooms out of task.plan.
 // Track only those followers and the covers required by their resting bindings.
 const observedRooms=new Set(rooms)
 const shared=operators.filter(op=>data.alpha&&op.multiGroup&&(op.index<(task.plan[op.room]?.length??0)||op.groupBindings.some(binding=>binding.group in transitions))).map(op=>{
  const groups=mowerRestingBindingGroups(data,op,transitions),replacements=groups.length?mowerSharedReplacements(op,groups):[]
  names.add(op.name);replacements.forEach(name=>names.add(name))
  return [op.name,op.room,op.index,groups,replacements]
 })
 const correctionGroups=task.derivedCorrection&&task.type===T.SELF_CORRECTION?new Set(Object.entries(task.plan).flatMap(([room,row])=>row.flatMap((name,index)=>name==='Current'?[]:[name,data.plan[room]?.[index]]).flatMap(name=>{const op=name?data.operators[name]:undefined;return op?[op.group,...op.groupBindings.map(binding=>binding.group)]:[]})).filter(Boolean)):new Set<string>()
 // The production getter builds all room products on each read.
 // Follow same-time switches by taking one fresh view per comparison.
 const products=rooms.length?state.mowerFacilityProducts:undefined
 const signature={plan:task.plan,metadata:task.metadata,completedRequests:task.coordinationCompletedRequestNames??[],backupGroupTasks:data.backupGroupTasks.filter((_,i)=>data.planConditions[i]),
   backupRetentionAdmissions:task.backupRetentionAdmissions.map(name=>[name,data.freeRoomExcluded(name),data.operators[name]?.room]),
   correctionGroups:[...correctionGroups].sort().map(group=>[group,data.groupIsResting(group)]),
   effectivePlan:undefined as Record<string,unknown>|undefined,
   products:Object.fromEntries(rooms.map(room=>[room,products?.[room]??null])),
   shared,
   eligibility:[...names].sort().map(name=>[name,data.busyRestingNames.has(name),data.excludedCandidates.has(name),reservations.reservedNames.has(name)]),
   reservedSlots:[...reservations.reservedSlots].filter(slot=>observedRooms.has(slot.split('\0')[0]!)).sort(),
  }
 const plan=state.config.mowerSourcePlan
 const cached=previous&&knownPlans.get(previous)
 if(cached&&keys&&cached.plan===plan&&cached.intent===previous.intent&&cached.rooms.length===rooms.length&&
    cached.rooms.every((name,i)=>name===rooms[i])&&cached.signature===JSON.stringify(signature)&&
    sameObservations(operators,observedRooms,names,previous.observations,keys))return previous
 const plans=!previous&&task.type===T.EXHAUST_OFF&&plan&&rooms.length?simulationPlans.get(state):undefined
 const stamp=plans&&JSON.stringify(signature)
 signature.effectivePlan=Object.fromEntries(rooms.map(room=>[room,plan?.[room]]))
 const intent=JSON.stringify(signature)
 if(previous&&keys&&previous.intent===intent&&sameObservations(operators,observedRooms,names,previous.observations,keys))return previous
 const result:MowerTaskFailureSnapshot={intent,observations:Object.fromEntries(operators.filter(op=>names.has(op.name)||observedRooms.has(op.currentRoom)).map(op=>
   [op.name,[op.currentRoom,op.currentIndex,op.moodIsPrediction?null:op.timeStampMicros??null]])),
 }
 if(plans&&plan&&stamp){
  freezeSource(plan,plans)
  knownPlans.set(result,{signature:stamp,plan,rooms:[...rooms],intent})
 }
 return result
}

/** Retain remaining work and its deadline; only the dispatch view is suspended. */
export function retainMowerFailedTask(state:RuntimeState,data:MowerSchedulingData,task:MowerTask,reason:string,rooms=Object.keys(task.plan),kind?:'resource-wait',observationNames:readonly string[]=[]):void {
 task.executionFailure={...(kind?{kind}:{}),reason,rooms:[...rooms],...(observationNames.length?{observationNames:[...observationNames]}:{}),snapshot:snapshot(state,data,task,rooms,observationNames)}
}

/** Clock/prediction changes cannot admit an exhausted failure. */
export function resumeMowerFailedTasks(state:RuntimeState,data:MowerSchedulingData,queue:MowerTaskQueue):boolean {
 let changed=false
 for(const task of [...queue.tasks]){
  const failure=task.executionFailure
  if(!failure)continue
  if(mowerCompletedOrdinaryRestRequest(data,task)){queue.consume(task);changed=true;continue}
  if(task.workingReplacementCheck)continue
  if(failure.freeSelection){
   if(!mowerFreeSelectionReady(state,data,task))continue
   delete task.executionFailure;task.coordinationDependencyWait=false;task.executionRetained=true;changed=true
   continue
  }
  if((failure.reason.startsWith('组员尚未确认回满心情')||failure.reason.startsWith('需要回满的主班心情尚未满足要求'))&&prepareMowerCorrectionRecovery(data,task,mowerPendingRecoveryTasks({queue,waitingRecovery:state.mowerSource?.waitingRecovery}))){
   delete task.executionFailure;task.coordinationDependencyWait=false;task.executionRetained=false;changed=true
   continue
  }
  reconcileMowerRetainedRecovery(data,task)
  const current=snapshot(state,data,task,failure.rooms,failure.observationNames,failure.snapshot)
  if(current===failure.snapshot||current.intent===failure.snapshot.intent&&JSON.stringify(current.observations)===JSON.stringify(failure.snapshot.observations))continue
  refreshMowerDerivedCorrection(data,task,mowerPendingRecoveryTasks({queue,waitingRecovery:state.mowerSource?.waitingRecovery}))
  delete task.executionFailure;task.coordinationDependencyWait=false;task.executionRetained=true;changed=true
 }
 return changed
}
