import type {MowerShiftModel} from './mowerShiftCycle'
import {validateMowerCoordinationSupport} from './mowerAlphaExhaustSupport'
import {restingThresholdFor} from './mowerOperatorState'
import {projectMowerArrangements} from './mowerObservations'
import type {MowerDependencyReturnAdmission} from './mowerTaskDerivation'
import {mowerForcedWorkGroups} from './mowerBackupGroupTasks'
import {mowerExhaustGroups,mowerPendingExhaustDeparture} from './mowerExhaustPolicy'
import {planMowerExhaustSupport} from './mowerExhaustPlanning'
import {mowerWorkingReplacementAssignments,mowerWorkingReplacementBlocked,mowerSameGroupPrimaryReplacement,mowerRestingBindingGroups,mowerSharedReplacements,normalizeMowerSharedArrangement,mowerArrangementGroupTransitions,commitMowerGroupShifts} from './mowerSharedGroups'
// Port of default plan_solver/resting/_get_resting_plan_legacy/try_reorder.
// Source: c6bdbb292fe7fcd84c6dfb66154a12a1a9bc5b88 (MIT, Copyright 2021 Nano).
import {MowerExitError} from './mowerNativeErrors'
import type {MowerTaskSchedulingOptions} from './mowerTaskScheduling'
import {MowerOperatorState,mowerReplacementCandidates} from './mowerOperatorState'
import {MowerDormState,type MowerSchedulingData} from './mowerSchedulingData'
import {mowerActiveHighRestingCount,mowerAvailableFree,mowerAssignDorm,mowerAssignDormGroup,mowerAverageMood,mowerStandbyCandidates} from './mowerDormAssignment'
import {planMowerMetadata} from './mowerMetadata'
import {mowerArrangementResources} from './mowerDormTasks'
import {mowerDormCandidateMood,mowerDormTaskReservations} from './mowerAlphaCandidates'
import {alphaPosition,alphaRestingTier,alphaSlotTakable,mowerMatchReplacements,alphaPrioritizeRecovery} from './mowerAlphaDorm'
import {MowerTask,MOWER_TASK_TYPES as T,type MowerTaskPlan,type MowerTaskQueue,fromMowerMicros,toMowerMicros} from './mowerTaskQueue'
export interface MowerRestingOptions {
 /** Execution queue owners; parked recovery intents retain identity without reservations. */
 retainedTasks?:readonly MowerTask[]
 requestNames?:readonly string[]
 urgentExhaust?:boolean
 urgentRecoveryPendingSupporters?:ReadonlySet<string>
 dependencyReturn?:MowerDependencyReturnAdmission
 coordinationMoods?:Readonly<Record<string,number>>
 coordinationRates?:(data:MowerSchedulingData)=>import('./mowerReplacementCoordination').MowerCoordinationRates|undefined
 returning?:Set<string>;returningGroups?:Set<string>;tasks?:MowerTask[]
 fiaTargets?:string[];hasActiveMastery?:boolean;isMasteryBusy?:(name:string)=>boolean
 isDormReplacement?:(name:string)=>boolean;onBlocked?:(names:string[])=>void;onException?:(error:unknown)=>void
 reservedNames?:ReadonlySet<string>;reservedSlots?:ReadonlySet<string>;priorityScheduling?:MowerTaskSchedulingOptions
 dormAdmissions?:Map<string,string>
}
/** Unstarted departures retain their intent, not every future recovery destination. */
function retainedRecoveryTasks(options:Pick<MowerRestingOptions,'retainedTasks'|'tasks'>):MowerTask[]{
 return [...options.retainedTasks??options.tasks??[]].filter(task=>task.retainsExecution&&(task.type===T.SHIFT_ON||task.dormRecoveryRestore.length>0||task.arrangementStarted||task.backupShiftActive||task.productShiftLocked))
}
export function mowerGetRestingPlan(data:MowerSchedulingData,names:string[],existingReplacements:string[],plan:MowerTaskPlan,options:MowerRestingOptions={}):boolean {
 if(data.alpha){
  const groups=data.shiftRequestGroups(options.requestNames??names)
  const members=options.requestNames?[...new Set([...names,...groups.flatMap(group=>data.shiftGroupMembers(group))])]:names
  return alphaGetRestingPlan(data,members,existingReplacements,plan,options,groups)
 }
 const dormAgents=names.filter(name=>data.operators[name]!.room.startsWith('dorm'))
 const agents=names.filter(name=>!dormAgents.includes(name)),fia=options.fiaTargets??[]
 agents.sort((a,b)=>{
  const x=data.operators[a]!,y=data.operators[b]!
  return Number(!fia.includes(a))-Number(!fia.includes(b))||Number(['factory','train'].includes(x.currentRoom))-Number(['factory','train'].includes(y.currentRoom))||(x.currentMood(data.nowMicros)-x.lowerLimit)-(y.currentMood(data.nowMicros)-y.lowerLimit)
 })
 agents.push(...dormAgents)
 const replacements:string[]=[],next:MowerTaskPlan={}
 for(const name of agents){
  const op=data.operators[name]!
  if(!data.plan[op.room]||data.getDormByName(name))return false
  const candidate=mowerReplacementCandidates(op,data.operators,data.policy,data.nowMicros).find(candidate=>{
   const target=data.operators[candidate]!
   return !(target.currentRoom&&!target.isResting())&&!data.excludedCandidates.has(candidate)&&!options.isMasteryBusy?.(candidate)&&!existingReplacements.includes(candidate)&&!replacements.includes(candidate)&&!options.isDormReplacement?.(candidate)&&(op.room.startsWith('dorm')||target.currentRoom!==op.room)
  })
  if(candidate===undefined)return false
  if(data.adjustForRunOrders===false&&plan[op.room]&&![candidate,'Current'].includes(plan[op.room]![op.index]!))return false
  replacements.push(candidate);(next[op.room]??=Array(data.plan[op.room]!.length).fill('Current'))[op.index]=candidate
 }
 const resting=agents.filter(name=>!data.operators[name]!.workaholic&&!data.operators[name]!.room.startsWith('dorm'))
 // Selected replacements leave these physical beds in this same arrangement.
 // Reserve the complete incoming group before committing any changes.
 let departing:Set<string>|undefined
 if(data.adjustForRunOrders===false){
  departing=new Set()
  const selected=new Set([...existingReplacements,...replacements])
  for(const [room,row] of Object.entries({...plan,...next})){
   for(let index=0;index<row.length;index++){
    // A committed destination wins, exactly as in the merge below.
    const committed=plan[room]?.[index]
    const name=committed&&committed!=='Current'?committed:next[room]?.[index]??'Current'
    const target=data.operators[name]
    if(selected.has(name)&&target&&(target.currentRoom!==room||target.currentIndex!==index))departing.add(name)
   }
  }
 }
 if(mowerAssignDormGroup(data,resting,undefined,departing)===undefined)return false
 existingReplacements.push(...replacements)
 for(const [room,names] of Object.entries(next)){
  if(!plan[room]){plan[room]=names;continue}
  for(const [index,name] of names.entries())if(plan[room]![index]==='Current'&&name!=='Current')plan[room]![index]=name
 }
 return true
}
function alphaGetRestingPlan(data:MowerSchedulingData,names:string[],existing:string[],plan:MowerTaskPlan,options:MowerRestingOptions,groups:readonly string[]):boolean{
 const retained=mowerDormTaskReservations(data,retainedRecoveryTasks(options))
 options={...options,reservedNames:new Set([...retained.names,...options.reservedNames??[]]),reservedSlots:new Set([...retained.slots,...options.reservedSlots??[]])}
 if(groups.some(group=>mowerForcedWorkGroups(data).has(group)))return false
 if(names.some(name=>data.reservedProductReplacements.has(name)||options.reservedNames?.has(name))||mowerWorkingReplacementBlocked(data,names,plan,groups))return false
 const transitions={...mowerArrangementGroupTransitions(data,plan),...Object.fromEntries(groups.map(group=>[group,true]))}
 const shared=Object.values(data.operators).filter(op=>op.multiGroup),previousState=data.groupShiftState
 const previousBindings=shared.map(op=>({op,group:op.group,replacement:op.replacement}))
 try {
  if(shared.some(op=>op.groupBindings.some(binding=>binding.group in transitions))){
   data.groupShiftState={...previousState}
   commitMowerGroupShifts(data,transitions)
  }
  const agents=[...names].sort((a,b)=>{
   const x=data.operators[a]!,y=data.operators[b]!,fia=options.fiaTargets??[]
   return Number(x.room.startsWith('dorm'))-Number(y.room.startsWith('dorm'))||Number(!fia.includes(a))-Number(!fia.includes(b))||Number(['factory','train'].includes(x.currentRoom))-Number(['factory','train'].includes(y.currentRoom))||(x.currentMood(data.nowMicros)-x.lowerLimit)-(y.currentMood(data.nowMicros)-y.lowerLimit)
  })
  const choices:Record<string,string[]>=Object.fromEntries(Object.entries(mowerWorkingReplacementAssignments(data,names,plan)).filter(([,name])=>data.operators[name]!.multiGroup).map(([owner,name])=>[owner,[name]])),next:MowerTaskPlan={}
  const supersededCovers=new Set(shared.flatMap(op=>{
   const previous=plan[op.room]?.[op.index]
   return previous&&op.groupBindings.some(binding=>binding.group in transitions)&&!mowerSharedReplacements(op,mowerRestingBindingGroups(data,op,transitions)).includes(previous)?[previous]:[]
  }))
  for(const name of agents){
   const op=data.operators[name]!
   if(!data.plan[op.room])return false
   if(!op.multiGroup&&data.getDormByName(name))continue
   const candidates=op.multiGroup?Object.assign(new MowerOperatorState(op),{replacement:mowerSharedReplacements(op,mowerRestingBindingGroups(data,op,transitions))}):op
   if(op.room.startsWith('dorm')&&op.group&&candidates.replacement.includes('Free')){const resident=op.multiGroup?data.dorms.find(b=>b.position[0]===op.room&&b.position[1]===op.index)?.name:undefined;(next[op.room]??=Array(data.plan[op.room]!.length).fill('Current'))[op.index]=resident&&resident!==op.name?resident:'Free';continue}
   choices[name]=mowerReplacementCandidates(candidates,data.operators,data.policy,data.nowMicros).filter(n=>{
    const target=data.operators[n];if(!target)return false
    const inSlot=target.currentRoom===op.room&&target.currentIndex===op.index,sameGroup=op.multiGroup?mowerRestingBindingGroups(data,op,transitions).some(group=>mowerSameGroupPrimaryReplacement(data,op,n,group)):mowerSameGroupPrimaryReplacement(data,op,n),departing=sameGroup&&agents.includes(n)&&target.currentRoom===target.room&&target.currentIndex===target.index
    return (!target.currentRoom||target.isResting()||inSlot||departing)&&(op.room.startsWith('dorm')||inSlot||!data.replacementExhausted(n,candidates))&&!data.excludedCandidates.has(n)&&!options.reservedNames?.has(n)&&!data.reservedProductReplacements.has(n)&&!options.isMasteryBusy?.(n)&&(!existing.includes(n)||supersededCovers.has(n)||plan[op.room]?.[op.index]===n)&&(!options.isDormReplacement?.(n)||inSlot||departing)&&(op.room.startsWith('dorm')||target.currentRoom!==op.room||sameGroup&&agents.includes(n)||inSlot)
   })
  }
  const match=mowerMatchReplacements(choices);if(!match)return false
  for(const [name,cover] of Object.entries(match)){const op=data.operators[name]!,target=data.operators[cover]!;if(!names.includes(name)&&target.currentRoom===op.room&&target.currentIndex===op.index)continue;(next[op.room]??=Array(data.plan[op.room]!.length).fill('Current'))[op.index]=cover}
  const combined=structuredClone(plan);for(const [room,row] of Object.entries(next)){const target=combined[room]??=Array(data.plan[room]!.length).fill('Current');row.forEach((name,index)=>{if(name!=='Current')target[index]=name})}
  if(!normalizeMowerSharedArrangement(data,combined,transitions))return false
  if(Object.values(data.operators).some(op=>op.multiGroup))Object.assign(next,combined)
  const assignedCovers=new Set([...Object.values(match),...Object.values(next).flat()])
  const reservedResting=new Set(options.dormAdmissions?.values())
  const resting=agents.filter(name=>!data.operators[name]!.workaholic&&!data.operators[name]!.room.startsWith('dorm')&&!assignedCovers.has(name)&&!data.getDormByName(name)&&!reservedResting.has(name))
  // Apply selected covers in isolation so their departing beds are available in this shift.
  const allocation=structuredClone(combined)
  for(const [position,name] of options.dormAdmissions??[]){
   const [room,index]=position.split('\0'),row=allocation[room!]??=Array(data.plan[room!]!.length).fill('Current')
   if(['Current','Free'].includes(row[Number(index)]!))row[Number(index)]=name
  }
  const projected=projectMowerArrangements(data,[allocation])
  const projectedAdmissions=mowerAssignDormGroup(projected,resting,new Set(Object.keys(transitions).filter(group=>transitions[group])),undefined,allocation,options.reservedSlots)
  if(projectedAdmissions===undefined)return false
  const admissions=projectedAdmissions.map(bed=>{
   const actual=data.dorms.find(value=>alphaPosition(...value.position)===alphaPosition(...bed.position))!
   actual.name=bed.name;actual.timeMicros=bed.timeMicros
   return actual
  })
  const confirmed=new Map(options.dormAdmissions)
  for(const bed of admissions)confirmed.set(alphaPosition(...bed.position),bed.name)
  if(options.dormAdmissions)for(const [position,name] of confirmed)options.dormAdmissions.set(position,name)
  existing.splice(0,existing.length,...new Set([...existing.filter(name=>!supersededCovers.has(name)),...Object.values(match)]))
  for(const [room,names] of Object.entries(next)){if(!plan[room])plan[room]=names;else names.forEach((name,index)=>{if(name!=='Current'&&(plan[room]![index]==='Current'||data.operators[data.plan[room]?.[index]??'']?.multiGroup))plan[room]![index]=name})}
  return true
 }finally{
  data.groupShiftState=previousState
  for(const {op,group,replacement} of previousBindings){op.group=group;op.replacement=replacement}
 }
}
export function mowerResting(data:MowerSchedulingData,queue:MowerTaskQueue,options:MowerRestingOptions={}):MowerTaskPlan {
 return resting(data,queue,options,false)
}
/** A confirmed ordinary handoff continues with the requesting group's concrete departure. */
export function planMowerOrdinarySupportAdmission(data:MowerSchedulingData,names:readonly string[],options:MowerRestingOptions={}):MowerTaskPlan|undefined {
 const projected=projectMowerArrangements(data,[]),plan:MowerTaskPlan={}
 const members=[...new Set(names.flatMap(name=>{const op=projected.operators[name];return op?.group?projected.shiftGroupMembers(op.group):op?[name]:[]}))]
 // The support projection can release a cover still recorded in an actual dormitory.
 if(!members.length||!mowerGetRestingPlan(projected,members,[],plan,{...options,requestNames:options.requestNames??names,dormAdmissions:new Map(),onBlocked:undefined,isDormReplacement:name=>{const op=projected.operators[name];return !!op&&op.currentRoom.startsWith('dorm')&&projected.dormReplacementForSlot(name,op.currentRoom,op.currentIndex)}}))return
 const reorder=mowerTryReorder(projected,plan,options);if(reorder)Object.assign(plan,reorder)
 return Object.keys(plan).length?plan:undefined
}
/** A return can release the sole cover of a pending exhaust request.
 * Try the full departure, including beds, before and without each available
 * cover. The ordinary pass alone sees these reservations. */
