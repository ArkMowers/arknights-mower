import {describe,expect,it} from 'vitest'
import {advanceRoster,createRosterRuntime,nextRosterActionHours,settleRoster,type RuntimeConfig,type RuntimeState} from './rosterRuntime'
import {getMowerSourceRuntime,settleMowerSource} from './mowerSourceRuntime'
import {MowerDormState} from './mowerSchedulingData'
import {MowerOperatorState} from './mowerOperatorState'
import {mowerUrgentRecallBlocked} from './mowerUrgentRecovery'
import {MowerTask,MOWER_TASK_TYPES as T,toMowerMicros} from './mowerTaskQueue'
import {nextMowerMoodPlanningWake} from './mowerPlanningWake'
import {mowerResting} from './mowerOrdinaryPlanning'
import {planMowerAlphaMetadata} from './mowerAlphaMetadata'

function sameGroupRecallFixture(sameGroup=true,ordinary=false){
 const rows:NonNullable<RuntimeConfig['mowerSourcePlan']>={
  room_1_1:[{agent:'A',group:'a',replacement:['X']}],
  room_1_2:[{agent:'B',group:'b',replacement:['X']}],
  room_1_3:[{agent:'C',group:sameGroup?'b':'c',replacement:['D']}],
  room_2_1:[{agent:'D',group:'b',replacement:['W']}],
  dormitory_1:['K1','K2','Free','Free','Free'].map(agent=>({agent,group:'',replacement:[]})),
 }
 const config:RuntimeConfig={mowerAlpha:true,mowerRunOrderEnabled:false,mowerTaskScheduling:{adjustForRunOrders:false},mowerSourcePlan:rows,
  positions:Object.entries(rows).flatMap(([room,row])=>row.flatMap((slot,index)=>slot.agent==='Free'?[]:[{id:room+'_'+index,roomId:room,primary:slot.agent,candidates:slot.replacement,group:slot.group,permanent:room.startsWith('dorm'),dormitory:room.startsWith('dorm')}])),
  beds:[2,3,4].map(index=>({id:'dormitory_1_'+index,roomId:'dormitory_1',vip:index===2})),initialMorale:{A:ordinary?3:0,B:20,C:20,D:20,X:24,W:24},idleOperators:['Idle1','Idle2','Idle3'],
  mowerPolicy:{restingThreshold:.65,powerPlantCount:2,opeRestingPriority:[]},mowerSourceRules:{workaholic:[],exhaustRequire:ordinary?[]:['A'],restInFull:['A'],lowPriority:[],refreshDrained:[],lingMode:0},mowerRunLoopClock:{minimumClockStepMicros:1,notificationSleepMicros:1_000_000}}
 const state=createRosterRuntime(config),source=getMowerSourceRuntime(state),data=source.data
 source.initial=false;source.firstInit=false
 state.occupants={room_1_1_0:'A',room_1_2_0:'X',room_1_3_0:'D',room_2_1_0:'W',dormitory_1_0:'K1',dormitory_1_1:'K2'}
 state.bedOccupants={dormitory_1_2:'B',dormitory_1_3:'C'}
 for(const op of Object.values(data.operators)){
  const entry=Object.entries({...state.occupants,...state.bedOccupants}).find(([,name])=>name===op.name),position=entry?.[0],split=position?.lastIndexOf('_')??-1
  Object.assign(op,{currentRoom:position?.slice(0,split)??'',currentIndex:position?Number(position.slice(split+1)):-1,mood:state.morale[op.name]??24,timeStampMicros:0,depletionRate:position?.startsWith('dorm')?0:1})
 }
 data.dorms=[new MowerDormState(['dormitory_1',2],'B',toMowerMicros(1)),new MowerDormState(['dormitory_1',3],'C',toMowerMicros(1)),new MowerDormState(['dormitory_1',4])]
 data.groupShiftState={a:false,b:true,...(!sameGroup?{c:true}:{})}
 const task=new MowerTask({time:0,type:T.EXHAUST_OFF,metadata:'A'})
 task.ordinaryCoordination=ordinary;task.coordinationRequestNames=ordinary?['A']:[]
 source.queue.tasks=[task]
 return {state,source,task}
}

