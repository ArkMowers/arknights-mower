import {mowerCoordinationReturn} from './mowerCoordinationReturn'
import {mowerForcedGroupCoverReservations,mowerHeldRestGroups} from './mowerBackupGroupTasks'
import {mowerDormCandidateMood} from './mowerSchedulingMood'
import {mowerReservationOwners,mowerUrgentRecallBlocked} from './mowerUrgentRecovery'
import {alphaPosition,mowerMatchReplacements} from './mowerAlphaDorm'
import {mowerGroupRecoveryWorkers,mowerRecoveryMoodComplete,mowerRecoveryReady} from './mowerGroupRecovery'
import {hasObservedFullMood,mowerReplacementCandidates,rescueMoodThreshold,MowerOperatorState} from './mowerOperatorState'
import {projectMowerArrangements} from './mowerObservations'
import type {MowerRestingOptions} from './mowerOrdinaryPlanning'
import type {MowerSchedulingData} from './mowerSchedulingData'
import {mowerRestingBindingGroups,mowerSharedReplacements,mowerSameGroupPrimaryReplacement} from './mowerSharedGroups'
import {MowerTask,type MowerTaskPlan} from './mowerTaskQueue'

export interface MowerCoordinationRates {work:Readonly<Record<string,number>>;recovery:Readonly<Record<string,number>>}
function replacements(data:MowerSchedulingData,op:MowerOperatorState,required:ReadonlySet<string>=new Set(),requestNames:readonly string[]=[...required]):string[]{
 if(!op.multiGroup)return op.replacement
 const transitions=Object.fromEntries(data.shiftRequestGroups(requestNames).map(group=>[group,true]))
 return mowerSharedReplacements(op,mowerRestingBindingGroups(data,op,transitions))
}
/** Keep the native same-group primary exception; unrelated primaries remain unavailable. */
export function mowerCoordinationPrimaryReplacement(data:MowerSchedulingData,owner:MowerOperatorState,name:string,required:ReadonlySet<string>,requestNames:readonly string[]=[...required]):boolean {
 const transitions=Object.fromEntries(data.shiftRequestGroups(requestNames).map(group=>[group,true]))
 return (owner.multiGroup?mowerRestingBindingGroups(data,owner,transitions):[owner.group]).some(group=>mowerSameGroupPrimaryReplacement(data,owner,name,group))
}
function eligible(data:MowerSchedulingData,name:string,owner:MowerOperatorState,options:MowerRestingOptions,required:ReadonlySet<string>=new Set()):boolean {
 const cover=data.operators[name]
 return !!cover&&(!mowerForcedGroupCoverReservations(data).names.has(name)||cover.currentRoom===owner.room&&cover.currentIndex===owner.index)&&(!cover.isHigh()||mowerCoordinationPrimaryReplacement(data,owner,name,required,options.requestNames))&&!data.busyRestingNames.has(name)&&!options.reservedNames?.has(name)&&!data.reservedProductReplacements.has(name)&&!data.excludedCandidates.has(name)&&!options.isMasteryBusy?.(name)&&!data.dormReplacementForSlot(name,cover.currentRoom,cover.currentIndex)&&!options.reservedSlots?.has(alphaPosition(cover.currentRoom,cover.currentIndex))&&(owner.room.startsWith('dorm')||!data.replacementExhausted(name,owner))
}
function coveredOwner(data:MowerSchedulingData,name:string):MowerOperatorState|undefined {
 const cover=data.operators[name]
 if(!cover?.currentRoom||cover.isResting()||cover.currentRoom==='train')return
 const owner=data.operators[data.plan[cover.currentRoom]?.[cover.currentIndex]??'']
 if(owner&&owner.name!==name&&(!owner.currentRoom||owner.isResting())&&!data.busyRestingNames.has(owner.name))return owner
}
/** Find the resting owner that can release a cover through confirmed primary swaps.
 * A working primary is never recalled by this lookup: its occupied source slot
 * must belong to a configured same-group replacement, and that dependency is
 * followed until a resting/idle owner can complete the existing group return. */