function protectDueExhaust(data:MowerSchedulingData,tasks:MowerTask[],options:MowerRestingOptions):MowerRestingOptions {
 if(!data.alpha)return options
 for(const task of tasks){
  if(task.type!==T.EXHAUST_OFF||task.ordinaryCoordination||!task.coordinationDependencyWait||task.timeMicros>data.nowMicros||Object.keys(task.plan).length)continue
  const origins=task.coordinationRequestNames.length?task.coordinationRequestNames:task.metadata.split(',')
  if(!origins.every(name=>{const op=data.operators[name];return op?.exhaustRequire&&op.currentRoom&&!op.isResting()}))continue
  const members=[...new Set(origins.flatMap(name=>{const op=data.operators[name]!;return op.group?data.shiftGroupMembers(op.group):[name]}))]
  if(mowerPendingExhaustDeparture(data,tasks,members,origins)||tasks.some(t=>t.exhaustSupport&&t.coordinationRequestNames.some(n=>members.includes(n))))continue
  const trial=(reservedNames=options.reservedNames)=>{
   const state=projectMowerArrangements(data,[]),covers:string[]=[]
   const ok=mowerGetRestingPlan(state,[...members],covers,{},{
    ...options,requestNames:origins,dormAdmissions:new Map(),tasks,onBlocked:undefined,reservedNames,
    isDormReplacement:name=>{const op=state.operators[name];return !!op&&op.currentRoom.startsWith('dorm')&&state.dormReplacementForSlot(name,op.currentRoom,op.currentIndex)}
   })
   return ok?covers:undefined
  }
  const names=new Set(options.reservedNames)
  for(const cover of trial()??[]){
   const op=data.operators[cover]!
   if(op.currentRoom&&!op.isResting())continue
   if(!trial(new Set([...options.reservedNames??[],cover])))names.add(cover)
  }
  options={...options,reservedNames:names}
 }
 return options
}

