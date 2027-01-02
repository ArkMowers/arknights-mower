import {isMowerDormFiller} from './mowerDormFiller'
import type {BackupGroupState} from './backupGroups'
import {mowerDormCandidateMood} from './mowerSchedulingMood'
import type {MowerBackupGroupTask} from './mowerBackupGroupTasks'
import {isTradeRunOrderOperator} from '../domain/shiftRunPolicy'
import {mowerRestingBindingGroups,mowerSharedReplacements,mowerSameGroupPrimaryReplacement} from './mowerSharedGroups'
// Decision state for the pinned Mower port. Reservations do not imply physical occupancy.
// Source: c6bdbb292fe7fcd84c6dfb66154a12a1a9bc5b88 (MIT, Copyright 2021 Nano).
import {MowerOperatorState,hasRestingMood,restingMood,type MowerCalculatedMoodSnapshot,type MowerMoodPolicy} from './mowerOperatorState'
import {type MowerTaskPlan,toMowerMicros} from './mowerTaskQueue'
export interface MowerDateTimeValue {timeMicros:number}
export class MowerDormState {
 constructor(public position:[string,number],public name='',public timeMicros?:number,public autoFree=false){}
 reset(){this.name='';this.timeMicros=undefined}
}
export interface MowerSchedulingDataOptions {
 calculatedMoodSnapshot?:MowerCalculatedMoodSnapshot
 calculatedMoodObservations?:Readonly<Record<string,number>>
 backupGroupTasks?:readonly (readonly MowerBackupGroupTask[])[]
 backupExplicitTasks?:readonly MowerTaskPlan[]
 evaluateBackup?:(data:MowerSchedulingData)=>boolean[]
 useDormFillers?:boolean
 adjustForRunOrders?:boolean
 dormIsolation?:string[][]
 alpha?:boolean;priorityReplacement?:string[];freeRoomExclusions?:string[];dormOrder?:string[];standbyNames?:string[];lowPriorityNames?:string[]
 plan:Record<string,string[]>;operators:Record<string,MowerOperatorState>;dorms:MowerDormState[];nowMicros:number;partyTime?:MowerDateTimeValue|boolean|null;runOrderRooms?:Record<string,Record<string,never>>
 policy?:Partial<MowerMoodPolicy>;freeRoom?:boolean;powerPlantCount?:number;planConditions?:boolean[];backupGroup?:BackupGroupState
 urgentRecoverySupporters?:Record<string,string[]>
 groupRecoveryFullMembers?:Record<string,string[]>
 groupRecoveryReturnMicros?:Record<string,number>
 groupDorms?:MowerDormState[]
 pendingGroupTransitions?:Record<string,boolean>;groupShiftState?:Record<string,boolean>;groupMoodGapThresholdMinutes?:number|null
 groupRestInFullOnMoodGap?:boolean;groupMoodGapMaxExtraWaitHours?:number;groupMoodGapExclusions?:string[];mergeIntervalMinutes?:number
 waitingRecoveryNames?:Set<string>
 busyRestingNames?:Set<string>;excludedCandidates?:Set<string>;restingPriorityNames?:string[];freeBlacklist?:string[]
 recentShiftOnByRestUnit?:Map<string,number>
 unregisteredIdleNames?:string[];dormMoodEstimates?:Map<string,[number,number]>;idleDormSearchExhausted?:boolean;idleDormSearchStoppedAtMicros?:number
 reservedProductReplacements?:Set<string>;reservedProductBeds?:Map<string,string>;emergencyDormAgents?:Set<string>
}
// A binding is a replacement duty when another primary in its group
// lists this operator. Invert those lists once per preview, in plan order.
function replacementDuties(data:MowerSchedulingData,operators:MowerOperatorState[]){
 const covered=new Map<string,Set<string>>()
 for(const owner of operators){
  if(!owner.isHigh()||owner.room.startsWith('dorm'))continue
  const register=(group:string,names:string[])=>{
   for(const name of names){
    if(!group||!mowerSameGroupPrimaryReplacement(data,owner,name,group))continue
    let bindings=covered.get(name)
    if(!bindings)covered.set(name,bindings=new Set())
    bindings.add(group)
   }
  }
  if(owner.multiGroup)for(const binding of owner.groupBindings)register(binding.group,binding.replacement)
  else register(owner.group,owner.replacement)
 }
 return covered
}
export class MowerSchedulingData {
 calculatedMoodSnapshot:MowerCalculatedMoodSnapshot|undefined
 calculatedMoodRevision:number|undefined
 calculatedMoodObservations:Record<string,number>
 backupGroupTasks:readonly (readonly MowerBackupGroupTask[])[]
 backupExplicitTasks:readonly MowerTaskPlan[]
 evaluateBackup?:(data:MowerSchedulingData)=>boolean[]
 useDormFillers:boolean
 adjustForRunOrders:boolean|undefined
 /** Runtime uses October 3 alpha; frozen September fixtures retain their source contract. */
 dormIsolation:string[][]
 alpha:boolean;priorityReplacement:string[];freeRoomExclusions:string[];dormOrder:string[]
 standbyNames:string[];lowPriorityNames:string[]
 plan:Record<string,string[]>;operators:Record<string,MowerOperatorState>;dorms:MowerDormState[];nowMicros:number;partyTime?:MowerDateTimeValue|boolean|null;runOrderRooms:Record<string,Record<string,never>>
 recoveryOrderVersion=0
 policy:MowerMoodPolicy;freeRoom:boolean;powerPlantCount:number;planConditions:boolean[];backupGroup:BackupGroupState
 urgentRecoverySupporters:Record<string,string[]>
 groupRecoveryFullMembers:Record<string,string[]>
 groupRecoveryReturnMicros:Record<string,number>
 groupDorms:MowerDormState[]
 pendingGroupTransitions:Record<string,boolean>;groupShiftState:Record<string,boolean>;groupMoodGapThresholdMinutes:number
 groupRestInFullOnMoodGap:boolean;groupMoodGapMaxExtraWaitHours:number;groupMoodGapExclusions:string[];mergeIntervalMinutes:number
 waitingRecoveryNames:Set<string>
 busyRestingNames:Set<string>;excludedCandidates:Set<string>;restingPriorityNames:string[];freeBlacklist:string[]
 recentShiftOnByRestUnit:Map<string,number>
 unregisteredIdleNames:string[];dormMoodEstimates:Map<string,[number,number]>;idleDormSearchExhausted:boolean;idleDormSearchStoppedAtMicros:number|undefined
 reservedProductReplacements:Set<string>;reservedProductBeds:Map<string,string>;emergencyDormAgents:Set<string>
 constructor(o:MowerSchedulingDataOptions,shared?:MowerSchedulingData){
  this.calculatedMoodObservations={...o.calculatedMoodObservations}
  const snapshot=o.calculatedMoodSnapshot
  this.calculatedMoodSnapshot=snapshot&&Object.isFrozen(snapshot)&&Object.isFrozen(snapshot.values)?snapshot:
   snapshot?Object.freeze({timeMicros:snapshot.timeMicros,values:Object.freeze({...snapshot.values})}):undefined
  this.backupExplicitTasks=o.backupExplicitTasks??[]
  this.evaluateBackup=o.evaluateBackup
  this.backupGroupTasks=o.backupGroupTasks??[]
  this.dormIsolation=(o.dormIsolation??[]).map(group=>[...group])
  this.useDormFillers=o.useDormFillers??false
  this.adjustForRunOrders=o.adjustForRunOrders
  this.alpha=o.alpha??false;this.priorityReplacement=o.priorityReplacement??[];this.freeRoomExclusions=o.freeRoomExclusions??[];this.dormOrder=o.dormOrder??[]
  const operators=Object.values(o.operators)
  this.standbyNames=o.standbyNames??[];this.lowPriorityNames=[...(o.lowPriorityNames??[])]
  this.plan=o.plan;this.operators=o.operators;this.dorms=o.dorms;this.nowMicros=o.nowMicros;this.partyTime=o.partyTime;this.runOrderRooms=o.runOrderRooms??{}
  let duties:ReturnType<typeof replacementDuties>|undefined
  for(const op of operators){
   if(shared?.operators[op.name]===op)continue
   op.alpha=this.alpha
   if(!this.alpha)continue
   op.shiftGroup=undefined
   if(!op.multiGroup||op.room.startsWith('dorm'))continue
   if(op.independentRest){op.group='';op.replacement=[...op.replacementsForGroup('')]}
   const covered=(duties??=replacementDuties(this,operators)).get(op.name)
   const resting=op.groupBindings.filter(binding=>!covered?.has(binding.group))
   if(!resting.length&&!op.workaholic)throw new Error(op.name+'的多绑组至少需要一个正常下班组（可使用空绑组）')
   if(resting.length===1){op.shiftGroup=resting[0]!.group;if(op.shiftGroup){op.group=op.shiftGroup;op.replacement=[...op.replacementsForGroup(op.group)]}}
  }
  this.policy={restingThreshold:.65,rescueThreshold:.75,experimentalDormLogic:false,...o.policy,alpha:this.alpha,groupRestingThresholds:{...o.policy?.groupRestingThresholds}}
  if(!this.policy.predictiveMoodControl)this.calculatedMoodSnapshot=undefined
  for(const op of operators)if(shared?.operators[op.name]!==op)op.calculatedMoodSnapshot=this.calculatedMoodSnapshot
  this.freeRoom=o.freeRoom??false;this.powerPlantCount=o.powerPlantCount??2;this.planConditions=o.planConditions??[];this.backupGroup=o.backupGroup??'default'
  this.urgentRecoverySupporters=Object.fromEntries(Object.entries(o.urgentRecoverySupporters??{}).map(([name,supporters])=>[name,[...supporters]]))
  this.groupRecoveryReturnMicros={...o.groupRecoveryReturnMicros}
  this.groupRecoveryFullMembers=Object.fromEntries(Object.entries(o.groupRecoveryFullMembers??{}).map(([group,names])=>[group,[...names]]))
  this.groupDorms=o.groupDorms??operators.filter(op=>op.room.startsWith('dorm')&&op.group&&(op.multiGroup?op.groupBindings:[{group:op.group,replacement:op.replacement}]).some(binding=>!binding.replacement.includes('Free')&&binding.replacement.some(name=>mowerSameGroupPrimaryReplacement(this,op,name,binding.group)&&!this.operators[name]!.room.startsWith('dorm')))).map(op=>new MowerDormState([op.room,op.index]))
  this.pendingGroupTransitions={...o.pendingGroupTransitions};this.groupShiftState={...o.groupShiftState};this.groupMoodGapThresholdMinutes=o.groupMoodGapThresholdMinutes??(this.powerPlantCount===2?90:60)
  this.groupRestInFullOnMoodGap=o.groupRestInFullOnMoodGap??true
  this.groupMoodGapExclusions=[...(o.groupMoodGapExclusions??[])]
  this.groupMoodGapMaxExtraWaitHours=o.groupMoodGapMaxExtraWaitHours??0;this.mergeIntervalMinutes=o.mergeIntervalMinutes??10
  this.waitingRecoveryNames=new Set(o.waitingRecoveryNames)
  this.busyRestingNames=o.busyRestingNames??new Set();this.excludedCandidates=o.excludedCandidates??new Set()
  this.restingPriorityNames=o.restingPriorityNames??[];this.freeBlacklist=o.freeBlacklist??[]
  this.recentShiftOnByRestUnit=o.recentShiftOnByRestUnit??new Map()
  this.unregisteredIdleNames=o.unregisteredIdleNames??[];this.dormMoodEstimates=new Map(o.dormMoodEstimates);this.idleDormSearchExhausted=o.idleDormSearchExhausted??false;this.idleDormSearchStoppedAtMicros=o.idleDormSearchStoppedAtMicros
  this.reservedProductReplacements=o.reservedProductReplacements??new Set();this.reservedProductBeds=o.reservedProductBeds??new Map();this.emergencyDormAgents=o.emergencyDormAgents??new Set()
 }
 /** ab0a4e5 execution semantics; stored autoFree beds enumerate potential capacity. */
 autoFreeDormSlot(room:string,index:number):boolean {
  const owner=this.operators[this.plan[room]?.[index]??'']
  if(!room.startsWith('dorm')||!owner?.group||!owner.room.startsWith('dorm')||owner.nativeName==='菲亚梅塔')return false
  const replacements=owner.multiGroup?mowerSharedReplacements(owner,mowerRestingBindingGroups(this,owner,this.pendingGroupTransitions)):owner.replacement
  return replacements.includes('Free')
 }
 dynamicDormPosition(room:string,index:number,name?:string):boolean {
  const resident=this.plan[room]?.[index]
  if(resident==='Free')return true
  if(this.alpha)return this.autoFreeDormSlot(room,index)&&(name===undefined||name!==resident&&name!=='Current')
  return !!this.policy.experimentalDormLogic&&this.dorms.some(b=>b.position[0]===room&&b.position[1]===index&&b.autoFree)
 }
 dormReplacementForSlot(name:string,room:string,index:number):boolean {
  const owner=this.operators[this.plan[room]?.[index]??'']
  return room.startsWith('dorm')&&!!owner?.group&&owner.nativeName!=='菲亚梅塔'&&!(this.alpha&&this.autoFreeDormSlot(room,index))&&(owner.replacement.includes(name)||this.alpha&&owner.groupBindings.some(binding=>binding.replacement.includes(name)))
 }
 group(name:string):string[]{
  const members:string[]=[]
  for(const op of Object.values(this.operators))if(op.group===name)members.push(op.name)
  return members
 }
 currentOperator(room:string,index:number):MowerOperatorState|undefined{
  for(const op of Object.values(this.operators))if(op.currentRoom===room&&op.currentIndex===index)return op
  return undefined
 }
 /** Native get_current_room uses a last-write map; get_current_operator remains first-match. */
 currentRoom(room:string,bypass=false,indexes?:number[]):string[]|undefined {
  const names:string[]=Array(room==='train'?2:this.plan[room]!.length).fill('')
  for(const op of Object.values(this.operators))if(op.currentRoom===room&&op.currentIndex>=0&&op.currentIndex<names.length)names[op.currentIndex]=op.name
  return !bypass&&names.some((name,index)=>!name&&(indexes===undefined||indexes.includes(index)))?undefined:names
 }
 canStandby(op:MowerOperatorState):boolean{return op.isHigh()&&!!(this.alpha||op.group||this.policy.experimentalDormLogic)&&op.restingPriority==='standby'&&!op.room.startsWith('dorm')&&!op.workaholic&&!op.exhaustRequire&&!op.restInFull&&!!(this.alpha||this.policy.experimentalDormLogic||!op.workshop)}
 getDormByName(name:string):[number,MowerDormState]|undefined {
  const op=this.operators[name];if(!op)return undefined
  const beds=this.allDorms(),index=beds.findIndex(bed=>bed.position[0]===op.currentRoom&&bed.position[1]===op.currentIndex&&this.recoveryDorm(bed,name))
  return index<0?undefined:[index,beds[index]!]
 }
 isStandby(name:string):boolean {
  const op=this.operators[name];if(!op||!this.canStandby(op)||op.currentRoom)return false
  const cover=this.currentOperator(op.room,op.index);if(!cover||!op.replacement.includes(cover.name)||this.excludedCandidates.has(cover.name))return false
  const anchors=op.group?this.group(op.group).map(name=>this.operators[name]!):Object.values(this.operators)
  return anchors.some(other=>other.isHigh()&&(this.alpha?!this.canStandby(other):other.restingPriority==='high')&&!other.room.startsWith('dorm')&&!other.workaholic&&(this.alpha||this.policy.experimentalDormLogic||!other.workshop)&&other.isResting()&&!!this.getDormByName(other.name))
 }
 isGroupShiftAnchor(op:MowerOperatorState,group?:string):boolean{return op.isHigh()&&(!op.multiGroup||!!op.shiftGroup)&&(group===undefined||op.group===group)&&!op.workaholic&&!op.room.startsWith('dorm')&&!this.canStandby(op)}
 isWorkaholicGroup(group:string):boolean {
  const workers=this.shiftGroupMembers(group).map(name=>this.operators[name]!).filter(op=>!op.room.startsWith('dorm')&&(!op.multiGroup||op.shiftGroup===group))
  return workers.length>0&&workers.every(op=>op.workaholic)
 }
 /** Request sources retain their normal group; followers are expanded separately. */
 shiftRequestGroups(names:readonly string[]):string[]{
  return [...new Set(names.map(name=>this.operators[name]).filter((op):op is MowerOperatorState=>!!op&&!!op.group&&this.isGroupShiftAnchor(op)).map(op=>op.group))]
 }
 shiftGroupMembers(group:string):string[]{
  const members:string[]=[]
  for(const op of Object.values(this.operators)){
   if(op.multiGroup?op.groupBindings.some(binding=>binding.group===group):op.group===group)members.push(op.name)
  }
  return members
 }
 groupIsResting(group:string):boolean{
  const active=this.groupShiftState[group]
  if(active!==undefined)return active
  for(const op of Object.values(this.operators))if(op.group===group&&this.isGroupShiftAnchor(op)&&op.isResting())return true
  return false
 }
 effectiveFreeSlot(bed:MowerDormState,inactiveGroups:ReadonlySet<string>=new Set(),activeGroups:ReadonlySet<string>=new Set()):boolean {
  const [room,index]=bed.position,slots=this.plan[room];if(!slots||index<0||index>=slots.length)return false
  const name=slots[index];if(name==='Free')return true;if(!bed.autoFree)return false
  const resident=name?this.operators[name]:undefined;if(!resident)return false
  const groups=resident.multiGroup?resident.groupBindings.map(binding=>binding.group):[resident.group]
  const resting=groups.filter(group=>group&&!inactiveGroups.has(group)&&(activeGroups.has(group)||(this.pendingGroupTransitions[group]??this.groupIsResting(group))))
  if(resting.length)return resting.every(group=>resident.replacementsForGroup(group).includes('Free'))
  return !!resident.group&&resident.replacement.includes('Free')&&!groups.some(group=>inactiveGroups.has(group))&&!!bed.name&&bed.name!==resident.name
 }
 allDorms():MowerDormState[]{return [...this.dorms,...this.groupDorms]}
 recoveryDorm(bed:MowerDormState,name:string):boolean {if(this.useDormFillers&&isMowerDormFiller(name))return false;if(this.groupDorms.includes(bed)){const owner=this.operators[this.plan[bed.position[0]]?.[bed.position[1]]??''],cover=this.operators[name];if(!owner||!cover||cover.room.startsWith('dorm'))return false;const groups=owner.multiGroup?mowerRestingBindingGroups(this,owner,this.pendingGroupTransitions):[owner.group];if(owner.multiGroup&&!groups.length)groups.push(owner.group);return !mowerSharedReplacements(owner,groups).includes('Free')&&groups.some(group=>mowerSameGroupPrimaryReplacement(this,owner,name,group))}if(!this.dorms.includes(bed))return false;const [room,index]=bed.position,native=this.plan[room]?.[index];return native==='Free'||bed.autoFree&&name!==native&&(!this.operators[native??'']?.multiGroup||this.effectiveFreeSlot(bed))}
 restMoodComplete(name:string):boolean {const op=this.operators[name],mood=mowerDormCandidateMood(this,name);return !!op&&op.restMoodLimit&&mood!==undefined&&(mood>=op.upperLimit||this.alpha&&!op.currentRoom&&op.restMoodReleaseLimit===op.upperLimit)}
 freeRoomExcluded(name:string):boolean {const op=this.operators[name];return this.alpha&&this.freeRoomExclusions.includes(name)&&!!op&&!op.workaholic&&!this.freeBlacklist.includes(name)}
 replacementExhausted(name:string,owner?:MowerOperatorState):boolean{
  const op=this.operators[name]
  if(op?.workaholic||owner?.room.startsWith('dorm'))return false
  if(owner){
   const candidates=owner.multiGroup?mowerSharedReplacements(owner,mowerRestingBindingGroups(this,owner)):owner.replacement
   const ordinary=new Set(candidates.filter(candidate=>candidate!=='Free'&&!isTradeRunOrderOperator(candidate)))
   if(ordinary.size===1&&ordinary.has(name))return false
  }
  return !!op&&hasRestingMood(op,this.nowMicros)&&restingMood(op,this.nowMicros)<=op.lowerLimit
 }
 idleRestChecked(name:string):boolean {const op=this.operators[name],checked=op?.idleRestCheck;return !!op&&!op.currentRoom&&!!checked&&checked[0]>=op.upperLimit&&checked[1]===op.mood&&checked[2]===op.timeStampMicros}
 stopIdleDormSearch():void {if(!this.idleDormSearchExhausted){this.idleDormSearchExhausted=true;this.idleDormSearchStoppedAtMicros=this.nowMicros}}
 refreshIdleDormSearch(reason?:string,names?:Set<string>):boolean {
  if(!reason&&(!this.idleDormSearchExhausted||this.idleDormSearchStoppedAtMicros===undefined||this.nowMicros-this.idleDormSearchStoppedAtMicros<toMowerMicros(1)))return false
  this.idleDormSearchExhausted=false;this.idleDormSearchStoppedAtMicros=undefined
  if(!names)this.dormMoodEstimates.clear()
  for(const name of names??Object.keys(this.operators)){this.dormMoodEstimates.delete(name);const op=this.operators[name];if(op){op.dormMoodFallback='';op.dormMoodPeers={};op.idleRestCheck=undefined}}
  return true
 }
 skipIdleDormRelease(name:string):boolean {
  if(this.useDormFillers&&isMowerDormFiller(name))return true
  if(this.alpha){const op=this.operators[name];return this.freeRoomExcluded(name)||!!(this.freeRoom&&op?.isResting()&&op.dormMoodFallback===op.currentRoom&&!this.freeBlacklist.includes(name)&&!op.workaholic&&hasRestingMood(op,this.nowMicros)&&restingMood(op,this.nowMicros)>=op.upperLimit&&!op.restMoodLimit)}
  if(this.policy.experimentalDormLogic)throw new Error('Experimental dorm exclusions are not yet ported');return false
 }
}