const rates={workRate:()=>1,recoveryRate:(name:string)=>name==='A'?1:4,forecastRates:(state:RuntimeState)=>({work:Object.fromEntries(Object.keys(state.morale).map(name=>[name,1])),recovery:Object.fromEntries(Object.keys(state.morale).map(name=>[name,name==='A'?1:4]))})}
function fixture(alternates=['Y'],third?:'chain'|'occupied'|'working'){
 const rows:NonNullable<RuntimeConfig['mowerSourcePlan']>={room_1_1:[{agent:'A',group:'a',replacement:['X',...alternates]}],room_1_2:[{agent:'B',group:'b',replacement:['X']}],dormitory_1:[...['K1','K2'].map(agent=>({agent,group:'',replacement:[]})),...['Free','Free','Free'].map(agent=>({agent,group:'',replacement:[]}))]}
 if(third)rows.room_1_3=[{agent:'C',group:'c',replacement:third==='chain'?['Y','Z']:['Y']}]
 const config:RuntimeConfig={mowerAlpha:true,mowerSourcePlan:rows,positions:Object.entries(rows).flatMap(([room,row])=>row.flatMap((slot,index)=>slot.agent==='Free'?[]:[{id:`${room}_${index}`,roomId:room,primary:slot.agent,candidates:slot.replacement,group:slot.group,permanent:room.startsWith('dorm'),dormitory:room.startsWith('dorm')}])),beds:[2,3,4].map(index=>({id:`dormitory_1_${index}`,roomId:'dormitory_1',vip:index===2})),initialMorale:{A:4,C:third==='working'?16:4,B:0,X:24,Y:24,Z:24},idleOperators:['Idle1','Idle2','Idle3'],mowerPolicy:{restingThreshold:.65,powerPlantCount:2,opeRestingPriority:[]},mowerSourceRules:{workaholic:[],exhaustRequire:['B'],restInFull:['A','B',...(third?['C']:[])],lowPriority:[],refreshDrained:[],lingMode:0},mowerRunLoopClock:{minimumClockStepMicros:1,notificationSleepMicros:1_000_000}}
 const state=createRosterRuntime(config),source=getMowerSourceRuntime(state),data=source.data
 source.initial=false
 for(const position of config.positions){const op=data.operators[position.primary]!;Object.assign(op,{currentRoom:position.roomId,currentIndex:Number(position.id.slice(position.id.lastIndexOf('_')+1)),mood:state.morale[op.name]??24,timeStampMicros:0,depletionRate:1})}
 state.occupants.room_1_1_0='X';state.bedOccupants.dormitory_1_2='A'
 Object.assign(data.operators.A!,{currentRoom:'dormitory_1',currentIndex:2,mood:4,timeStampMicros:0})
 Object.assign(data.operators.X!,{currentRoom:'room_1_1',currentIndex:0,mood:24,timeStampMicros:0,depletionRate:1})
 data.dorms=[new MowerDormState(['dormitory_1',2],'A',toMowerMicros(20)),new MowerDormState(['dormitory_1',3]),new MowerDormState(['dormitory_1',4])]
 if(third&&third!=='working'){
  state.occupants.room_1_3_0='Y';state.bedOccupants.dormitory_1_3='C'
  Object.assign(data.operators.C!,{currentRoom:'dormitory_1',currentIndex:3,mood:4,timeStampMicros:0})
  Object.assign(data.operators.Y!,{currentRoom:'room_1_3',currentIndex:0,mood:24,timeStampMicros:0,depletionRate:1})
  data.dorms[1]=new MowerDormState(['dormitory_1',3],'C',toMowerMicros(5))
 }
 for(const op of Object.values(data.operators))if(op.timeStampMicros===undefined)op.timeStampMicros=0
 source.queue.tasks=[new MowerTask({type:T.EXHAUST_OFF,metadata:'B'}),new MowerTask({time:20,type:T.SHIFT_ON,plan:{room_1_1:['A']}})]
 return {state,source}
}
function dispatchUntil(state:RuntimeState,done:()=>boolean,maxSteps=50,activeRates=rates){
 for(let n=0;n<maxSteps&&!done();n++){
  settleRoster(state,activeRates)
  if(!done())advanceRoster(state,Math.max(nextRosterActionHours(state,activeRates),1/3_600_000_000),activeRates)
 }
 expect(done(),JSON.stringify({time:state.time,occupants:state.occupants,beds:state.bedOccupants,tasks:getMowerSourceRuntime(state).queue.tasks.map(task=>({type:task.type.key,plan:task.plan,time:task.timeMicros,failure:task.executionFailure?.reason})),diagnostics:state.diagnostics})).toBe(true)
 expect(state.diagnostics.filter(d=>/exception/.test(d.code))).toEqual([])
}