export function mowerReplacementRecallOwner(data:MowerSchedulingData,name:string,options:MowerRestingOptions={}):MowerOperatorState|undefined {
 const visited=new Set<string>(),protectedNames=new Set([...data.busyRestingNames,...data.reservedProductReplacements,...options.reservedNames??[]])
 const slots=new Set([...data.reservedProductBeds.keys(),...options.reservedSlots??[]])
 let cover=data.operators[name]
 while(cover?.currentRoom&&!cover.isResting()&&cover.currentRoom!=='train'){
  if(visited.has(cover.name)||protectedNames.has(cover.name)||options.isMasteryBusy?.(cover.name)||slots.has(alphaPosition(cover.currentRoom,cover.currentIndex)))return
  visited.add(cover.name)
  const owner=data.operators[data.plan[cover.currentRoom]?.[cover.currentIndex]??'']
  if(!owner||owner.name===cover.name||protectedNames.has(owner.name)||options.isMasteryBusy?.(owner.name))return
  const resting=!owner.currentRoom||owner.isResting()
  if((visited.size>1||!resting)&&!replacements(data,owner).includes(cover.name))return
  if(resting)return owner
  const sourceOwner=data.operators[data.plan[owner.currentRoom]?.[owner.currentIndex]??'']
  if(!sourceOwner||!mowerSameGroupPrimaryReplacement(data,sourceOwner,owner.name))return
  cover=owner
 }
}
/** Include every resting owner reached through a shared cover, not only the first conflict. */
export function planMowerReplacementHandoff(data:MowerSchedulingData,candidates:string[],options:MowerRestingOptions={}):MowerTaskPlan|undefined {
 const required=new Set(candidates),owners=new Map<string,MowerOperatorState>(),choices:Record<string,string[]>={}
 const visit=(name:string):void=>{
  if(owners.has(name))return
  const owner=data.operators[name];if(!owner||!data.plan[owner.room]||options.reservedNames?.has(name)||options.reservedSlots?.has(alphaPosition(owner.room,owner.index)))return
  owners.set(name,owner)
  const raw=replacements(data,owner,required,options.requestNames)
  if(owner.room.startsWith('dorm')&&raw.includes('Free')){choices[name]=[];return}
  const ranked=mowerReplacementCandidates(new MowerOperatorState({...owner,replacement:raw}),data.operators,data.policy,data.nowMicros)
  choices[name]=ranked.filter(cover=>{
   const sameGroup=mowerCoordinationPrimaryReplacement(data,owner,cover,required,options.requestNames)
   if(required.has(cover)&&!sameGroup||!eligible(data,cover,owner,options,required))return false
   const worker=data.operators[cover]!
   if(!worker.currentRoom||worker.isResting()||sameGroup&&required.has(cover)&&worker.currentRoom===worker.room&&worker.currentIndex===worker.index)return true
   const occupant=coveredOwner(data,cover)
   if(!occupant||options.reservedSlots?.has(alphaPosition(occupant.room,occupant.index))||!replacements(data,occupant,required,options.requestNames).includes(cover))return false
   visit(occupant.name);return true
  })
 }
 candidates.forEach(visit)
 // Existing owners keep their preferred choices unless a constrained requester needs them.
 const ordered=Object.fromEntries([...owners].filter(([,op])=>!(op.room.startsWith('dorm')&&replacements(data,op,required,options.requestNames).includes('Free'))).sort(([a],[b])=>Number(required.has(a))-Number(required.has(b))).map(([name])=>[name,choices[name]!]))
 if(candidates.some(name=>!owners.has(name)))return
 const matching=mowerMatchReplacements(ordered)
 if(!matching)return
 const plan:MowerTaskPlan={}
 for(const [name,cover] of Object.entries(matching))if(!required.has(name)){
  const owner=owners.get(name)!
  if(data.currentOperator(owner.room,owner.index)?.name!==cover)(plan[owner.room]??=Array(data.plan[owner.room]!.length).fill('Current'))[owner.index]=cover
 }
 return plan
}
/** Restore preferences from the effective plan only; never move a working preferred cover. */
export function planMowerPreferredReplacementRestore(data:MowerSchedulingData,protectedNames:ReadonlySet<string>=new Set(),protectedSlots:ReadonlySet<string>=new Set()):MowerTaskPlan {
 const plan:MowerTaskPlan={};let state=data,changed=true
 while(changed){
  changed=false
  for(const owner of Object.values(state.operators)){
   if(!owner.isHigh()||owner.room.startsWith('dorm')||owner.currentRoom&&!owner.isResting()||protectedNames.has(owner.name)||state.busyRestingNames.has(owner.name)||protectedSlots.has(alphaPosition(owner.room,owner.index)))continue
   const current=state.currentOperator(owner.room,owner.index),ordered=replacements(state,owner),index=current?ordered.indexOf(current.name):-1
   if(index<=0||!current||protectedNames.has(current.name)||!eligible(state,current.name,owner,{}))continue
   const preferred=ordered.slice(0,index).find(name=>!protectedNames.has(name)&&eligible(state,name,owner,{reservedSlots:protectedSlots})&&(!state.operators[name]!.currentRoom||state.operators[name]!.isResting()&&(mowerDormCandidateMood(state,name)??-Infinity)>=(state.operators[name]!.restInFull?state.operators[name]!.upperLimit:rescueMoodThreshold(state.operators[name]!,state.policy))))
   if(!preferred)continue
   ;(plan[owner.room]??=Array(state.plan[owner.room]!.length).fill('Current'))[owner.index]=preferred
   state=projectMowerArrangements(data,[plan]);changed=true
  }
 }
 return plan
}
// A failed exhaustion request only needs set membership. Remember the last
// ordered group and cover lists by value, including the effective covers
// of a follower when its active resting groups change.
type DependencyRow={name:string;group:string;bindings?:string[];replacement:string[]}
function dependencyCovers(data:MowerSchedulingData,op:MowerOperatorState){
 return op.multiGroup?replacements(data,op):op.replacement
}
const savedDependencies=new WeakMap<MowerTask,{metadata:string;rows:DependencyRow[];names:Set<string>}>()
function sameCoverage(data:MowerSchedulingData,operators:readonly MowerOperatorState[],rows:DependencyRow[]):boolean{
 if(rows.length!==operators.length)return false
 for(let i=0;i<operators.length;i++){
  const op=operators[i]!,row=rows[i]!
  if(op.name!==row.name||op.group!==row.group||op.multiGroup!==!!row.bindings)return false
  if(row.bindings&&(row.bindings.length!==op.groupBindings.length||row.bindings.some((g,j)=>g!==op.groupBindings[j]!.group)))return false
  const names=dependencyCovers(data,op)
  if(names.length!==row.replacement.length)return false
  for(let j=0;j<names.length;j++)if(names[j]!==row.replacement[j])return false
 }
 return true
}
export function addMowerExhaustDependencies(data:MowerSchedulingData,operators:readonly MowerOperatorState[],task:MowerTask,target:Set<string>):void{
 let saved=savedDependencies.get(task)
 if(!saved||saved.metadata!==task.metadata||!sameCoverage(data,operators,saved.rows)){
  const names=mowerReplacementDependencyNames(data,task.metadata.split(','))
  const rows=operators.map(op=>({
   name:op.name,group:op.group,bindings:op.multiGroup?op.groupBindings.map(b=>b.group):undefined,
   replacement:[...dependencyCovers(data,op)],
  }))
  saved={metadata:task.metadata,rows,names}
  savedDependencies.set(task,saved)
 }
 for(const name of saved.names)target.add(name)
}

