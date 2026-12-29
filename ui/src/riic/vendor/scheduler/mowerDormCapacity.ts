import {alphaPosition,alphaRestingTier,mowerMatchReplacements} from './mowerAlphaDorm'
import {mowerArrangementGroupTransitions} from './mowerSharedGroups'
import type {MowerSchedulingData} from './mowerSchedulingData'
import type {MowerTaskPlan} from './mowerTaskQueue'

type Position=readonly [string,number]

/** For one fixed plan, admitting a primary replaces at most one existing resident.
 * A perfect matching works for every bed. With a deficit of one, the residents
 * reachable from the unmatched one by alternating paths are exactly those who
 * can leave and free enough capacity. Larger deficits cannot be fixed by one move. */
function capacityTest(choices:Record<string,string[]>,positions:Map<string,string|null>){
 const match=mowerMatchReplacements(choices,true)!
 const missing=Object.keys(choices).filter(name=>!Object.hasOwn(match,name))
 if(!missing.length)return ()=>true
 if(missing.length>1)return ()=>false
 const owners=new Map(Object.entries(match).map(([name,slot])=>[slot,name]))
 const reached=new Set(missing),allowed=new Set<string>()
 for(const name of reached){
  const position=positions.get(name)
  if(position)allowed.add(position)
  for(const slot of choices[name]!){
   const owner=owners.get(slot)
   if(owner)reached.add(owner)
  }
 }
 return (position:Position)=>allowed.has(alphaPosition(...position))
}

/** Group-managed Free capacity belongs to that group's primaries, independent of physical bed. */
export function mowerDormCapacityTest(data:MowerSchedulingData,name:string,plan:MowerTaskPlan,active:ReadonlySet<string>,inactive:ReadonlySet<string>):(position:Position)=>boolean {
 if(alphaRestingTier(data,name)>2)return ()=>true
 if(!Object.entries(data.plan).some(([room,row])=>room.startsWith('dorm')&&row.some(owner=>owner!=='Free'&&(data.operators[owner]?.replacement.includes('Free')||data.operators[owner]?.groupBindings.some(binding=>binding.replacement.includes('Free'))))))return ()=>true
 const current=new Map<string,string>()
 for(const op of Object.values(data.operators)){
  if(!op.currentRoom)continue
  const slot=alphaPosition(op.currentRoom,op.currentIndex)
  if(!current.has(slot))current.set(slot,op.name)
 }
 const moving=new Set([...Object.values(plan).flat().filter(member=>!['','Current','Free'].includes(member)),name])
 let unrestricted=0
 const capacities:(Set<string>|undefined)[]=[],positions=new Map<string,string|null>()
 for(const bed of data.dorms){
  if(!data.effectiveFreeSlot(bed,inactive,active))continue
  const [room,index]=bed.position,ownerName=data.plan[room]?.[index],owner=data.operators[ownerName??'']
  const groups=owner?.multiGroup?owner.groupBindings.map(binding=>binding.group):[owner?.group??'']
  if(ownerName==='Free')unrestricted++
  capacities.push(ownerName==='Free'?undefined:new Set(groups.filter(group=>owner?.replacementsForGroup(group).includes('Free')&&!inactive.has(group)&&(active.has(group)||data.groupIsResting(group)))))
  let resident=plan[room]?.[index]??'Current'
  const slot=alphaPosition(room,index)
  if(resident==='Current'){resident=current.get(slot)??'';if(moving.has(resident))continue}
  if(!data.operators[resident]||resident===ownerName||alphaRestingTier(data,resident)>2)continue
  // An operator observed in two distinct positions survives either single replacement.
  const previous=positions.get(resident)
  positions.set(resident,previous===undefined||previous===slot?slot:null)
 }
 positions.set(name,null)
 // Any resident can use a plain Free slot. One move removes at most one resident.
 if(unrestricted>=positions.size)return ()=>true
 if(capacities.length+1<positions.size)return ()=>false
 const choices=Object.fromEntries([...positions.keys()].map(resident=>{
  const op=data.operators[resident],groups=op?.multiGroup?op.groupBindings.map(binding=>binding.group):[op?.group??'']
  const allowed=capacities.flatMap((capacity,index)=>capacity===undefined||op?.isHigh()&&!op.room.startsWith('dorm')&&groups.some(group=>capacity.has(group))?[index]:[])
  return [resident,allowed.map(String)]
 }))
 return capacityTest(choices,positions)
}

export function mowerDormCapacityAllows(data:MowerSchedulingData,name:string,position:Position,plan:MowerTaskPlan={},activeGroups:ReadonlySet<string>=new Set()):boolean {
 const transitions={...data.pendingGroupTransitions,...mowerArrangementGroupTransitions(data,plan),...Object.fromEntries([...activeGroups].map(group=>[group,true]))}
 const active=new Set(Object.keys(transitions).filter(group=>transitions[group])),inactive=new Set(Object.keys(transitions).filter(group=>!transitions[group]))
 return mowerDormCapacityTest(data,name,plan,active,inactive)(position)
}