describe('replacement coordination through source runtime',()=>{
 it.each(['partial','different','dorm','retained','backup','urgent','empty','unconfirmed'])('preserves a %s support plan when admission is still blocked',kind=>{
  const {state,source}=fixture([],'chain')
  source.data.operators.B!.exhaustRequire=false;state.config.mowerSourceRules!.exhaustRequire=[]
  const task=new MowerTask({type:T.SELF_CORRECTION,plan:{room_1_1:['X']}})
  task.exhaustSupport=task.ordinaryCoordination=true;task.coordinationRequestNames=['B']
  if(kind==='partial')task.plan.room_1_3=['Z']
  if(kind==='different')task.plan={room_1_3:['Z']}
  if(kind==='dorm')task.plan.dormitory_1=['Current','Current','A']
  if(kind==='retained')task.executionRetained=true
  if(kind==='backup')task.backupExplicitSlots.add('room_1_1\u00000')
  if(kind==='urgent')task.urgentRecoveryRequestNames=['B']
  if(kind==='empty')task.plan.room_1_1=['Current']
  if(kind!=='unconfirmed')task.completedCoverMoves=structuredClone(task.plan)
  source.queue.tasks[0]=task
  settleMowerSource(state,rates)
  expect(source.queue.tasks.includes(task)).toBe(true)
  expect(task.executionFailure).toBeDefined()
  expect(state.occupants).toMatchObject({room_1_1_0:'X',room_1_2_0:'B'})
  expect(state.bedOccupants.dormitory_1_2).toBe('A')
 })
 it.each([false,true])('checks whether a resumed departure actually moved the pending cover: %s',moved=>{
  const {state,source}=fixture([])
  source.data.operators.B!.exhaustRequire=false;state.config.mowerSourceRules!.exhaustRequire=[]
  const pending=new MowerTask({type:T.SELF_CORRECTION,plan:{room_1_1:['X']}})
  pending.exhaustSupport=pending.ordinaryCoordination=true;pending.coordinationRequestNames=['B']
  source.queue.tasks[0]=pending
  const departure=new MowerTask({type:T.SHIFT_OFF,plan:{room_1_1:['X']}})
  departure.ordinaryCoordination=true;departure.coordinationRequestNames=['A']
  const positions:Record<string,[string,number]>={X:moved?['',-1]:['room_1_1',0]}
  // Resume at the room-return boundary. The fixture already reflects the
  // physical result, so only the pre-arrangement positions differ here.
  source.execution={task:departure,steps:(function*(){return true})(),wakeMicros:0,intent:departure.plan,data:source.data,positions}
  settleMowerSource(state,rates)
  expect(source.runReturn?.wakeMicros).toBeGreaterThan(0)
  advanceRoster(state,nextRosterActionHours(state,rates),rates)
  settleMowerSource(state,rates)
  expect(source.queue.tasks.includes(pending)).toBe(!moved)
  expect(state.occupants).toMatchObject({room_1_1_0:'X',room_1_2_0:'B'})
  expect(state.bedOccupants.dormitory_1_2).toBe('A')
 })
 it('retires a sibling’s already applied cover edit after a failed replan without granting the requester a bed',()=>{
  const {state,source}=fixture([])
  source.data.operators.B!.exhaustRequire=false;state.config.mowerSourceRules!.exhaustRequire=[]
  const stale=new MowerTask({type:T.SELF_CORRECTION,plan:{room_1_1:['X']}})
  stale.exhaustSupport=stale.ordinaryCoordination=true;stale.coordinationRequestNames=['B']
  stale.completedCoverMoves=structuredClone(stale.plan)
  source.queue.tasks[0]=stale
  settleMowerSource(state,rates)
  expect(stale.executionFailure).toBeUndefined()
  expect(source.queue.tasks.includes(stale)).toBe(false)
  expect(state.occupants).toMatchObject({room_1_1_0:'X',room_1_2_0:'B'})
  expect(state.bedOccupants.dormitory_1_2).toBe('A')
  expect(nextRosterActionHours(state,rates)).toBeGreaterThan(0)
 })
 it.each([false,true].flatMap(restInFull=>[2.05,4.99,5,5.01,12].map(mood=>({restInFull,mood}))))('restores preferred covers at the rescue line unless full recovery is required: $mood, full=$restInFull',({mood,restInFull})=>{
  const {state,source}=fixture(['Y']),data=source.data
  const target=restInFull?12:5
  Object.assign(data.policy,{restingThreshold:.6,rescueThreshold:.5})
  state.occupants.room_1_1_0='Y';state.bedOccupants.dormitory_1_3='X'
  Object.assign(data.operators.Y!,{currentRoom:'room_1_1',currentIndex:0,mood:12,timeStampMicros:0})
  Object.assign(data.operators.X!,{currentRoom:'dormitory_1',currentIndex:3,mood,lowerLimit:2,upperLimit:12,restInFull,timeStampMicros:0})
  state.morale.X=mood
  data.dorms[1]=new MowerDormState(['dormitory_1',3],'X',toMowerMicros(12-mood))
  source.queue.tasks=[]
  for(let attempt=0;attempt<3;attempt++){
   planMowerAlphaMetadata(data,source.queue,[])
   const restores=source.queue.tasks.filter(task=>task.preferredReplacementRestore)
   expect(restores).toHaveLength(mood<target?0:1)
   if(mood>=target)expect(restores[0]!.plan).toEqual({room_1_1:['X']})
  }
  expect(data.currentOperator('room_1_1',0)?.name).toBe('Y')
  expect(data.operators.X!.currentRoom).toBe('dormitory_1')
  if(mood<target){
   data.operators.X!.mood=target;state.morale.X=target
   planMowerAlphaMetadata(data,source.queue,[])
   expect(source.queue.tasks.find(task=>task.preferredReplacementRestore)?.plan).toEqual({room_1_1:['X']})
  }
 })
 it.each([false,true].flatMap(predictiveMoodControl=>['patrol','planning'].map(recheck=>({predictiveMoodControl,recheck}))))('requires full-recovery endurance despite $recheck with saved mood mode=$predictiveMoodControl',({predictiveMoodControl,recheck})=>{
  const {state,source}=fixture([],recheck==='planning'?'working':undefined)
  state.config.mowerPolicy!.predictiveMoodControl=predictiveMoodControl
  source.data.policy.predictiveMoodControl=predictiveMoodControl
  state.config.mowerSourceRules!.restInFull=['B'];source.data.operators.A!.restInFull=false
  source.data.operators.B!.exhaustRequire=false;state.config.mowerSourceRules!.exhaustRequire=[]
  source.queue.tasks[0]!.ordinaryCoordination=true
  if(recheck==='planning'){
   source.planningWake=nextMowerMoodPlanningWake(state,source.data,rates)
   expect(source.planningWake).toEqual({timeMicros:toMowerMicros(1),names:['C']})
  }else source.queue.tasks.push(new MowerTask({time:1}))
  settleMowerSource(state,rates)
  expect(source.queue.tasks.some(task=>task.exhaustSupport)).toBe(false)
  expect(state.occupants.room_1_1_0).toBe('X')
  expect(state.occupants.room_1_2_0).toBe('B')
  expect(Object.values(state.bedOccupants)).toContain('A')
 })
 it.each([{mood:4,rate:1,allowed:false,ordinary:true},{mood:4,rate:1,allowed:true,ordinary:false},{mood:20,rate:1,allowed:true,ordinary:true}])('recall feasibility uses remaining work endurance: $mood mood, $rate depletion',({mood,rate,allowed,ordinary})=>{
  const {state,source}=fixture([])
  state.config.mowerSourceRules!.restInFull=['B'];source.data.operators.A!.restInFull=false
  source.queue.tasks[0]!.ordinaryCoordination=ordinary
  if(ordinary){source.data.operators.B!.exhaustRequire=false;state.config.mowerSourceRules!.exhaustRequire=[]}
  state.morale.A=mood;Object.assign(source.data.operators.A!,{mood,depletionRate:rate})
  source.data.getDormByName('A')![1].timeMicros=toMowerMicros(24-mood)
  settleMowerSource(state,rates)
  const support=source.queue.tasks.find(task=>task.exhaustSupport)
  if(allowed){
   expect(support?.plan).toEqual({room_1_1:['A']})
   dispatchUntil(state,()=>state.occupants.room_1_1_0==='A'&&state.occupants.room_1_2_0==='X'&&Object.values(state.bedOccupants).includes('B'))
   expect(source.data.urgentRecoverySupporters.B).toEqual(['A'])
   expect(mowerUrgentRecallBlocked(source.data,['A'])).toBe(true)
   dispatchUntil(state,()=>state.occupants.room_1_2_0==='B',100)
   expect(source.data.urgentRecoverySupporters.B).toBeUndefined()
   expect(mowerUrgentRecallBlocked(source.data,['A'])).toBe(false)
   if(ordinary)expect(state.morale.A).toBeGreaterThan(0)
  }else{
   expect(support).toBeUndefined()
   expect(state.occupants.room_1_1_0).toBe('X')
   expect(Object.values(state.bedOccupants)).toContain('A')
  }
 })
 it.each([false,true])('requires observed or explicitly simulated mood for an unread training occupant: %s',known=>{
  const {state,source}=fixture([])
  state.config.mowerSourceRules!.restInFull=['B'];source.data.operators.A!.restInFull=false
  source.queue.tasks[0]!.ordinaryCoordination=true
  source.data.operators.B!.exhaustRequire=false;state.config.mowerSourceRules!.exhaustRequire=[]
  state.morale.A=20;Object.assign(source.data.operators.A!,{mood:20,depletionRate:1})
  source.data.getDormByName('A')![1].timeMicros=toMowerMicros(4)
  state.config.positions.push({id:'train_0',roomId:'train',primary:'K',candidates:[]})
  state.occupants.train_0='K';state.morale.K=24
  source.data.plan.train=['K'];source.data.operators.K=new MowerOperatorState({name:'K',room:'train',index:0,currentRoom:'train',currentIndex:0,mood:24})
  const activeRates={...rates,...(known?{forecastMoods:(physical:RuntimeState)=>({...physical.morale})}:{})}
  settleMowerSource(state,activeRates)
  expect(source.queue.tasks.some(task=>task.exhaustSupport)).toBe(known)
  expect(source.data.operators.K!.timeStampMicros).toBeUndefined()
  if(known)dispatchUntil(state,()=>state.occupants.room_1_1_0==='A'&&state.occupants.room_1_2_0==='X'&&Object.values(state.bedOccupants).includes('B'),50,activeRates)
 })
 it.each([false,true])('preserves the original handoff if a backup makes a recall unsafe, alternate exhausted=%s',alternate=>{
  const {state,source}=fixture(alternate?['Y']:[])
  state.config.mowerSourceRules!.restInFull=['B'];source.data.operators.A!.restInFull=false
  state.morale.A=20;Object.assign(source.data.operators.A!,{mood:20,depletionRate:1})
  source.data.getDormByName('A')![1].timeMicros=toMowerMicros(4)
  source.queue.tasks[0]!.ordinaryCoordination=true
  source.data.operators.B!.exhaustRequire=false;state.config.mowerSourceRules!.exhaustRequire=[]
  const changingRates={...rates,forecastRates:(projected:RuntimeState)=>{const forecast=rates.forecastRates(projected);return {...forecast,work:{...forecast.work,A:projected.mowerSource?.data.planConditions[0]?5:1}}}}
  settleMowerSource(state,changingRates)
  const support=source.queue.tasks.find(task=>task.exhaustSupport)!
  expect(support).toBeDefined()
  const original=structuredClone(support.plan),time=support.timeMicros
  if(alternate){
   expect(original.room_1_1).toEqual(['Y'])
   source.data.operators.Y!.mood=0;state.morale.Y=0
  }
  const activations:boolean[][]=[]
  source.data.planConditions=[false]
  state.mowerShiftModel={count:1,evaluate:data=>[data.operators.A!.currentRoom==='room_1_1'],swap:(data,conditions)=>{data.planConditions=[...conditions];return data},transition:()=>({}),activate:conditions=>{activations.push([...conditions])}}
  for(let attempt=0;attempt<20&&!support.executionFailure;attempt++){
   settleMowerSource(state,changingRates)
   if(!support.executionFailure)advanceRoster(state,Math.max(nextRosterActionHours(state,changingRates),1/3_600_000_000),changingRates)
  }
  expect(support.executionFailure).toBeDefined()
  expect(support.timeMicros).toBe(time)
  expect(support.plan).toEqual(original)
  expect(state.occupants.room_1_1_0).toBe('X')
  expect(Object.values(state.bedOccupants)).toContain('A')
  expect(activations).toEqual([])
 })
 it('offers a contested handoff to just one waiting group in each planning pass',()=>{
  const {source}=fixture(['Y'],'working'),{data,queue}=source
  data.operators.B!.exhaustRequire=false
  Object.assign(data.operators.C!,{replacement:['X'],mood:1})
  queue.tasks=[]
  mowerResting(data,queue)
  const supports=queue.tasks.filter(task=>task.exhaustSupport)
  expect(supports).toHaveLength(1)
  expect(supports[0]!.coordinationRequestNames).toEqual(['B'])
  expect(supports[0]!.plan).toEqual({room_1_1:['Y']})
 })
 it('coordinates an ordinary blocked rest without requiring the use-up flag',()=>{
  const {state,source}=fixture()
  state.config.mowerSourceRules!.exhaustRequire=[]
  source.data.operators.B!.exhaustRequire=false
  source.queue.tasks=[new MowerTask({type:T.NOT_SPECIFIC})]
  dispatchUntil(state,()=>state.occupants.room_1_1_0==='Y'&&state.occupants.room_1_2_0==='X'&&Object.values(state.bedOccupants).includes('B'))
  expect(Object.values(state.bedOccupants)).toContain('A')
  expect(state.events.filter(event=>event.type==='shift-on'&&event.operators.includes('A'))).toEqual([])
 })
 it('moves a connected third cover before freeing the only replacement for B',()=>{
  const {state,source}=fixture(['Y'],'chain')
  settleMowerSource(state,rates)
  expect(source.queue.tasks.find(task=>task.exhaustSupport)?.plan).toEqual({room_1_3:['Z'],room_1_1:['Y']})
  dispatchUntil(state,()=>state.occupants.room_1_1_0==='Y'&&state.occupants.room_1_2_0==='X'&&state.occupants.room_1_3_0==='Z'&&Object.values(state.bedOccupants).includes('B'))
  expect(Object.values(state.bedOccupants)).toEqual(expect.arrayContaining(['A','B','C']))
  expect(state.events.filter(event=>event.type==='shift-on'&&event.operators.some(name=>['A','C'].includes(name)))).toEqual([])
 })
 it('keeps the released preferred cover available for a third waiting group before restoring it',()=>{
  const {state,source}=fixture(['Y'],'chain')
  state.config.freeBlacklist=['X'];source.data.freeBlacklist=['X']
  state.occupants.room_1_3_0='C';delete state.bedOccupants.dormitory_1_3
  Object.assign(source.data.operators.C!,{currentRoom:'room_1_3',currentIndex:0,mood:24,replacement:['X']});state.morale.C=24
  Object.assign(source.data.operators.Y!,{currentRoom:'',currentIndex:-1});source.data.dorms[1]!.reset()
  state.config.mowerSourcePlan!.room_1_3![0]!.replacement=['X']
  dispatchUntil(state,()=>state.occupants.room_1_1_0==='Y'&&state.occupants.room_1_2_0==='X'&&Object.values(state.bedOccupants).includes('B'))
  state.morale.C=0;Object.assign(source.data.operators.C!,{mood:0,timeStampMicros:source.data.nowMicros})
  source.queue.tasks.push(new MowerTask({time:state.time,type:T.EXHAUST_OFF,metadata:'C'}))
  dispatchUntil(state,()=>state.occupants.room_1_2_0==='B'&&state.occupants.room_1_3_0==='X'&&Object.values(state.bedOccupants).includes('C'),100)
  expect(state.occupants.room_1_1_0).toBe('Y')
  expect(Object.values(state.bedOccupants)).toContain('A')
  dispatchUntil(state,()=>state.occupants.room_1_3_0==='C'&&state.occupants.room_1_1_0==='X',100)
  expect(state.time).toBeLessThan(20)
  expect(Object.values(state.bedOccupants)).toContain('A')
 })
 it('does not steal a third group cover when that group has no alternative or safe recall',()=>{
  const {state,source}=fixture(['Y'],'occupied')
  const original=source.queue.tasks[0]!
  settleMowerSource(state,rates)
  expect(source.queue.tasks.some(task=>task.exhaustSupport)).toBe(false)
  expect(state.occupants.room_1_1_0).toBe('X')
  expect(state.occupants.room_1_3_0).toBe('Y')
  expect(Object.values(state.bedOccupants)).toEqual(expect.arrayContaining(['A','C']))
  expect(source.queue.tasks).toContain(original)
  expect(original.timeMicros).toBe(0)
  const dispatches=source.trace.filter(item=>item.type==='EXHAUST_OFF'&&item.metadata==='B').length
  for(let attempt=0;attempt<12;attempt++)settleMowerSource(state,rates)
  expect(source.trace.filter(item=>item.type==='EXHAUST_OFF'&&item.metadata==='B')).toHaveLength(dispatches)
  expect(source.queue.tasks).toContain(original)
  expect(original.timeMicros).toBe(0)
  // A confirmed C return releases Y, making A→Y and B→X feasible.
  state.morale.C=24;Object.assign(source.data.operators.C!,{mood:24,timeStampMicros:source.data.nowMicros})
  source.queue.tasks.push(new MowerTask({time:state.time,type:T.SHIFT_ON,plan:{room_1_3:['C']}}))
  dispatchUntil(state,()=>state.occupants.room_1_3_0==='C'&&state.occupants.room_1_1_0==='Y'&&state.occupants.room_1_2_0==='X'&&Object.values(state.bedOccupants).includes('B'))
  expect(source.queue.tasks).not.toContain(original)
 })
 it('leaves ordinary contention in planning until a reservation releases, then restores its preferred cover',()=>{
  const {state,source}=fixture()
  state.config.mowerSourceRules!.exhaustRequire=[];source.data.operators.B!.exhaustRequire=false
  source.queue.tasks=[new MowerTask({type:T.NOT_SPECIFIC})]
  source.data.busyRestingNames.add('Y')
  for(let attempt=0;attempt<3;attempt++)settleMowerSource(state,rates)
  expect(source.queue.tasks.some(task=>task.type===T.EXHAUST_OFF&&task.metadata==='B')).toBe(false)
  expect(source.queue.tasks.some(task=>task.executionFailure)).toBe(false)
  expect(state.occupants.room_1_2_0).toBe('B')
  expect(Object.values(state.bedOccupants)).toContain('A')
  expect(source.data.operators.B!.exhaustRequire).toBe(false)
  expect(source.queue.tasks.some(task=>task.exhaustSupport)).toBe(false)
  const timestamp=source.data.operators.Y!.timeStampMicros
  source.data.busyRestingNames.delete('Y')
  source.queue.tasks.push(new MowerTask({time:state.time}))
  dispatchUntil(state,()=>state.occupants.room_1_1_0==='Y'&&state.occupants.room_1_2_0==='X'&&Object.values(state.bedOccupants).includes('B'))
  expect(timestamp).toBe(0)
  expect(source.queue.tasks.some(task=>task.type===T.EXHAUST_OFF&&task.metadata==='B')).toBe(false)
  dispatchUntil(state,()=>state.occupants.room_1_2_0==='B'&&state.occupants.room_1_1_0==='X',100)
  expect(Object.values(state.bedOccupants)).toContain('A')
  expect(state.time).toBeLessThan(20)
 })
 it('consumes a retained rest request already completed by another combined shift',()=>{
  const {state,source}=fixture([]),original=source.queue.tasks[0]!
  settleMowerSource(state,rates)
  expect(original.executionFailure).toBeDefined()
  state.morale.A=24;Object.assign(source.data.operators.A!,{mood:24,timeStampMicros:source.data.nowMicros})
  source.queue.tasks.push(new MowerTask({time:state.time,type:T.SHIFT_OFF,plan:{room_1_1:['A'],room_1_2:['X'],dormitory_1:['K1','K2','B','Free','Free']}}))
  dispatchUntil(state,()=>Object.values(state.bedOccupants).includes('B')&&!source.queue.tasks.includes(original))
  expect(state.occupants.room_1_1_0).toBe('A')
  dispatchUntil(state,()=>state.occupants.room_1_2_0==='B',100)
  for(let attempt=0;attempt<8;attempt++)settleMowerSource(state,rates)
  expect(state.occupants.room_1_2_0).toBe('B')
  expect(state.events.filter(event=>event.type==='shift-off'&&event.operators.includes('B'))).toHaveLength(1)
 })
 it('does not restore a cover after the original resting primary has already returned',()=>{
  const {state,source}=fixture()
  state.morale.A=23;source.data.operators.A!.mood=23
  source.data.getDormByName('A')![1].timeMicros=toMowerMicros(1)
  source.queue.tasks.find(task=>task.type===T.SHIFT_ON)!.timeMicros=toMowerMicros(1)
  dispatchUntil(state,()=>state.occupants.room_1_1_0==='Y'&&state.occupants.room_1_2_0==='X'&&Object.values(state.bedOccupants).includes('B'))
  dispatchUntil(state,()=>state.occupants.room_1_1_0==='A')
  expect(state.occupants.room_1_2_0).toBe('X')
  const returnedAt=state.time
  dispatchUntil(state,()=>state.occupants.room_1_2_0==='B',100)
  expect(state.occupants.room_1_1_0).toBe('A')
  expect(source.trace.some(task=>task.timeMicros>toMowerMicros(returnedAt)&&task.plan.room_1_1?.[0]==='X')).toBe(false)
 })
 it('revalidates a queued restoration when a backup changes candidate order before dispatch',()=>{
  const {state,source}=fixture()
  state.config.freeBlacklist=['X'];source.data.freeBlacklist=['X']
  dispatchUntil(state,()=>state.occupants.room_1_1_0==='Y'&&state.occupants.room_1_2_0==='X'&&Object.values(state.bedOccupants).includes('B'))
  dispatchUntil(state,()=>state.occupants.room_1_2_0==='B',100)
  const queued=source.queue.tasks.find(task=>task.exhaustSupport&&task.plan.room_1_1?.[0]==='X')
  expect(queued).toBeDefined()
  source.data.operators.A!.replacement=['Y','X'];state.config.mowerSourcePlan!.room_1_1![0]!.replacement=['Y','X']
  const traceStart=source.trace.length
  dispatchUntil(state,()=>!source.queue.tasks.includes(queued!))
  expect(state.occupants.room_1_1_0).toBe('Y')
  expect(source.trace.slice(traceStart).some(task=>task.plan.room_1_1?.[0]==='X')).toBe(false)
  expect(Object.values(state.bedOccupants)).toContain('A')
 })
 it.each([false,true])('restores according to the effective replacement order after B returns (backup changed=%s)',changed=>{
  const {state,source}=fixture()
  // Keep the released cover idle; dormitory recovery admission is covered separately.
  state.config.freeBlacklist=['X'];source.data.freeBlacklist=['X']
  settleMowerSource(state,rates)
  expect(source.queue.tasks.find(task=>task.exhaustSupport)?.plan).toEqual({room_1_1:['Y']})
  dispatchUntil(state,()=>state.occupants.room_1_1_0==='Y'&&state.occupants.room_1_2_0==='X'&&Object.values(state.bedOccupants).includes('B'))
  const aDeadline=source.data.getDormByName('A')![1].timeMicros
  expect(aDeadline).toBe(toMowerMicros(20))
  if(changed){source.data.operators.A!.replacement=['Y','X'];state.config.mowerSourcePlan!.room_1_1![0]!.replacement=['Y','X']}
  dispatchUntil(state,()=>state.occupants.room_1_2_0==='B',100)
  const preferred=changed?'Y':'X'
  for(let n=0;n<10&&state.occupants.room_1_1_0!==preferred;n++){
   settleRoster(state,rates)
   if(state.occupants.room_1_1_0!==preferred)advanceRoster(state,Math.min(1/3600,Math.max(nextRosterActionHours(state,rates),1/3_600_000_000)),rates)
  }
  expect(state.occupants.room_1_1_0).toBe(preferred)
  expect(state.time).toBeLessThan(20)
  expect(Object.values(state.bedOccupants)).toContain('A')
  expect(state.events.filter(event=>event.type==='shift-on'&&event.operators.includes('A'))).toEqual([])
  expect(source.data.getDormByName('A')![1].timeMicros).toBe(aDeadline)
  expect(state.occupants.room_1_2_0).toBe('B')
  expect(Object.values(state.occupants)).not.toContain(changed?'X':'Y')
 })
})