/** A cover/bed conflict connects all group peers and all owners sharing any candidate. */
export function mowerReplacementDependencyNames(data:MowerSchedulingData,seeds:Iterable<string>):Set<string>{
 const names=new Set(seeds)
 if(!names.size)return names
 // Fill the group lists in roster order, then expand each row at most once.
 // A follower can belong to multiple groups but has one active owner group.
 const groups=new Map<string,string[]>()
 const members=(group:string)=>{
  let peers=groups.get(group)
  if(!peers)groups.set(group,peers=[])
  return peers
 }
 const rows=Object.values(data.operators).map(op=>{
  const peers=members(op.group)
  if(op.multiGroup){
   for(const group of new Set(op.groupBindings.map(b=>b.group)))if(group)members(group).push(op.name)
   return {name:op.name,covers:replacements(data,op),peers,expanded:false}
  }
  if(op.group)peers.push(op.name)
  return {name:op.name,covers:op.replacement,peers,expanded:false}
 })
 let size:number
 do{
  size=names.size
  for(const row of rows){
   if(row.expanded)continue
   if(!names.has(row.name)&&!row.covers.some(name=>names.has(name))&&!row.peers.some(name=>names.has(name)))continue
   row.expanded=true
   if(row.name)names.add(row.name)
   for(const name of row.covers)if(name&&name!=='Free')names.add(name)
   for(const name of row.peers)if(name)names.add(name)
  }
 }while(names.size>size)
 return names
}
function recallMood(data:MowerSchedulingData,op:MowerOperatorState):number|undefined {
 return mowerDormCandidateMood(data,op.name)
}
/** Ordinary recall starts at the requester's rescue line and requires observed target mood for its endurance forecast. */
export function mowerRecallMoodAdmissible(data:MowerSchedulingData,recalled:ReadonlySet<string>,candidates:readonly string[],requestNames:readonly string[]=candidates):boolean {
 const anchor=(op:MowerOperatorState)=>data.isGroupShiftAnchor(op)||requestNames.includes(op.name)&&op.isHigh()&&op.independentRest&&!op.workaholic&&!op.room.startsWith('dorm')&&!data.canStandby(op)
 const requestGroups=new Set(data.shiftRequestGroups(requestNames))
 const requesters=candidates.map(name=>data.operators[name]).filter((op):op is MowerOperatorState=>!!op&&anchor(op)&&(!op.group||requestGroups.has(op.group))&&!!op.currentRoom&&!op.isResting())
 const reached=(op:MowerOperatorState,limit:number)=>{const mood=recallMood(data,op);return mood!==undefined&&mood<=limit}
 if(!requesters.some(op=>reached(op,rescueMoodThreshold(op,data.policy))))return false
 return [...recalled].map(name=>data.operators[name]).every(op=>{
  if(!op)return false
  if(!anchor(op))return true
  const mood=recallMood(data,op)
  return mood!==undefined
 })
}
function materializeCoordinationMoods(original:MowerSchedulingData,shadow:MowerSchedulingData,knownMoods?:Readonly<Record<string,number>>):boolean {
 shadow.calculatedMoodSnapshot=undefined
 for(const op of Object.values(shadow.operators)){
  const source=original.operators[op.name]
  const mood=knownMoods?.[op.name]??(source?mowerDormCandidateMood(original,source.name):undefined)
  if(op.currentRoom&&(mood===undefined||!Number.isFinite(mood)||mood<0||mood>24))return false
  op.calculatedMoodSnapshot=undefined
  op.mood=mood??op.mood;op.timeStampMicros=shadow.nowMicros;op.depletionRate=0
 }
 return true
}
/** The first confirmation checks current calculated mood, including personal caps. */
export function mowerRecallRecoveryReady(data:MowerSchedulingData,op:MowerOperatorState,options:MowerRestingOptions):boolean {
 const calculated=data.policy.predictiveMoodControl
 const ready=(worker:MowerOperatorState)=>calculated?mowerRecoveryMoodComplete(data,worker):mowerRecoveryReady(data,worker,options.priorityScheduling)
 if((op.restInFull||op.restMoodLimit&&(calculated||!!op.currentRoom&&!op.isResting()))&&!ready(op))return false
 if(op.isResting()&&mowerHeldRestGroups(data,true).has(op.group))return false
 return !op.group||mowerGroupRecoveryWorkers(data,op.group).every(worker=>!worker.restInFull||ready(worker))
}
/** Keep dependent workers above their floors until the requesting units can legally return. */
export function mowerRecallCanSustain(original:MowerSchedulingData,admitted:MowerSchedulingData,recalled:ReadonlySet<string>,candidates:readonly string[],options:MowerRestingOptions):boolean {
 if(recalled.size&&(mowerUrgentRecallBlocked(original,candidates,options.urgentRecoveryPendingSupporters)||[...recalled].some(name=>name in original.urgentRecoverySupporters)))return false
 for(const name of recalled){
  const op=original.operators[name]
  if(!op||!mowerRecallRecoveryReady(original,op,options))return false
 }
 if(options.urgentExhaust)return true
 if(!mowerRecallMoodAdmissible(original,recalled,candidates,options.requestNames))return false
 if(!options.coordinationRates)return false
 const connected=mowerReplacementDependencyNames(original,[...candidates,...recalled])
 let shadow=projectMowerArrangements(admitted,[])
 if(!materializeCoordinationMoods(original,shadow,options.coordinationMoods))return false
 const requestNames=options.requestNames??candidates,groups=original.shiftRequestGroups(requestNames)
 const units: string[][]=groups.map(group=>original.shiftGroupMembers(group).filter(name=>original.isGroupShiftAnchor(original.operators[name]!,group)))
 for(const name of requestNames){const op=original.operators[name];if(op?.isHigh()&&!op.workaholic&&!op.room.startsWith('dorm')&&!original.canStandby(op)&&(!op.group||op.independentRest)&&!units.some(unit=>unit.includes(name)))units.push([name])}
 if(!units.length||units.some(names=>!names.length||names.some(name=>!shadow.operators[name]?.isResting())))return false
 const remaining=new Set(units.map((_,index)=>index))
 const boundaries=(op:MowerOperatorState)=>[0,4,8,12,16,18,20,24,op.lowerLimit,op.upperLimit]
 // Each completed unit changes staffing at most once. Between returns every
 // actor traverses the same finite mood boundaries as the fixed-staffing forecast.
 const maximumSteps=(units.length+1)*(Object.keys(shadow.operators).length*16+1)+units.length
 for(let step=0;step<maximumSteps;step++){
  // All physical actors still contribute global skill and recovery boundaries.
  const actors=Object.values(shadow.operators).filter(op=>op.currentRoom)
  const working=actors.filter(op=>connected.has(op.name)&&!op.isResting()&&!op.workaholic)
  if(working.some(op=>op.mood<=op.lowerLimit+1e-8))return false
  const rates=options.coordinationRates(shadow);if(!rates)return false
  const velocities=new Map<string,number>()
  for(const op of actors){
   const rate=op.isResting()?rates.recovery[op.name]:rates.work[op.name]
   if(rate===undefined||!Number.isFinite(rate)||op.isResting()&&rate<0)return false
   velocities.set(op.name,op.isResting()?rate:-rate)
  }
  const activeIndices=[...remaining],activeUnits=activeIndices.map(index=>units[index]!)
  const returning=mowerCoordinationReturn(shadow,activeUnits,rates,options)
  if(returning&&returning.task.timeMicros<=shadow.nowMicros){
   const next=projectMowerArrangements(shadow,[returning.task.plan])
   if(Object.values(next.operators).some(op=>connected.has(op.name)&&op.currentRoom&&!op.isResting()&&!op.workaholic&&op.mood<=op.lowerLimit+1e-8))return false
   for(const index of returning.units)remaining.delete(activeIndices[index]!)
   if(!remaining.size)return true
   shadow=next
   continue
  }
  let hours=returning?(returning.task.timeMicros-shadow.nowMicros)/3_600_000_000:Infinity
  for(const op of actors){
   const velocity=velocities.get(op.name)!
   if(velocity===0)continue
   for(const value of boundaries(op).filter(value=>velocity>0?value>op.mood:value<op.mood))hours=Math.min(hours,(value-op.mood)/velocity)
  }
  if(!Number.isFinite(hours)||hours<=0)return false
  // Time and mood share one elapsed interval. Rounding only the clock after
  // integrating raw hours made successive recovery deadlines drift backwards.
  const elapsedMicros=Math.ceil(hours*3_600_000_000)
  if(!Number.isSafeInteger(elapsedMicros)||elapsedMicros<=0)return false
  const elapsedHours=elapsedMicros/3_600_000_000,nextMicros=shadow.nowMicros+elapsedMicros
  for(const op of actors){op.mood=Math.max(0,Math.min(24,op.mood+velocities.get(op.name)!*elapsedHours));op.timeStampMicros=nextMicros}
  shadow.nowMicros=nextMicros
 }

 return false
}

