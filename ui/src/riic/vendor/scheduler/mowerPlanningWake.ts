import {restingThresholdFor} from './mowerOperatorState'
import {readRosterMap,type RuntimeRates,type RuntimeState} from './rosterRuntime'
import type {MowerSchedulingData} from './mowerSchedulingData'
import type {MowerOperatorState} from './mowerOperatorState'

export interface MowerPlanningWake {timeMicros:number;names:string[]}

/** Only a downward threshold crossing creates a wake. A blocked worker already
 * below the threshold waits for existing resource/roster tasks, without polling. */
export function mowerPlanningWakeThreshold(data:MowerSchedulingData,op:MowerOperatorState,exhaustGroups?:ReadonlySet<string>):number|undefined {
 if(!op.isHigh()||op.workaholic||op.isResting()||data.isStandby(op.name)||data.busyRestingNames.has(op.name)||!op.room||['dorm','factory','train'].some(room=>op.room.startsWith(room)))return
 if(op.exhaustRequire)return op.lowerLimit+2
 if(op.group&&(exhaustGroups?.has(op.group)??data.group(op.group).some(name=>data.operators[name]!.exhaustRequire)))return
 const limit=op.lowerLimit+(op.upperLimit-op.lowerLimit)*restingThresholdFor(op,data.policy)
 return data.alpha&&op.customMoodLimit?limit:Math.min(Math.floor(limit),op.upperLimit-2)
}

interface MowerWakeCandidate {name:string;room:string;limit:number}
/** Each interval between roster settlements owns one candidate list. */
export interface MowerWakeWindow {
 data?:MowerSchedulingData
 occupants?:RuntimeState['occupants']
 candidates?:MowerWakeCandidate[]
 noWorkingCovers?:MowerSchedulingData
}
function wakeCandidates(s:RuntimeState,data:MowerSchedulingData):MowerWakeCandidate[] {
 const occupants=readRosterMap(s.occupants),rooms=new Map<string,string>()
 for(const slot of Object.keys(occupants))rooms.set(occupants[slot]!,slot.slice(0,slot.lastIndexOf('_')))
 const operators=Object.values(data.operators)
 // The wake rule considers every group member, including dorm residents.
 const exhaustGroups=new Set<string>()
 for(const op of operators)if(op.exhaustRequire)exhaustGroups.add(op.group)
 const eligible:MowerWakeCandidate[]=[]
 for(const op of operators){
  const room=rooms.get(op.name)
  if(!room||room.startsWith('dorm')||room==='factory'||room==='train')continue
  const limit=mowerPlanningWakeThreshold(data,op,exhaustGroups)
  if(limit!==undefined)eligible.push({name:op.name,room,limit})
 }
 return eligible
}

/** Staffing and policy stay fixed between settlements. Time, morale and work rates do not. */
export function nextMowerMoodPlanningWake(s:RuntimeState,data:MowerSchedulingData,rates:RuntimeRates,window?:MowerWakeWindow):MowerPlanningWake|undefined {
 let eligible=window?.data===data&&window.occupants===s.occupants?window.candidates:undefined
 if(!eligible){
  eligible=wakeCandidates(s,data)
  if(window){window.data=data;window.occupants=s.occupants;window.candidates=eligible}
 }
 const morale=readRosterMap(s.morale)
 let result:MowerPlanningWake|undefined,work:Readonly<Record<string,number>>|undefined
 for(const {name,room,limit} of eligible){
  const mood=morale[name]
  if(mood===undefined||mood<=limit)continue
  work??=rates.snapshotRates?.().work
  const rate=work?.[name]??rates.workRate(name,room,s)
  if(!Number.isFinite(rate)||rate<=0)continue
  // Round the absolute physical deadline, so integration substeps do not rebase
  // the alarm onto a differently rounded scheduler clock.
  const timeMicros=Math.max(data.nowMicros+1,Math.ceil((s.time+(mood-limit)/rate)*3_600_000_000))
  if(!result||timeMicros<result.timeMicros)result={timeMicros,names:[name]}
  else if(timeMicros===result.timeMicros)result.names.push(name)
 }
 return result
}