describe('recall completes same-group working-primary handoffs',()=>{
 it.each([false,true])('returns the cover-owning group with ordinary recall=%s before moving its working primary',ordinary=>{
  const {state,source,task}=sameGroupRecallFixture(true,ordinary)
  const activeRates={...rates,workRate:()=>.1,recoveryRate:()=>4,forecastRates:(projected:RuntimeState)=>({work:Object.fromEntries(Object.keys(projected.morale).map(name=>[name,.1])),recovery:Object.fromEntries(Object.keys(projected.morale).map(name=>[name,4]))})}
  settleMowerSource(state,activeRates)
  expect(source.queue.tasks.some(pending=>pending.exhaustSupport)).toBe(true)
  dispatchUntil(state,()=>state.occupants.room_1_1_0==='X'&&state.occupants.room_1_2_0==='B'&&state.occupants.room_1_3_0==='C'&&state.occupants.room_2_1_0==='D'&&Object.values(state.bedOccupants).includes('A'),50,activeRates)
  expect(task.timeMicros).toBe(toMowerMicros(0))
  expect(state.occupants.room_1_3_0).toBe('C')
  expect(state.occupants.room_2_1_0).toBe('D')
 })
 it('retains the request when the working primary is still covering a different group',()=>{
  const {state,source,task}=sameGroupRecallFixture(false)
  for(let attempt=0;attempt<3;attempt++)settleMowerSource(state,rates)
  expect(source.queue.tasks.some(pending=>pending.exhaustSupport)).toBe(false)
  expect(source.queue.tasks).toContain(task)
  expect(task.executionFailure).toBeDefined()
  expect(task.timeMicros).toBe(toMowerMicros(0))
  expect(state.occupants.room_1_3_0).toBe('D')
  expect(state.occupants.room_1_1_0).toBe('A')
 })
})