/** Active explicit arrangements and product reservations take precedence over coordination. */
export function mowerReplacementReservations(data:MowerSchedulingData,tasks:readonly MowerTask[],current?:MowerTask):{reservedNames:Set<string>;reservedSlots:Set<string>}{
 const reservedNames=new Set([...data.busyRestingNames,...data.reservedProductReplacements]),reservedSlots=new Set(data.reservedProductBeds.keys())
 const owners=mowerReservationOwners(current,tasks)
 for(const task of tasks){
  if(task!==current&&!owners.has(task)){
   task.urgentRecoveryReservedNames.forEach(name=>reservedNames.add(name))
   task.urgentRecoveryReservedSlots.forEach(slot=>reservedSlots.add(slot))
  }
  if(task.productShiftLocked){task.productLockNames.forEach(name=>reservedNames.add(name));task.productLockSlots.forEach(slot=>reservedSlots.add(slot))}
  if(task.backupShiftActive||task.dormRecoveryRestore.length){
   task.dormRecoveryRestore.forEach(name=>reservedNames.add(name))
   for(const [room,row] of Object.entries(task.plan))row.forEach((name,index)=>{if(name!=='Current'){reservedSlots.add(alphaPosition(room,index));if(data.operators[name])reservedNames.add(name)}})
  }
  if(task.backupShiftActive)task.backupExplicitSlots.forEach(slot=>{reservedSlots.add(slot);const [room,index]=slot.split('\0'),name=task.plan[room!]?.[Number(index)];if(name&&data.operators[name])reservedNames.add(name)})
 }
 return {reservedNames,reservedSlots}
}