function resting(data:MowerSchedulingData,queue:MowerTaskQueue,options:MowerRestingOptions,metadataPrepared:boolean):MowerTaskPlan {
 options={...options,dormAdmissions:new Map()}
 if(data.policy.experimentalDormLogic)throw new Error('Experimental ordinary resting requires its source port')
 const moods=new Map(Object.values(data.operators).map(op=>[op.name,data.alpha?mowerDormCandidateMood(data,op.name):op.currentMood(data.nowMicros)]))
 const total=Object.values(data.operators).filter(op=>(op.isHigh()||!data.alpha&&!op.currentRoom&&!op.room)&&!op.room.startsWith('dorm')&&!(op.group&&data.canStandby(op))).sort((a,b)=>data.alpha?0:a.currentMood(data.nowMicros)-b.currentMood(data.nowMicros))
 total.sort((a,b)=>Number(moods.get(a.name)===undefined)-Number(moods.get(b.name)===undefined)||((moods.get(a.name)??0)-a.lowerLimit)-((moods.get(b.name)??0)-b.lowerLimit))
 if(!metadataPrepared)planMowerMetadata(data,queue,options.dependencyReturn)
 options=protectDueExhaust(data,queue.tasks,options)
 const current=mowerActiveHighRestingCount(data),effective=data.dorms.filter(b=>data.effectiveFreeSlot(b)).length
 const ideal=mowerAverageMood(data)>data.policy.restingThreshold*data.policy.rescueThreshold?Math.min(4,effective):effective
 const ordinaryRequests:string[]=[],replacements:string[]=[],plan:MowerTaskPlan={},used=new Set<number>(),attempted=new Set<string>();let highDone=false
 const exhaustGroups=mowerExhaustGroups(data),working=mowerForcedWorkGroups(data)
 const eligible = (op: MowerOperatorState) => {
  if (working.has(op.group) || op.workaholic || op.isResting() || data.isStandby(op.name) || [op.room, op.currentRoom].includes('factory') || options.hasActiveMastery && [op.room, op.currentRoom].includes('train')) return false
  if (data.alpha && (op.multiGroup && !op.shiftGroup && !op.independentRest || op.group && !data.isGroupShiftAnchor(op) || data.reservedProductReplacements.has(op.name) || options.returning?.has(op.name) || options.returningGroups?.has(op.group) || op.group && data.group(op.group).some(n => options.returning?.has(n)) || alphaRestingTier(data, op.name) === 7)) return false
  const mood = moods.get(op.name)
  if (mood === undefined || ((data.alpha ? op.customMoodLimit : op.restMoodLimit) ? mood >= op.upperLimit : op.upperLimit - mood < 2)) return false
  const threshold = (op.upperLimit - op.lowerLimit) * restingThresholdFor(op, data.policy) + op.lowerLimit
  return !op.exhaustRequire && (!op.isHigh() || !op.group || !exhaustGroups.has(op.group)) && mood <= (data.alpha && op.customMoodLimit ? threshold : Math.floor(threshold))
 }
 const supportNames=new Set<string>(),supportSlots=new Set<string>()
 const candidates = data.alpha ? total.filter(eligible) : [...total.filter(op=>op.isHigh()),...total.filter(op=>!op.isHigh())]
 for(const op of candidates){
  if (working.has(op.group) || data.alpha && replacements.includes(op.name)) continue
  if(op.isHigh()&&(data.alpha||!op.workshop)){
   const standby=mowerStandbyCandidates(data,op.group?data.group(op.group):[op.name])
   const canPreempt=data.alpha&&alphaRestingTier(data,op.name)<=2&&data.dorms.some(b=>b.name&&alphaRestingTier(data,b.name)>alphaRestingTier(data,op.name)&&alphaSlotTakable(data,b,op.name))
   const groupBed=data.alpha&&op.group&&(data.dorms.some(b=>b.autoFree&&data.operators[data.plan[b.position[0]]?.[b.position[1]]??'']?.group===op.group)||data.groupDorms.some(b=>data.operators[data.plan[b.position[0]]?.[b.position[1]]??'']?.group===op.group))
   if(highDone&&!standby.size&&!canPreempt&&!groupBed)continue
   if(!standby.size&&!canPreempt&&!groupBed&&current+replacements.length>=ideal&&mowerAvailableFree(data)===0){highDone=true;continue}
  }else if(mowerAvailableFree(data,'low')===0)break
  if(op.multiGroup&&!op.shiftGroup&&(!op.independentRest||mowerRestingBindingGroups(data,op).length))continue
  if(!data.alpha && !eligible(op))continue
  if(!op.isHigh()){mowerAssignDorm(data,op.name,used);continue}
  if((data.alpha||data.adjustForRunOrders===false)&&op.group){if(attempted.has(op.group))continue;attempted.add(op.group)}
  const members=op.group?data.shiftGroupMembers(op.group):[op.name]
  if(mowerPendingExhaustDeparture(data,[...new Set([...queue.tasks,...options.tasks??[]])],members,[op.name]))continue
  if(!(data.alpha?alphaGetRestingPlan(data,[...members],replacements,plan,{...options,requestNames:[op.name],tasks:queue.tasks},data.shiftRequestGroups([op.name])):mowerGetRestingPlan(data,[...members],replacements,plan,{...options,tasks:queue.tasks}))){
   options.onBlocked?.(members)
   if(data.alpha&&!queue.tasks.some(task=>task.exhaustSupport&&task.coordinationRequestNames.some(name=>members.includes(name)))){
    const support=planMowerExhaustSupport(data,[...members],{...options,requestNames:[op.name],urgentExhaust:false,dormAdmissions:undefined,
     reservedNames:new Set([...options.reservedNames??[],...replacements,...supportNames,...options.dormAdmissions?.values()??[]]),
     reservedSlots:new Set([...options.reservedSlots??[],...supportSlots,...options.dormAdmissions?.keys()??[]])})
    if(support&&Object.keys(support).length){
     // Later support requests in this pass need distinct covers and slots.
     const resources=mowerArrangementResources(support)
     resources.names.forEach(name=>supportNames.add(name));resources.slots.forEach(slot=>supportSlots.add(slot))
     const task=new MowerTask({type:T.SELF_CORRECTION,plan:support});task.exhaustSupport=true;task.ordinaryCoordination=true;task.coordinationRequestNames=[op.name];task.timeMicros=data.nowMicros;queue.tasks.push(task)
    }
   }
  }else ordinaryRequests.push(op.name)
 }
 if(Object.keys(plan).length){const task=new MowerTask({plan,type:T.SHIFT_OFF});task.ordinaryCoordination=ordinaryRequests.length>0;task.coordinationRequestNames=ordinaryRequests;task.timeMicros=data.nowMicros;queue.tasks.push(task)}
 return plan
}
function standaloneHandoff(task:MowerTask):boolean {
 return task.type===T.SELF_CORRECTION&&task.ordinaryCoordination&&task.exhaustSupport&&task.coordinationRequestNames.length===1&&
  !task.retainsExecution&&!task.arrangementStarted&&!task.backupShiftActive&&!task.productShiftLocked&&!task.backupExplicitSlots.size&&
  !task.backupShiftIntent&&!task.backupGroupRequest&&!task.coordinationAdmissionPlan&&!task.dormRecoveryRestore.length&&!task.urgentRecoveryRequestNames.length
}

