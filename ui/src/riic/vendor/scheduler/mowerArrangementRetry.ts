// Finite room selection retries and evidence for an exhausted idle pool.
import {OPERATOR_MAP} from '../domain/operators'
import {alphaTradeDormEntryBlocked} from './mowerAlphaDorm'
import {isMowerDormFiller} from './mowerDormFiller'
import {mowerDormCandidateMood} from './mowerSchedulingMood'
import {MowerArrangementError} from './mowerArrangementError'
import {readRosterMap,type RuntimeState} from './rosterRuntime'
import type {MowerSchedulingData} from './mowerSchedulingData'
import type {MowerTask} from './mowerTaskQueue'

export class MowerFreeSelectionError extends MowerArrangementError {
 constructor(room:string,index:number){
  super('Mower Free selection needs an owned idle operator: '+room+'_'+index)
 }
}

/** Native get_free_list includes both registered idle operators and unregistered catalog cards. */
export function mowerFreeCandidateNames(s:RuntimeState,data:MowerSchedulingData,room:string,task:MowerTask,selected:readonly string[]):string[]{
 const forbidden=new Set([...task.backupRetentionReleasedNames,...selected,...Object.values(task.plan).flat(),...(s.config.freeBlacklist??[])])
 const trainee=data.currentOperator('train',0)?.name;if(trainee)forbidden.add(trainee)
 let known=Object.values(data.operators).filter(op=>!op.currentRoom&&!op.workaholic&&!forbidden.has(op.name)&&!data.freeBlacklist.includes(op.name)&&(!op.isHigh()||data.isStandby(op.name))&&!data.restMoodComplete(op.name))
 if(data.useDormFillers)known=known.filter(op=>isMowerDormFiller(op.name)?room.startsWith('dorm'):data.freeRoomExcluded(op.name)||!data.excludedCandidates.has(op.name)&&(mowerDormCandidateMood(data,op.name)??op.mood)<op.upperLimit)
 if(known.some(op=>!op.workshop&&op.currentMood(data.nowMicros)<=22))known=known.filter(op=>!op.workshop)
 const unseen=(data.useDormFillers?[]:s.config.availableIdleOperators??[]).filter(name=>OPERATOR_MAP.has(name)&&!data.operators[name]&&!forbidden.has(name))
 const candidates=[...known.map(op=>op.name),...unseen],morale=readRosterMap(s.morale)
 const admitted=data.alpha&&room.startsWith('dorm')?candidates.filter(name=>!alphaTradeDormEntryBlocked(data,name,mowerDormCandidateMood(data,name)??s.morale[name]??24)):candidates
 return admitted.sort((a,b)=>(morale[a]??24)-(morale[b]??24))
}

/** Only real capacity can reopen a failed Free selection. A duplicate read or elapsed time cannot. */
export function mowerFreeSelectionReady(state:RuntimeState,data:MowerSchedulingData,task:MowerTask):boolean{
 const failure=task.executionFailure?.freeSelection
 if(!failure||failure.plan!==JSON.stringify(task.plan)||failure.metadata!==task.metadata)return true
 const {room}=failure,row=task.plan[room]??[]
 let needed=0
 for(const [index,name] of row.entries()){
  if(name==='Current'){
   const occupant=data.currentOperator(room,index)
   if(occupant&&!row.includes(occupant.name))continue
  }
  if(name==='Free'||name==='Current')needed++
 }
 return !needed||mowerFreeCandidateNames(state,data,room,task,row).length>=needed
}