export function mowerCoordinationRecoveryMembers(data:MowerSchedulingData,names:readonly string[],ordinary=false):MowerOperatorState[] {
 const groups=new Set(data.shiftRequestGroups(names))
 const requested=ordinary?[...new Set([...groups].flatMap(group=>data.shiftGroupMembers(group)).concat([...names]))]:[...new Set(names.flatMap(name=>{const op=data.operators[name];return op?.group?groups.has(op.group)?data.shiftGroupMembers(op.group):[]:op?[name]:[]}))]
 return requested.map(name=>data.operators[name]).filter((op):op is MowerOperatorState=>{
  if(!op)return false
  // A backup can demote a requested primary while another shift admits them.
  if(!op.isHigh())return ordinary&&names.includes(op.name)
  return !op.room.startsWith('dorm')&&!op.workaholic&&(!ordinary||!data.canStandby(op)||names.includes(op.name))&&(!op.multiGroup||op.independentRest&&(!ordinary||names.includes(op.name))||!!op.shiftGroup&&groups.has(op.shiftGroup))
 })
}
/** Another committed shift can satisfy a retained request before its own task resumes. */
export function mowerCoordinationRequestFulfilled(data:MowerSchedulingData,names:readonly string[],ordinary=false):boolean {
 const anchors=mowerCoordinationRecoveryMembers(data,names,ordinary)
 return anchors.length>0&&anchors.every(op=>{
  if(!op.isHigh())return op.isResting()&&data.currentOperator(op.currentRoom,op.currentIndex)===op
  return op.isResting()||!ordinary&&data.isStandby(op.name)||!op.currentRoom&&(!ordinary||!op.moodIsPrediction)&&hasObservedFullMood(op)
 })
}
