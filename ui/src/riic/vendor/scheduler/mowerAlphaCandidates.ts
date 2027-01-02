import {mowerPendingReturnAllowsRecovery,mowerPendingReturnRecoverySlots,mowerOffDutyFullRecoveryMembers} from './mowerRetainedRecovery'
import {isMowerDormFiller,mowerDormFillerId} from './mowerDormFiller'
import {mowerDormCapacityAllows} from './mowerDormCapacity'
import {mowerDormCandidateMood} from './mowerSchedulingMood'
export {mowerDormCandidateMood} from './mowerSchedulingMood'
import {mowerDormIsolationCost,planMowerDormIsolation} from './mowerDormIsolation'
// Shared dorm candidates and observed-card estimates, Mower alpha b2d9ac8 (MIT).
import {orderMowerAlphaDormIndices} from './mowerDormOrder'
import {hasRestingMood,type MowerOperatorState} from './mowerOperatorState'
import {alphaTradeDormEntryBlocked,alphaRestingTier,alphaFullDynamicCandidate,alphaFullDormFiller,alphaBedTakeoverAllowed,alphaRestingKey,compareAlphaKeys,alphaPosition,alphaSlotTakable,alphaPrioritizeRecovery} from './mowerAlphaDorm'
import type {MowerSchedulingData} from './mowerSchedulingData'
import {MowerTask,MOWER_TASK_TYPES as T,type MowerTaskPlan,type MowerTaskQueue} from './mowerTaskQueue'
import {simplifyMowerAlphaDormFill} from './mowerAlphaTaskProtection'
import type {MowerTaskSchedulingOptions} from './mowerTaskScheduling'
export function mowerAlphaDormCandidates(data:MowerSchedulingData,excluded=new Set<string>(),currentResidents=new Set<string>()){
 // Candidate state is fixed during this synchronous pass; rebuild keys on every call.
 const referenced=new Set(Object.values(data.operators).flatMap(op=>op.nativeName==='菲亚梅塔'?[]:op.replacement)),tiers=new Map<string,number>()
 const tier=(name:string):number=>{let value=tiers.get(name);if(value===undefined){value=alphaRestingTier(data,name,referenced);tiers.set(name,value)}return value}
 const support=data.currentOperator('train',0)?.name
 const eligible=Object.values(data.operators).filter(op=>(!data.useDormFillers||isMowerDormFiller(op.name)||data.freeRoomExcluded(op.name)||!data.excludedCandidates.has(op.name)&&(mowerDormCandidateMood(data,op.name)??op.mood)<op.upperLimit)&&!excluded.has(op.name)&&!data.busyRestingNames.has(op.name)&&op.name!==support&&(!op.isHigh()||data.isStandby(op.name))&&(!op.currentRoom||currentResidents.has(op.name)&&op.isResting())&&!data.restMoodComplete(op.name)&&tier(op.name)!==7)
 const recovering:string[]=[],full:string[]=[],unknown:string[]=[]
 for(const op of eligible){
  if(data.useDormFillers&&isMowerDormFiller(op.name)){full.push(op.name);continue}
  const mood=mowerDormCandidateMood(data,op.name)
  if(!hasRestingMood(op,data.nowMicros)){if(mood!==undefined&&mood<op.upperLimit||!op.isHigh()&&!op.restMoodLimit)unknown.push(op.name)}
  else if(!data.idleRestChecked(op.name)&&mood!==undefined&&mood<op.upperLimit)recovering.push(op.name)
  else if(!op.isHigh()&&!op.restMoodLimit)full.push(op.name)
 }
 unknown.push(...data.unregisteredIdleNames.filter(n=>!data.operators[n]&&!alphaTradeDormEntryBlocked(data,n)&&!excluded.has(n)&&!data.freeBlacklist.includes(n)&&!data.busyRestingNames.has(n)))
 const estimates=new Map<string,[number,number]>(),recoveryKeys=new Map<string,[number,number,number]>()
 const estimateKey=(name:string):[number,number]=>{let key=estimates.get(name);if(!key){key=[mowerDormCandidateMood(data,name)??24,tier(name)];estimates.set(name,key)}return key}
 const recoveryKey=(name:string):[number,number,number]=>{let key=recoveryKeys.get(name);if(!key){key=alphaRestingKey(data,name,tier(name));recoveryKeys.set(name,key)}return key}
 const compare=(a:string,b:string)=>Number(alphaFullDynamicCandidate(data,a))-Number(alphaFullDynamicCandidate(data,b))||compareAlphaKeys(estimateKey(a),estimateKey(b))
 recovering.sort((a,b)=>compareAlphaKeys(recoveryKey(a),recoveryKey(b)));full.sort(compare);unknown.sort(compare)
 const filling=[...recovering,...full,...unknown].sort(compare),searchUnknown=unknown.filter(n=>(mowerDormCandidateMood(data,n)??0)<24)
 return {recovering,full,unknown:searchUnknown,estimatedRecovering:searchUnknown.filter(n=>{const mood=mowerDormCandidateMood(data,n);return mood!==undefined&&mood<(data.operators[n]?.upperLimit??24)}),filling}
}
export function mowerDormTaskReservations(data:MowerSchedulingData,pending:MowerTask[],recoveringName?:string){
 if(recoveringName!==undefined){
  const names=new Set<string>(data.reservedProductReplacements),slots=new Set<string>(),recovering=mowerOffDutyFullRecoveryMembers(data)
  for(const task of pending){
   const owned=mowerDormTaskReservations(data,[task])
   if(mowerPendingReturnAllowsRecovery(data,task,recoveringName,recovering)){owned.names.delete(recoveringName);mowerPendingReturnRecoverySlots(data,task,recoveringName,recovering).forEach(slot=>owned.slots.delete(slot))}
   owned.names.forEach(name=>names.add(name));owned.slots.forEach(slot=>slots.add(slot))
  }
  return {names,slots}
 }
 const names=new Set<string>(),slots=new Set<string>(),retainedSlots=new Set<string>()
 if(!pending.length)return {names,slots}
 for(const task of pending){
  task.urgentRecoveryReservedNames.forEach(name=>names.add(name));task.urgentRecoveryReservedSlots.forEach(slot=>{slots.add(slot);retainedSlots.add(slot)})
  if(!task.retainsExecution)continue
  Object.keys(task.releaseDormTargets()).forEach(name=>names.add(name))
  for(const [room,row] of Object.entries(task.plan))row.forEach((name,index)=>{
   if(name!=='Current')retainedSlots.add(alphaPosition(room,index))
   if(!['Current','Free',''].includes(name))names.add(name)
  })
 }
 // Retained arrangements own the actual occupants and all members of their bindings.
 if(retainedSlots.size)for(const op of Object.values(data.operators))if(retainedSlots.has(alphaPosition(op.currentRoom,op.currentIndex)))names.add(op.name)
 const groups=new Set([...names].flatMap(name=>{const op=data.operators[name];return op?.multiGroup?op.groupBindings.map(binding=>binding.group):[op?.group]}).filter((group):group is string=>!!group))
 for(const group of groups)data.shiftGroupMembers(group).forEach(name=>names.add(name))
 for(const name of names){const op=data.operators[name];if(op?.currentRoom.startsWith('dorm')&&op.currentIndex>=0)slots.add(alphaPosition(op.currentRoom,op.currentIndex))}
 for(const slot of retainedSlots)if(slot.startsWith('dorm'))slots.add(slot)
 for(const task of pending){
  // Future ordinary releases are rebuilt from observed beds after a move.
  if(task.type===T.RELEASE_DORM&&task.timeMicros>data.nowMicros&&!task.retainsExecution&&!task.strictMoodLimit&&!task.productShiftLocked){
   const rows=Object.values(task.plan),targets=Object.keys(task.releaseDormTargets())
   if(rows.length===1&&targets.length>0&&rows[0]!.every(name=>name==='Current'||name==='Free')&&targets.length===rows[0]!.filter(name=>name==='Free').length)continue
  }
  for(const [room,row] of Object.entries(task.plan))row.forEach((name,index)=>{
   if(room.startsWith('dorm')&&name!=='Current')slots.add(alphaPosition(room,index))
   if(!['Current','Free',''].includes(name)&&!(task.type===T.SHIFT_ON&&data.isStandby(name)))names.add(name)
  })
 }
 return {names,slots}
}
interface MowerDormFillReservations {reservedNames?:ReadonlySet<string>;reservedSlots?:ReadonlySet<string>}
function alphaFillReservations(data:MowerSchedulingData,pending:MowerTask[],extra:MowerDormFillReservations){
 const reserved=mowerDormTaskReservations(data,pending)
 // An ordinary fill must not displace a resident explicitly placed by an active backup.
 for(const [layer,active] of data.planConditions.entries())if(active){
  for(const [room,row] of Object.entries(data.backupExplicitTasks[layer]??{}))if(room.startsWith('dorm'))row.forEach((name,index)=>{
   const op=data.operators[name]
   if(op&&op.currentRoom===room&&op.currentIndex===index)reserved.slots.add(alphaPosition(room,index))
  })
 }
 extra.reservedNames?.forEach(name=>reserved.names.add(name));extra.reservedSlots?.forEach(slot=>reserved.slots.add(slot))
 return reserved
}
function alphaFill(data:MowerSchedulingData,reserved:ReturnType<typeof alphaFillReservations>,emptyOnly:boolean){
 const vacancies=new Set(data.dorms.filter(b=>!b.name&&!reserved.slots.has(alphaPosition(...b.position))&&data.effectiveFreeSlot(b)&&(!data.currentOperator(...b.position)||data.useDormFillers&&isMowerDormFiller(data.currentOperator(...b.position)!.name))).map(b=>alphaPosition(...b.position)))
 const plan:MowerTaskPlan={},residents:string[]=[]
 const priorityOnly=emptyOnly&&!vacancies.size,c=mowerAlphaDormCandidates(data,reserved.names)
 const recovering=[...new Set([...c.recovering,...c.estimatedRecovering.filter(name=>data.operators[name])])]
  .filter(name=>!priorityOnly||alphaRestingTier(data,name)<=3)
  .sort((a,b)=>compareAlphaKeys(alphaRestingKey(data,a),alphaRestingKey(data,b)))
 const recoveryNames=new Set(recovering),full=c.filling.filter(n=>!c.recovering.includes(n)&&!c.unknown.includes(n)),unknown=!!c.unknown.length&&!priorityOnly
 if(priorityOnly&&!recovering.length)return {plan,residents,vacancies}
 if(!recovering.length&&!c.filling.length)return {plan,residents,vacancies}
 const beds=orderMowerAlphaDormIndices(data).map(index=>data.dorms[index]!).sort((a,b)=>Number(alphaFullDormFiller(data,b.name))-Number(alphaFullDormFiller(data,a.name))||(!vacancies.size?alphaRestingTier(data,b.name)-alphaRestingTier(data,a.name):0))
 for(const bed of beds){
  if(plan[bed.position[0]]?.[bed.position[1]]!==undefined&&plan[bed.position[0]]![bed.position[1]]!=='Current')continue
  const position=alphaPosition(...bed.position);if(reserved.slots.has(position)||!data.effectiveFreeSlot(bed))continue
  let occupant:MowerOperatorState|undefined=data.operators[bed.name],incoming:string|undefined
  if(vacancies.size){if(!vacancies.has(position))continue;occupant=undefined}
  else {
   if(!occupant||occupant.currentRoom!==bed.position[0]||occupant.currentIndex!==bed.position[1]||data.freeRoomExcluded(occupant.name))continue
   incoming=recovering.find(name=>(c.recovering.includes(name)||alphaRestingTier(data,name)<=3||alphaFullDormFiller(data,occupant!.name))&&alphaBedTakeoverAllowed(data,name,occupant!.name)&&alphaSlotTakable(data,bed,name,undefined,plan))
   if(!incoming)continue
  }
  if(incoming)recovering.splice(recovering.indexOf(incoming),1)
  else {incoming=recovering.find(name=>mowerDormCapacityAllows(data,name,bed.position,plan));if(incoming)recovering.splice(recovering.indexOf(incoming),1)}
  if(!incoming&&unknown){incoming='Free';if(occupant)residents.push(occupant.name)}
  if(!incoming){incoming=full.shift();if(!incoming)break;if(data.operators[incoming])data.operators[incoming]!.dormMoodFallback=bed.position[0];else incoming='Free'}
  if(data.useDormFillers&&isMowerDormFiller(incoming)){incoming=mowerDormFillerId(...bed.position);if(data.currentOperator(...bed.position)?.name===incoming)continue}
  let selected=bed
  if(vacancies.size&&data.dormIsolation.length&&incoming!=='Free'){
   const available=data.dorms.filter(candidate=>vacancies.has(alphaPosition(...candidate.position))&&(plan[candidate.position[0]]?.[candidate.position[1]]??'Current')==='Current')
   selected=available.reduce((best,candidate)=>mowerDormIsolationCost(data,incoming!,...candidate.position,plan)<mowerDormIsolationCost(data,incoming!,...best.position,plan)?candidate:best,available[0]!)
   if(selected!==bed)beds.push(bed)
   if(!recoveryNames.has(incoming)&&data.operators[incoming])data.operators[incoming]!.dormMoodFallback=selected.position[0]
  }
  ;(plan[selected.position[0]]??=Array(data.plan[selected.position[0]]!.length).fill('Current'))[selected.position[1]]=incoming
 }
 return {plan,residents,vacancies}
}
export function mowerAlphaFillPlan(data:MowerSchedulingData,pending:MowerTask[]):MowerTaskPlan{const reserved=alphaFillReservations(data,pending,{});return planMowerDormIsolation(data,alphaPrioritizeRecovery(data,alphaFill(data,reserved,true).plan,{},reserved.slots,reserved.names),reserved.slots,reserved.names)}
export function planMowerAlphaDormFill(data:MowerSchedulingData,queue:MowerTaskQueue,emptyOnly=false,options:MowerTaskSchedulingOptions={},extra:MowerDormFillReservations={}):MowerTask|undefined {
 const reserved=alphaFillReservations(data,queue.tasks,extra),result=alphaFill(data,reserved,emptyOnly);if(!Object.keys(result.plan).length)return
 const task=new MowerTask({type:result.vacancies.size?T.FILL_DORM:T.NOT_SPECIFIC,plan:result.plan});task.timeMicros=data.nowMicros;task.dormFillPlan=structuredClone(result.plan);task.dormMoodResidents=result.residents
 if(result.vacancies.size)simplifyMowerAlphaDormFill(task,queue.tasks,data.nowMicros,options)
 if(!task.simpleDormFill)task.plan=alphaPrioritizeRecovery(data,task.plan,{},reserved.slots,reserved.names)
 const isolated=planMowerDormIsolation(data,task.plan,reserved.slots,reserved.names)
 if(JSON.stringify(isolated)!==JSON.stringify(task.plan)){
  const filling=new Set(Object.values(task.dormFillPlan).flat().filter(name=>!['Current','Free',''].includes(name)))
  task.dormFillPlan=Object.fromEntries(Object.entries(isolated).filter(([room])=>room.startsWith('dorm')).map(([room,row])=>[room,row.map(name=>filling.has(name)||name==='Free'?name:'Current')]))
 }
 task.plan=isolated
 queue.tasks.push(task);return task
}