// A cover can be claimed by several ordinary requests in one planning pass.
// An in-flight departure may finish another request's entire handoff while
// that request is queued. Only a confirmed move counts, not a matching slot
// in a preview. Recheck the occupants again at dispatch after replanning.
export function mowerCoverMovesCompleted(data:MowerSchedulingData,task:MowerTask,completed:MowerTaskPlan,positions?:Record<string,[string,number]>):boolean {
 if(!standaloneHandoff(task))return false
 let moved=false
 for(const [room,row] of Object.entries(task.plan))for(const [index,name] of row.entries()){
  if(name==='Current')continue
  const cover=data.currentOperator(room,index)
  if(completed[room]?.[index]!==name||room.startsWith('dorm')||!cover||cover.isHigh()||cover.name!==name)return false
  const before=positions?.[name]
  if(positions&&(!before||before[0]===room&&before[1]===index))return false
  moved=true
 }
 return moved
}
/** A newly selected backup can explicitly put a departing cover straight back. */
export function mowerBackupRetainsCover(data:MowerSchedulingData,projected:MowerSchedulingData,model:MowerShiftModel,edits:{room:string;index:number}[]):boolean{
 const conditions=model.select?.(projected).conditions??model.evaluate(projected)
 return conditions.some((active,i)=>active&&!data.planConditions[i]&&edits.some(({room,index})=>{
  const cover=data.currentOperator(room,index)
  return !!cover&&model.explicitTasks?.[i]?.[room]?.[index]===cover.name
 }))
}
/**
 * Moving an occupied cover through an artificial idle state may itself trigger
 * an explicit backup that puts it straight back. Propose one complete shift
 * only when the cover has a unique destination in the requesting group.
 * The ordinary shift preview still owns all admission and execution checks.
 */