describe('resumed supported departures keep their original recovery ownership',()=>{
 it('coordinates a new cover dependency for the original request without excluding its own released cover',()=>{
  const {state,source,task}=sameGroupRecallFixture(),data=source.data
  const primary=data.operators.B!,shared=data.operators.D!
  Object.assign(primary,{group:'a',replacement:['D'],currentRoom:'room_1_2',currentIndex:0,mood:8,depletionRate:1})
  state.morale.B=8;state.occupants.room_1_2_0='B';delete state.bedOccupants.dormitory_1_2
  Object.assign(data.operators.X!,{currentRoom:'',currentIndex:-1})
  shared.groupBindings=[{group:'b',replacement:['W']},{group:'a',replacement:['W']}]
  shared.workaholic=true;state.config.mowerSourceRules!.workaholic.push('D')
  Object.assign(state.config.mowerSourcePlan!.room_1_2![0]!,{group:'a',replacement:['D']})
  state.config.mowerSourcePlan!.room_2_1![0]!.groupBindings=shared.groupBindings
  Object.assign(state.config.positions.find(p=>p.primary==='B')!,{group:'a',candidates:['D']})
  data.dorms[0]!.reset()
  task.type=T.SHIFT_OFF;task.metadata='';task.executionRetained=true
  task.plan={room_1_1:['X'],room_1_2:['D'],room_2_1:['W'],dormitory_1:['Current','Current','A','Current','B']}
  task.urgentRecoveryRequestNames=['A','B'];task.urgentRecoverySupportNames=['Idle1'];task.urgentRecoveryReservedNames=['X']
  settleMowerSource(state,rates)
  const support=source.queue.tasks.find(pending=>pending.exhaustSupport)
  expect(support).toBeDefined()
  expect(source.queue.tasks).toContain(task);expect(task.executionFailure).toBeDefined()
  for(let attempt=0;attempt<3;attempt++)settleMowerSource(state,rates)
  expect(source.queue.tasks.filter(pending=>pending.exhaustSupport)).toEqual([support])
  dispatchUntil(state,()=>state.occupants.room_1_1_0==='X'&&state.occupants.room_1_2_0==='D'&&state.occupants.room_1_3_0==='C'&&Object.values(state.bedOccupants).includes('A')&&Object.values(state.bedOccupants).includes('B'))
  expect(task.timeMicros).toBe(0)
  expect(source.data.urgentRecoverySupporters.A).toContain('C')
 })
})

