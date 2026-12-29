// Shared group followers and fixed-primary swaps, Mower alpha ab0a4e5 (MIT).
import type {MowerSchedulingData} from './mowerSchedulingData'
import type {MowerOperatorState} from './mowerOperatorState'
import type {MowerTaskPlan} from './mowerTaskQueue'
import {mowerMatchReplacements,alphaPosition} from './mowerAlphaDorm'

export type MowerGroupTransitions=Record<string,boolean>
export function mowerArrangementGroupTransitions(data:MowerSchedulingData,plan:MowerTaskPlan):MowerGroupTransitions {
 const transitions:MowerGroupTransitions={}
 for(const [room,row] of Object.entries(plan))row.forEach((name,index)=>{
  const op=data.operators[data.plan[room]?.[index]??'']
  if(!op?.group||!data.isGroupShiftAnchor(op)||['','Current','Free'].includes(name))return
  if(op.multiGroup&&Object.keys(mowerWorkingReplacementAssignments(data,[op.name],plan)).length)return
  if(name===op.name){if(!op.multiGroup||data.groupIsResting(op.group))transitions[op.group]=false}
  else if(op.replacement.includes(name))transitions[op.group]??=true
 })
 // Port of all-zero-mood group confirmation, Mower 8a4ce07e (MIT).
 for(const [group,resting] of Object.entries(data.groupShiftState)){
  if(!resting||!data.isWorkaholicGroup(group))continue
  const members=data.shiftGroupMembers(group).map(name=>data.operators[name]!).filter(op=>!op.multiGroup)
  const returning=members.some(op=>!op.room.startsWith('dorm')&&plan[op.room]?.[op.index]===op.name)
  if(returning&&members.every(op=>{
   const target=plan[op.room]?.[op.index]
   return target===op.name||(target===undefined||target==='Current')&&op.currentRoom===op.room&&op.currentIndex===op.index
  }))transitions[group]=false
 }
 return transitions
}
/** Complete fixed group returns before preview; shared members retain their other bindings. */
export function completeMowerWorkaholicGroupReturn(data:MowerSchedulingData,plan:MowerTaskPlan):void {
 const groups=new Set(Object.entries(plan).flatMap(([room,row])=>room.startsWith('dorm')?[]:row.flatMap((name,index)=>{
  const op=data.operators[name]
  return op&&!op.multiGroup&&op.room===room&&op.index===index&&data.groupIsResting(op.group)&&data.isWorkaholicGroup(op.group)?[op.group]:[]
 })))
 for(const group of groups)for(const name of data.shiftGroupMembers(group)){
  const op=data.operators[name]!,target=plan[op.room]?.[op.index]
  if(!op.multiGroup&&(target===undefined||target==='Current')&&(op.currentRoom!==op.room||op.currentIndex!==op.index))(plan[op.room]??=Array(data.plan[op.room]!.length).fill('Current'))[op.index]=name
 }
}
export function mowerRestingBindingGroups(data:MowerSchedulingData,op:MowerOperatorState,transitions:MowerGroupTransitions={}):string[]{
 return op.groupBindings.filter(binding=>binding.group&&(transitions[binding.group]??data.groupIsResting(binding.group))).map(binding=>binding.group)
}
export function mowerSharedReplacements(op:MowerOperatorState,groups:string[]):string[]{
 return groups.length?op.replacementsForGroup(groups[0]!).filter(name=>groups.slice(1).every(group=>op.replacementsForGroup(group).includes(name))):[...op.replacement]
}
export function mowerSameGroupPrimaryReplacement(data:MowerSchedulingData,op:MowerOperatorState,name:string,group?:string):boolean {
 if(group===undefined&&op.multiGroup){const bindings=mowerRestingBindingGroups(data,op);if(bindings.length)return bindings.some(binding=>mowerSameGroupPrimaryReplacement(data,op,name,binding))}
 group??=op.group
 const cover=data.operators[name]
 return !!group&&op.name!==name&&op.isHigh()&&!!cover?.isHigh()&&(cover.multiGroup?cover.groupBindings.some(binding=>binding.group===group):cover.group===group)&&op.replacementsForGroup(group).includes(name)
}
export function commitMowerGroupShifts(data:MowerSchedulingData,transitions:MowerGroupTransitions):void {
 const operators=Object.values(data.operators),groups=new Set<string>(),followers:MowerOperatorState[]=[]
 for(const op of operators){
  if(op.multiGroup){
   followers.push(op)
   for(const binding of op.groupBindings)if(binding.group)groups.add(binding.group)
  }else if(op.group)groups.add(op.group)
 }
 for(const group of groups)data.groupShiftState[group]??=data.groupIsResting(group)
 for(const [group,resting] of Object.entries(transitions))if(data.groupShiftState[group]!==resting){delete data.groupRecoveryFullMembers[group];delete data.groupRecoveryReturnMicros[group]}
 Object.assign(data.groupShiftState,transitions)
 for(const op of followers){
  if(op.independentRest){op.group='';op.replacement=[...op.replacementsForGroup('')];continue}
  if(op.shiftGroup){op.group=op.shiftGroup;op.replacement=[...op.replacementsForGroup(op.group)];continue}
  const resting=mowerRestingBindingGroups(data,op)
  if(resting.length){op.group=resting.includes(op.group)?op.group:resting[0]!;op.replacement=[...op.replacementsForGroup(op.group)]}
 }
}
export function mowerWorkingReplacementAssignments(data:MowerSchedulingData,names:Iterable<string>,plan:MowerTaskPlan={}):Record<string,string> {
 const departing=new Set(names),sources=new Map<string,string>(),assignments:Record<string,string>={}
 for(const name of departing){
  const op=data.operators[name];if(!op?.currentRoom||op.isResting())continue
  const target=plan[op.currentRoom]?.[op.currentIndex]
  if(!target||target==='Current'||target===name)sources.set(alphaPosition(op.currentRoom,op.currentIndex),name)
 }
 for(const [room,row] of Object.entries(plan))if(!room.startsWith('dorm'))row.forEach((name,index)=>{if(departing.has(name))sources.set(alphaPosition(room,index),name)})
 for(const [position,name] of sources){
  const [room,index]=position.split('\0'),op=data.operators[name]!
  if(room===op.room&&Number(index)===op.index)continue
  const owner=data.operators[data.plan[room!]?.[Number(index)]??'']
  if(owner&&!departing.has(owner.name)&&(owner.multiGroup?owner.groupBindings.some(binding=>mowerSameGroupPrimaryReplacement(data,owner,name,binding.group)):mowerSameGroupPrimaryReplacement(data,owner,name)))assignments[owner.name]=name
 }
 return assignments
}
/** Shared followers may retain their working cover; a move still requires source handoff. */
export function mowerWorkingReplacementBlocked(data:MowerSchedulingData,names:Iterable<string>,plan:MowerTaskPlan={},requestGroups?:readonly string[]):boolean {
 const members=[...names],groups=new Set(requestGroups??data.shiftRequestGroups(members))
 return Object.entries(mowerWorkingReplacementAssignments(data,members,plan)).some(([owner,name])=>!data.operators[name]!.multiGroup||data.isGroupShiftAnchor(data.operators[name]!)&&groups.has(data.operators[name]!.group)||Object.entries(plan).some(([room,row])=>row.some((target,index)=>target===name&&(room!==data.operators[owner]!.room||index!==data.operators[owner]!.index))))
}
/** Mutates only the caller's plan, and only after every shared cover has a matching. */
export function normalizeMowerSharedArrangement(data:MowerSchedulingData,plan:MowerTaskPlan,transitions=mowerArrangementGroupTransitions(data,plan),explicitSlots:ReadonlySet<string>=new Set()):boolean {
 const shifting=Object.entries(transitions).flatMap(([group,resting])=>resting?data.shiftGroupMembers(group):[])
 if(mowerWorkingReplacementBlocked(data,shifting,plan,Object.keys(transitions).filter(group=>transitions[group])))return false
 const followers=Object.values(data.operators).filter(op=>op.multiGroup&&!explicitSlots.has(alphaPosition(op.room,op.index))&&(op.index<(plan[op.room]?.length??0)||op.groupBindings.some(binding=>binding.group in transitions)))
 if(!followers.length)return true
 const managed=new Set(followers.map(op=>op.room+'\0'+op.index))
 const reserved=new Set([...data.reservedProductReplacements,...Object.entries(plan).flatMap(([room,row])=>row.filter((name,index)=>!managed.has(room+'\0'+index)&&!['','Current','Free'].includes(name)))])
 const departing=new Set(followers.filter(op=>op.currentRoom===op.room&&op.currentIndex===op.index&&mowerRestingBindingGroups(data,op,transitions).length).map(op=>op.name))
 const changes:Record<string,string>={},options:Record<string,string[]>={}
 for(const op of followers){
  const groups=mowerRestingBindingGroups(data,op,transitions),target=plan[op.room]?.[op.index],actual=data.currentOperator(op.room,op.index)
  const bindingTransition=op.groupBindings.some(binding=>!!binding.group&&binding.group in transitions)
  const personalRest=op.independentRest&&(op.isResting()||!!data.getDormByName(op.name))&&(bindingTransition||target!==op.name)
  if(!groups.length&&!personalRest){if(bindingTransition)changes[op.name]=op.name;continue}
  const candidates=mowerSharedReplacements(op,groups)
  if(!candidates.length)return false
  if(candidates.includes('Free')&&op.room.startsWith('dorm')){
   let desired=target&&![op.name,'Current'].includes(target)?target:actual&&actual.name!==op.name?actual.name:'Free'
   if((!target||[op.name,'Current'].includes(target))&&actual&&Object.entries(plan).some(([room,row])=>row.some((name,index)=>name===actual.name&&(room!==op.room||index!==op.index))))desired='Free'
   if(!['','Current','Free'].includes(desired)){const resident=data.operators[desired];options[op.name]=reserved.has(desired)||data.excludedCandidates.has(desired)&&!!resident?.currentRoom&&!resident.isResting()?[]:[desired]}
   else changes[op.name]=desired
   continue
  }
  options[op.name]=[...new Set([actual?.name,target,...candidates])].filter((name):name is string=>!!name&&candidates.includes(name)).filter(name=>{
   const cover=data.operators[name];if(reserved.has(name)||data.excludedCandidates.has(name)||!cover)return false
   const released=plan[cover.currentRoom]?.[cover.currentIndex]
   return actual?.name===name||!cover.currentRoom||cover.isResting()&&!data.dormReplacementForSlot(name,cover.currentRoom,cover.currentIndex)||!!released&&!['Current',name].includes(released)||(departing.has(name)||Object.values(plan).some(row=>row.includes(name)))&&groups.some(group=>mowerSameGroupPrimaryReplacement(data,op,name,group))
  })
 }
 const matched=mowerMatchReplacements(options);if(!matched)return false
 Object.assign(changes,matched)
 for(const [name,target] of Object.entries(changes)){
  const op=data.operators[name]!,desired=data.currentOperator(op.room,op.index)?.name===target?'Current':target
  if(desired!=='Current'||plan[op.room])(plan[op.room]??=Array(data.plan[op.room]!.length).fill('Current'))[op.index]=desired
 }
 for(const [room,row] of Object.entries(plan))if(row.every(name=>name==='Current'))delete plan[room]
 return true
}