export function planMowerConditionalDeparture(data:MowerSchedulingData,task:MowerTask,model:MowerShiftModel,members:string[],options:MowerRestingOptions):MowerTaskPlan|undefined {
 if(!standaloneHandoff(task)||!model.explicitTasks)return
 const edits=Object.entries(task.plan).flatMap(([room,row])=>row.flatMap((name,index)=>name==='Current'?[]:[{room,index,name}]))
 if(!edits.length)return
 const released=projectMowerArrangements(data,[task.plan])
 if(!mowerBackupRetainsCover(data,released,model,edits)||!validateMowerCoordinationSupport(data,task.plan,members,options))return
 const plan=planMowerOrdinarySupportAdmission(released,task.coordinationRequestNames,options)
 if(!plan)return
 for(const {room,index,name} of edits){
  const cover=data.currentOperator(room,index),next=data.operators[name]
  if(room.startsWith('dorm')||!cover||cover.isHigh()||!next||next.isHigh()||next.name===cover.name||next.currentRoom&&!next.isResting())return
  if(plan[room]&&plan[room]![index]!=='Current'||Object.values(plan).some(row=>row.includes(name)))return
  const destinations=Object.entries(plan).flatMap(([room,row])=>row.flatMap((value,i)=>value===cover.name?[{room,i}]:[]))
  if(destinations.length!==1)return
  const destination=destinations[0]!,owner=data.currentOperator(destination.room,destination.i)
  if(!owner||!members.includes(owner.name)||!owner.replacement.includes(cover.name)||destination.room.startsWith('dorm'))return
  ;(plan[room]??=Array(data.plan[room]!.length).fill('Current'))[index]=name
 }
 const together=projectMowerArrangements(data,[plan])
 commitMowerGroupShifts(together,mowerArrangementGroupTransitions(data,plan))
 if(!mowerBackupRetainsCover(data,together,model,edits))return plan
}
export function mowerTryReorder(data:MowerSchedulingData,newPlan:MowerTaskPlan,options:Pick<MowerRestingOptions,'tasks'|'retainedTasks'|'reservedNames'|'reservedSlots'>={}):MowerTaskPlan|undefined {
 const retained=mowerDormTaskReservations(data,retainedRecoveryTasks(options))
 const names=new Set([...retained.names,...options.reservedNames??[]]),slots=new Set([...retained.slots,...options.reservedSlots??[]])
 const protectedBed=(bed:MowerDormState)=>names.has(bed.name)||slots.has(alphaPosition(...bed.position))
 if(data.alpha){
  const assigned=new Set(Object.values(newPlan).flat());for(const bed of data.dorms)if(assigned.has(bed.name)&&!protectedBed(bed))bed.reset()
  const transitions=mowerArrangementGroupTransitions(data,newPlan),active=new Set(Object.keys(transitions).filter(group=>transitions[group])),inactive=new Set(Object.keys(transitions).filter(group=>!transitions[group]))
  const destinations=new Set(data.dorms.filter(b=>data.effectiveFreeSlot(b,inactive,active)&&b.name).map(b=>b.position[0]+'\0'+b.position[1])),result:MowerTaskPlan={}
  for(const bed of data.dorms)if(data.effectiveFreeSlot(bed,inactive,active)&&bed.name&&!protectedBed(bed)){const op=data.operators[bed.name]!,[room,index]=bed.position;if(op.currentRoom!==room||op.currentIndex!==index){(result[room]??=Array(data.plan[room]!.length).fill('Current'))[index]=bed.name;if(data.dynamicDormPosition(op.currentRoom,op.currentIndex)&&!destinations.has(op.currentRoom+'\0'+op.currentIndex))(result[op.currentRoom]??=Array(data.plan[op.currentRoom]!.length).fill('Current'))[op.currentIndex]='Free'}}
  return alphaPrioritizeRecovery(data,result,newPlan,slots,names)
 }
 if(data.policy.experimentalDormLogic)throw new Error('Experimental recovery prioritization requires its source port')
 const assigned=new Set(Object.values(newPlan).flat())
 for(const bed of data.dorms)if(assigned.has(bed.name)&&!protectedBed(bed))bed.reset()
 const dorms=data.dorms.map(b=>new MowerDormState([...b.position],b.name,b.timeMicros,b.autoFree))
 // The room picker converts full-mood non-residents to Free, so moving one by name cannot settle.
 for(const bed of dorms){const op=data.operators[bed.name];if(op&&op.mood>=op.upperLimit&&!op.room.startsWith('dorm')&&!protectedBed(bed))bed.reset()}
 const vip=Object.keys(data.plan).filter(room=>room.startsWith('dorm')).length;if(!vip)return undefined
 const effective=dorms.map((bed,index)=>({bed,index})).filter(({bed})=>data.effectiveFreeSlot(bed)&&!protectedBed(bed)).map(({index})=>index)
 for(const [index,bed] of dorms.entries())if(!effective.includes(index)&&!protectedBed(bed))bed.reset()
 const ranking=(name:string)=>{
  const op=data.operators[name];return op?.isHigh()?op.restingPriority==='high'?'high':op.restingPriority==='standby'?'standby':'normal':'low'
 }
 const priority=data.restingPriorityNames,rank={high:priority.length,normal:priority.length+1,standby:priority.length+2,low:priority.length+3}
 const info=effective.map(index=>({name:dorms[index]!.name,time:dorms[index]!.timeMicros,index}))
 info.sort((a,b)=>{
  const p=(name:string)=>name&&priority.includes(name)?priority.indexOf(name):rank[ranking(name)]
  return p(a.name)-p(b.name)||a.index-b.index
 })
 effective.forEach((index,i)=>{dorms[index]!.name=info[i]!.name;dorms[index]!.timeMicros=info[i]!.time})
 const result:MowerTaskPlan={}
 for(const bed of dorms)if(bed.name&&!protectedBed(bed)){
  const op=data.operators[bed.name]!,[room,index]=bed.position
  if(op.currentRoom!==room||op.currentIndex!==index)(result[room]??=Array(5).fill('Current'))[index]=bed.name
 }
 return result
}
export function planMowerOrdinary(data:MowerSchedulingData,queue:MowerTaskQueue,options:MowerRestingOptions={}):MowerTaskPlan|undefined {
 let plan:MowerTaskPlan={}
 try {
  if(queue.find({type:T.SHIFT_OFF}))return undefined
  planMowerMetadata(data,queue,options.dependencyReturn)
  plan=resting(data,queue,options,!data.alpha)
 }catch(error){
  // Native plan_solver catches every Exception here except MowerExit, then reorders.
  if(error instanceof MowerExitError)throw error
  options.onException?.(error)
 }
 const reorder=mowerTryReorder(data,plan,{...options,retainedTasks:queue.tasks.filter(task=>task.retainsExecution)})
 if(reorder&&Object.keys(reorder).length){
  if(Object.keys(plan).length)for(const [room,names] of Object.entries(reorder)){
   if(!plan[room])plan[room]=names
   else for(const [index,name] of names.entries())if(name!=='Current')plan[room]![index]=name
  }else{const task=new MowerTask({plan:reorder});task.timeMicros=data.nowMicros;queue.tasks.push(task)}
 }
 return plan
}
export function mowerPlanningHasNearTask(data:MowerSchedulingData,queue:MowerTaskQueue,options:MowerTaskSchedulingOptions={}):boolean {return !!queue.find({time:fromMowerMicros(data.nowMicros+toMowerMicros(15/3600)),ignoreRunOrders:(options.adjustForRunOrders??data.adjustForRunOrders)===false})}