describe('ordinary replacement subject to a conditional assignment',()=>{
 function blocked(always=false){
  const {state,source}=fixture()
  state.config.mowerSourceRules!.exhaustRequire=[]
  source.data.operators.B!.exhaustRequire=false
  source.queue.tasks=[new MowerTask({type:T.NOT_SPECIFIC})]
  source.data.planConditions=[false]
  const explicit={room_1_1:['X']}
  state.mowerShiftModel={
   count:1,explicitTasks:[explicit],conditionObservationNames:[['X','Y']],
   evaluate:d=>[d.operators.Y!.currentRoom==='room_1_1'&&(always||!d.operators.X!.currentRoom)],
   swap:(d,c)=>{d.planConditions=[...c];return d},
   transition:(_a,_b,old,next)=>!old[0]&&next[0]?structuredClone(explicit):{},
   explicitSlots:(old,next)=>new Set(!old[0]&&next[0]?['room_1_1\0'+'0']:[]),
   activate:()=>{}
  }
  return {state,source}
 }
 it('validates the destination of an occupied cover in the same preview as its release',()=>{
  const {state,source}=blocked()
  dispatchUntil(state,()=>state.occupants.room_1_1_0==='Y'&&state.occupants.room_1_2_0==='X'&&Object.values(state.bedOccupants).includes('B'))
  expect(Object.values(state.bedOccupants)).toContain('A')
  expect(source.trace.some(t=>t.type==='SHIFT_OFF'&&t.plan.room_1_1?.[0]==='Y'&&t.plan.room_1_2?.[0]==='X')).toBe(true)
 })
 it('honors a veto that remains active with a destination',()=>{
  const {state,source}=blocked(true)
  for(let n=0;n<10;n++)settleRoster(state,rates)
  expect(state.occupants.room_1_1_0).toBe('X')
  expect(state.occupants.room_1_2_0).toBe('B')
  expect(source.trace.filter(t=>t.type==='SHIFT_OFF')).toHaveLength(0)
 })
})
