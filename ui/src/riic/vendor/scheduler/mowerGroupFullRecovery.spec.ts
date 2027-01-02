import {describe,it,expect} from 'vitest'
import {MowerOperatorState,type MowerOperatorOptions} from './mowerOperatorState'
import {MowerSchedulingData,MowerDormState} from './mowerSchedulingData'
import {planMowerAlphaMetadata} from './mowerAlphaMetadata'
import {MowerTask,MowerTaskQueue,MOWER_TASK_TYPES as T,toMowerMicros} from './mowerTaskQueue'
import {projectMowerArrangements,mowerRefreshDormTime,invalidateMowerDormTime,mowerUpdateDetail} from './mowerObservations'
import {commitMowerGroupShifts} from './mowerSharedGroups'
import {mowerGroupRecoveryDeadline,mowerGroupRecoveryWorkers,mowerRecoveryReady,splitMowerRecoveryTask} from './mowerGroupRecovery'

type Resident={name:string;hours?:number;options?:Partial<MowerOperatorOptions>}
function fixture(rows:Resident[],gap=false,maxWait=0){
 const operators=Object.fromEntries(rows.map(({name,options},index)=>[name,new MowerOperatorState({name,room:'room_1_1',index,group:'G',operatorType:'high',restingPriority:'high',mood:12,timeStampMicros:0,currentRoom:'dormitory_1',currentIndex:index,...options})]))
 return new MowerSchedulingData({alpha:true,operators,plan:{room_1_1:rows.map(row=>row.name),dormitory_1:rows.map(()=> 'Free')},dorms:rows.map(({name,hours},index)=>new MowerDormState(['dormitory_1',index],name,hours===undefined?undefined:toMowerMicros(hours))),nowMicros:0,groupShiftState:{G:true},groupRestInFullOnMoodGap:gap,groupMoodGapThresholdMinutes:60,groupMoodGapMaxExtraWaitHours:maxWait})
}
function returnTask(data:MowerSchedulingData){const queue=new MowerTaskQueue();planMowerAlphaMetadata(data,queue,[]);return queue.tasks.find(task=>task.type===T.SHIFT_ON)}
function releaseFull(data:MowerSchedulingData,name:string){const op=data.operators[name]!;data.dorms.find(b=>b.name===name)!.reset();op.currentRoom='';op.currentIndex=-1;op.mood=op.upperLimit;op.timeStampMicros=data.nowMicros;op.depletionRate=0}

describe('strict grouped recovery in the alpha simulator',()=>{
 it.each([false,true].flatMap(predictive=>['complete','missing-marker','wrong-marker','new-card','new-room'].map(evidence=>({predictive,evidence}))))('checks actual personal-limit completion with predictive=$predictive and evidence=$evidence',({predictive,evidence})=>{
  const data=fixture([{name:'A',hours:0,options:{mood:24}},{name:'B',hours:0,options:{mood:12,upperLimit:12,restMoodLimit:true}}]),op=data.operators.B!
  releaseFull(data,'A');releaseFull(data,'B')
  op.mood=11.925;op.restMoodReleaseLimit=evidence==='missing-marker'?undefined:evidence==='wrong-marker'?24:12
  data.nowMicros=toMowerMicros(2)
  if(evidence==='new-room')mowerUpdateDetail(data,'B',11.925,'dormitory_1',1,true)
  if(evidence==='new-card')data.dormMoodEstimates.set('B',[11.925,data.nowMicros])
  data.policy.predictiveMoodControl=predictive
  if(predictive){data.calculatedMoodSnapshot={timeMicros:data.nowMicros,values:{A:24,B:11.925}};op.calculatedMoodSnapshot=data.calculatedMoodSnapshot}
  expect(mowerRecoveryReady(data,op)).toBe(evidence==='complete')
  expect(op.mood).toBe(11.925)
 })
 it.each([undefined,24,12])('uses only a matching observed personal-limit departure marker (%s)',marker=>{
  const data=fixture([{name:'A',hours:0,options:{mood:24}},{name:'B',hours:0,options:{mood:12,upperLimit:12,restMoodLimit:true}}])
  releaseFull(data,'A');releaseFull(data,'B')
  data.operators.B!.mood=11.925;data.operators.B!.restMoodReleaseLimit=marker
  expect(returnTask(data)?.plan.room_1_1).toEqual(marker===12?['A','B']:undefined)
  expect(data.operators.B!.mood).toBe(11.925)
 })
 it('does not use a nearly full standby resident as the ordinary group return clock',()=>{
  const data=fixture([{name:'worker',hours:2},{name:'office',hours:.05,options:{mood:23.9,restingPriority:'standby'}}])
  expect(data.isGroupShiftAnchor(data.operators.office!)).toBe(false)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(2-8/60))
 })
 it('does not restore an old gap requirement after actual return and temporary regrouping',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4}],true)
  expect(mowerGroupRecoveryDeadline(data,'G').requiredNames).toEqual(['A','B'])
  const op=data.operators.A!
  mowerUpdateDetail(data,'A',14.09,op.room,op.index,true)
  op.group='temporary';op.workaholic=true;op.currentRoom='';op.currentIndex=-1
  op.group='G';op.workaholic=false
  expect(mowerGroupRecoveryDeadline(data,'G')).toEqual({requiredNames:['B'],timeMicros:toMowerMicros(4)})
  op.restInFull=true
  expect(mowerGroupRecoveryDeadline(data,'G').requiredNames).toContain('A')
 })
 it('does not add idle members to an emptied gap wait',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4}],true)
  data.groupRecoveryFullMembers.G=[]
  for(const op of Object.values(data.operators)){op.currentRoom='';op.currentIndex=-1}
  for(const bed of data.dorms)bed.reset()
  expect(mowerGroupRecoveryDeadline(data,'G')).toEqual({requiredNames:[],timeMicros:undefined})
 })
 it('waits for every explicitly full-rest member without either lead time',()=>{
  const data=fixture([{name:'迷迭香',hours:1},{name:'黑键',hours:2,options:{restInFull:true}},{name:'绮良',hours:4,options:{restInFull:true}}])
  const task=returnTask(data)!
  expect(task.timeMicros).toBe(toMowerMicros(4));expect(task.plan.room_1_1).toEqual(['迷迭香','黑键','绮良'])
 })
 it('includes low-priority explicit full-rest workers when high-priority residents exist',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:5,options:{restInFull:true,restingPriority:'low'}}])
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(5))
 })
 it('combines explicit full recovery with the gap rule and includes low-priority workers',()=>{
  const data=fixture([{name:'A',hours:1,options:{restInFull:true}},{name:'B',hours:3},{name:'C',hours:6,options:{restingPriority:'low'}}],true)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(6))
 })
 it('uses only non-standby work primaries for the gap and full-recovery membership',()=>{
  const data=fixture([
   {name:'A',hours:1},{name:'B',hours:4,options:{restingPriority:'low'}},
   {name:'S',hours:30,options:{restingPriority:'standby'}},
   {name:'R',hours:40,options:{operatorType:'low',room:''}},
   {name:'K',hours:50,options:{room:'dormitory_1'}},
   {name:'W',hours:60,options:{workaholic:true}}
  ],true)
  expect(mowerGroupRecoveryWorkers(data,'G').map(op=>op.name)).toEqual(['A','B'])
  expect(mowerGroupRecoveryDeadline(data,'G')).toEqual({requiredNames:['A','B'],timeMicros:toMowerMicros(4)})
 })
 it('caps the gap wait from the ordinary return including its existing lead',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:6}],true,1)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(2-8/60))
 })

 it('removes gap-only execution requirements exactly at the cap and preserves the anchor in projections',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:6}],true,1)
  returnTask(data)
  const cap=toMowerMicros(2-8/60)
  data.nowMicros=cap-1
  expect(mowerGroupRecoveryDeadline(data,'G').requiredNames).toEqual(['A','B'])
  const projected=projectMowerArrangements(data,[])
  commitMowerGroupShifts(projected,{G:false})
  expect(data.groupRecoveryReturnMicros.G).toBe(toMowerMicros(1-8/60))
  data.nowMicros=cap
  expect(mowerGroupRecoveryDeadline(data,'G').requiredNames).toEqual([])
  expect(returnTask(data)!.timeMicros).toBe(cap)
  data.operators.B!.restInFull=true
  expect(mowerGroupRecoveryDeadline(data,'G').requiredNames).toEqual(['B'])
  commitMowerGroupShifts(data,{G:false})
  expect(data.groupRecoveryReturnMicros.G).toBeUndefined()
 })
 it.each([0,10])('returns as soon as gap recovery finishes with cap=%s hours',maxWait=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:6}],true,maxWait)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(6))
 })
 it('never caps explicit full recovery',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:6,options:{restInFull:true}}],true,1)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(6))
 })
 it('keeps the capped deadline after a member leaves and recovery speeds change',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:6}],true,1)
  const expected=toMowerMicros(2-8/60)
  expect(returnTask(data)!.timeMicros).toBe(expected)
  data.nowMicros=toMowerMicros(1);releaseFull(data,'A')
  data.dorms.find(b=>b.name==='B')!.timeMicros=toMowerMicros(9)
  expect(returnTask(data)!.timeMicros).toBe(expected)
 })
 it('uses the known cap with an unknown gap deadline but still blocks unknown explicit recovery',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:6}],true,1)
  returnTask(data)
  data.dorms.find(b=>b.name==='B')!.timeMicros=undefined
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(2-8/60))
  data.operators.B!.restInFull=true
  expect(returnTask(data)).toBeUndefined()
 })
 it('keeps waiting when one required member has already recovered and left its bed',()=>{
  const data=fixture([{name:'A',hours:1,options:{restInFull:true}},{name:'B',hours:4,options:{restInFull:true}},{name:'C',hours:2}])
  data.nowMicros=toMowerMicros(1);releaseFull(data,'A')
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4))
 })
 it('does not silently omit a required resident whose completion time is unknown',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',options:{restInFull:true}}])
  expect(returnTask(data)).toBeUndefined()
 })
 it('preserves ordinary earliest return and its existing lead when no full rule applies',()=>{
  const data=fixture([{name:'A',hours:3},{name:'B',hours:3.5}],true)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(3-8/60))
 })
 it('keeps an activated full-group wait after the first member leaves and metadata repeats',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4},{name:'C',hours:4.5}],true)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4.5))
  data.nowMicros=toMowerMicros(1);releaseFull(data,'A')
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4.5))
  data.nowMicros=toMowerMicros(4);releaseFull(data,'B')
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4.5))
 })
 it('excludes fixed dorm managers and workaholics from the group full deadline',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4},{name:'K',hours:20,options:{room:'dormitory_1',restInFull:true}},{name:'W',hours:30,options:{workaholic:true,restInFull:true}}],true)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4))
 })
 it('refreshes a latched full deadline after recovery speed changes',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4}],true)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4))
  data.nowMicros=toMowerMicros(1);releaseFull(data,'A')
  data.dorms.find(b=>b.name==='B')!.timeMicros=toMowerMicros(7)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(7))
 })
 it('waits for an unknown released full-rest member instead of recalling the group',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4,options:{restInFull:true}}])
  data.dorms.find(b=>b.name==='B')!.reset();data.operators.B!.currentRoom='';data.operators.B!.currentIndex=-1
  expect(returnTask(data)).toBeUndefined()
 })
 it('applies an already triggered group wait to newly joined primary members',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4},{name:'C',hours:7,options:{group:'other'}}],true)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4))
  data.operators.C!.group='G'
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(7))
 })
 it('drops obsolete requirements after a backup moves members out of the group',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4},{name:'C',hours:7}],true)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(7))
  data.operators.C!.group='other';data.dorms.find(b=>b.name==='C')!.timeMicros=undefined
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4))
 })
 it('excludes a standby member from an activated group wait even if its bed becomes unavailable',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4},{name:'C',hours:7,options:{restingPriority:'standby'}}],true)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4))
  expect(data.groupRecoveryFullMembers.G).toEqual(['A','B'])
  data.dorms.find(b=>b.name==='C')!.reset();data.operators.C!.currentRoom='';data.operators.C!.currentIndex=-1
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4))
 })
 it('does not trigger a gap wait from a standby recovery deadline',()=>{
  const data=fixture([{name:'A',hours:1,options:{restMoodLimit:true}},{name:'B',hours:4,options:{restingPriority:'standby'}}],true)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(1-8/60))
  expect(data.groupRecoveryFullMembers.G).toBeUndefined()
  data.nowMicros=toMowerMicros(1);releaseFull(data,'A')
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(1))
 })
 it('clears stale standby obligations without blocking an off-bed primary return',()=>{
  const data=fixture([{name:'A',hours:1,options:{restMoodLimit:true}},{name:'B',hours:4,options:{restingPriority:'standby'}}],true)
  data.groupRecoveryFullMembers.G=['A','B']
  data.nowMicros=toMowerMicros(1);releaseFull(data,'A')
  data.dorms.find(b=>b.name==='B')!.timeMicros=undefined
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(1))
  expect(data.groupRecoveryFullMembers.G).toEqual(['A'])
 })
 it.each(['restInFull','exhaustRequire'] as const)('preserves primary recovery when %s overrides standby priority',rule=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4,options:{restingPriority:'standby',[rule]:true}}],rule==='exhaustRequire')
  expect(data.canStandby(data.operators.B!)).toBe(false)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4))
 })
 it('preserves ordinary off-bed group recall when no standby full obligation was activated',()=>{
  const data=fixture([{name:'A',hours:1,options:{restMoodLimit:true}},{name:'B',hours:4,options:{restingPriority:'standby'}}])
  data.nowMicros=toMowerMicros(1);releaseFull(data,'A')
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(1))
 })
 it.each([false,true])('ignores shared recovery before and after its primary leaves without changing another group: %s',otherResting=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4,options:{groupBindings:[{group:'G',replacement:['Y']},{group:'H',replacement:['Y']}],replacement:['Y']}}],true)
  data.groupShiftState.H=otherResting
  data.operators.Y=new MowerOperatorState({name:'Y',currentRoom:'room_1_1',currentIndex:1,mood:24,timeStampMicros:0})
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(1-8/60))
  expect(data.groupRecoveryFullMembers.G).toBeUndefined()
  data.nowMicros=toMowerMicros(1);releaseFull(data,'A')
  const task=returnTask(data)!
  expect(task.timeMicros).toBe(toMowerMicros(1))
  expect(task.plan.room_1_1).toEqual(['A',otherResting?'Current':'B'])
  expect(data.groupShiftState).toEqual({G:true,H:otherResting})
 })
 it.each([false,true])('keeps explicit full recovery for a shared last resident with gap=%s',gap=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4,options:{restInFull:true,groupBindings:[{group:'G',replacement:['Y']},{group:'H',replacement:['Y']}],replacement:['Y']}}],gap)
  data.groupShiftState.H=false
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4))
  data.nowMicros=toMowerMicros(1);releaseFull(data,'A')
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4))
 })
 it('does not extend an activated primary gap wait to a shared member and removes its stale latch',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4},{name:'Shared',hours:10,options:{groupBindings:[{group:'G',replacement:['Y']},{group:'H',replacement:['Y']}],replacement:['Y']}}],true)
  data.groupRecoveryFullMembers.G=['A','B','Shared']
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4))
  expect(data.groupRecoveryFullMembers.G).toEqual(['A','B'])
  data.dorms.find(b=>b.name==='Shared')!.timeMicros=undefined
  data.nowMicros=toMowerMicros(1);releaseFull(data,'A')
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4))
 })
 it.each([{last:2,expected:1},{last:2.25,expected:1},{last:3,expected:3}])('combines explicit full recovery with the 75-minute primary gap: $last hours',({last,expected})=>{
  const data=fixture([{name:'Required',hours:1,options:{restInFull:true}},{name:'A',hours:1.5},{name:'B',hours:last}],true)
  data.groupMoodGapThresholdMinutes=75
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(expected))
  data.nowMicros=toMowerMicros(1);releaseFull(data,'Required')
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(expected))
 })
 it('isolates projected cycle transitions and resets only on a new actual group cycle',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:4},{name:'C',hours:4.5}],true)
  returnTask(data);data.nowMicros=toMowerMicros(1);releaseFull(data,'A')
  const projected=projectMowerArrangements(data,[]);commitMowerGroupShifts(projected,{G:false})
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4.5))
  commitMowerGroupShifts(data,{G:false});commitMowerGroupShifts(data,{G:true})
  data.operators.A!.currentRoom='room_1_1';data.operators.A!.currentIndex=0
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(4-8/60))
 })
})

describe('group recovery spread exclusions',()=>{
 it.each([['G'],['other','G'],['other']])('applies only to selected groups %j',(...exclusions)=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:6}],true)
  data.groupMoodGapExclusions=exclusions
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(exclusions.includes('G')?1-8/60:6))
 })
 it('cancels an existing wait and its anchor without changing another group, and can be removed',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:6}],true)
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(6))
  data.groupRecoveryFullMembers.other=['C'];data.groupRecoveryReturnMicros.other=123
  data.groupMoodGapExclusions=['G']
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(1-8/60))
  expect(data.groupRecoveryFullMembers).toEqual({other:['C']})
  expect(data.groupRecoveryReturnMicros).toEqual({other:123})
  data.groupMoodGapExclusions=[]
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(6))
 })
 it('retains explicit full recovery and unknown deadline protection in an excluded group',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:6,options:{restInFull:true}}],true)
  data.groupMoodGapExclusions=['G']
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(6))
  data.dorms[1]!.timeMicros=undefined
  expect(returnTask(data)).toBeUndefined()
 })
 it('isolates selected groups in projections',()=>{
  const data=fixture([{name:'A',hours:1},{name:'B',hours:6}],true)
  data.groupMoodGapExclusions=['G']
  const projected=projectMowerArrangements(data,[])
  projected.groupMoodGapExclusions.push('other')
  expect(data.groupMoodGapExclusions).toEqual(['G'])
 })
})

it('applies multiple exclusions independently when two groups rest together',()=>{
 const data=fixture([{name:'A',hours:1},{name:'B',hours:6},{name:'C',hours:2,options:{group:'H'}},{name:'D',hours:9,options:{group:'H'}}],true)
 data.groupShiftState.H=true
 data.groupMoodGapExclusions=['G']
 const times=()=>{const queue=new MowerTaskQueue();planMowerAlphaMetadata(data,queue,[]);return queue.tasks.filter(task=>task.type===T.SHIFT_ON).map(task=>task.timeMicros).sort((a,b)=>a-b)}
 expect(times()).toEqual([toMowerMicros(1-8/60),toMowerMicros(9)])
 data.groupMoodGapExclusions=['G','H']
 expect(times()).toEqual([toMowerMicros(1-8/60),toMowerMicros(2-8/60)])
 expect(data.groupRecoveryFullMembers).toEqual({})
})

describe('latest mood and independent recovery deadlines',()=>{
 it('accepts a newer full card without replacing the observed mood or deadline',()=>{
  const data=fixture([{name:'A',hours:3,options:{restInFull:true}}]),op=data.operators.A!
  data.nowMicros=toMowerMicros(1/60)
  data.dormMoodEstimates.set('A',[24,data.nowMicros])
  expect(mowerGroupRecoveryDeadline(data,'G').timeMicros).toBe(data.nowMicros)
  expect(op.mood).toBe(12);expect(op.timeStampMicros).toBe(0);expect(op.depletionRate).toBe(0)
  expect(data.dorms[0]!.timeMicros).toBe(toMowerMicros(3))
 })
 it('does not infer a recovery deadline from a low card',()=>{
  const data=fixture([{name:'A',options:{restInFull:true,timeStampMicros:undefined}}])
  data.dormMoodEstimates.set('A',[12,0])
  expect(mowerGroupRecoveryDeadline(data,'G').timeMicros).toBeUndefined()
 })
 it('keeps a fixed-slot countdown across isolated projections and clears it on movement',()=>{
  const data=fixture([{name:'A',options:{restInFull:true}}]),op=data.operators.A!
  data.dorms=[];data.plan.dormitory_1=['manager']
  mowerRefreshDormTime(data,'dormitory_1',0,'A',toMowerMicros(4))
  expect(mowerGroupRecoveryDeadline(data,'G').timeMicros).toBe(toMowerMicros(4))
  const projected=projectMowerArrangements(data,[])
  expect(mowerGroupRecoveryDeadline(projected,'G').timeMicros).toBe(toMowerMicros(4))
  projected.operators.A!.currentIndex=1
  expect(mowerGroupRecoveryDeadline(projected,'G').timeMicros).toBeUndefined()
  expect(mowerGroupRecoveryDeadline(data,'G').timeMicros).toBe(toMowerMicros(4))
  invalidateMowerDormTime(data,'dormitory_1')
  expect(mowerGroupRecoveryDeadline(data,'G').timeMicros).toBeUndefined()
 })
})


describe('recovery partition dependencies',()=>{
 it.each(['same-group','shared-cover','started','backup'] as const)('keeps %s work together',dependency=>{
  const data=fixture([{name:'A',hours:4,options:{restInFull:true}}])
  data.operators.B=new MowerOperatorState({name:'B',room:'central',index:0,operatorType:'high',mood:24,timeStampMicros:0})
  data.plan.central=['B']
  const task=new MowerTask({time:0,type:T.SHIFT_ON,plan:{room_1_1:['A'],central:['B']}}),pending:MowerTask[]=[]
  if(dependency==='same-group')data.operators.B.group='G'
  if(dependency==='shared-cover'){data.operators.B.currentRoom='room_1_1';data.operators.B.currentIndex=0}
  if(dependency==='started')task.arrangementStarted=true
  if(dependency==='backup'){task.backupShiftIntent=structuredClone(task.plan);task.backupShiftConditions=[true]}
  const before=structuredClone(task.plan)
  splitMowerRecoveryTask(data,task,pending,['A'])
  expect(task.plan).toEqual(before);expect(task.time).toBe(0);expect(pending).toEqual([])
 })
})

describe('ordinary group timing with a completed bed',()=>{
 it('keeps the next usable timer when the only priority bed is already full on admission',()=>{
  const data=fixture([{name:'A',hours:0,options:{mood:24}},{name:'B',hours:2,options:{restingPriority:'low'}},{name:'C',hours:1,options:{restingPriority:'low'}}])
  expect(returnTask(data)).toMatchObject({timeMicros:toMowerMicros(1-8/60),plan:{room_1_1:['A','B','C']}})
 })
 it('releases a completed backup bed once vacating it no longer forces the guarded group back to work',()=>{
  const data=fixture([{name:'A',hours:0,options:{mood:24}},{name:'B',hours:2,options:{restingPriority:'low'}}])
  data.freeRoom=true;data.planConditions=[true,false]
  data.backupExplicitTasks=[{dormitory_1:['A','Current']},{room_1_1:['A','B']}]
  data.evaluateBackup=d=>[d.operators.A!.isResting(),!d.operators.A!.currentRoom&&d.operators.B!.mood<13]
  const queue=new MowerTaskQueue()
  planMowerAlphaMetadata(data,queue,[])
  expect(queue.tasks.find(t=>t.type===T.SHIFT_ON)?.timeMicros).toBe(toMowerMicros(2-8/60))
  expect(queue.tasks.some(t=>t.type===T.RELEASE_DORM&&t.releaseDormTargets().A)).toBe(false)
  expect(data.operators.A!.currentRoom).toBe('dormitory_1')
  data.operators.B!.mood=13
  planMowerAlphaMetadata(data,queue,[])
  expect(queue.tasks.find(t=>t.type===T.RELEASE_DORM&&t.releaseDormTargets().A)?.timeMicros).toBe(data.nowMicros)
 })
 it('uses the priority deadline without lead only after a repeated return',()=>{
  const data=fixture([{name:'A',hours:7/60,options:{mood:23.6}},{name:'B',hours:2,options:{restingPriority:'low',mood:18.8}},{name:'C',hours:.5,options:{restingPriority:'low',mood:22}}])
  data.policy.groupRestingThresholds={G:.8}
  expect(returnTask(data)!.timeMicros).toBeLessThanOrEqual(data.nowMicros)
  data.recentShiftOnByRestUnit.set('group:G',-toMowerMicros(1/60)-1)
  expect(returnTask(data)!.timeMicros).toBeLessThanOrEqual(data.nowMicros)
  data.recentShiftOnByRestUnit.set('group:G',-toMowerMicros(1/60))
  expect(returnTask(data)!.timeMicros).toBe(toMowerMicros(7/60))
 })
 it('keeps the remaining high-priority timer ahead of a sooner low-priority timer',()=>{
  const data=fixture([{name:'A',hours:0,options:{mood:24}},{name:'B',hours:2},{name:'C',hours:1,options:{restingPriority:'low'}}])
  expect(returnTask(data)?.timeMicros).toEqual(toMowerMicros(2-8/60))
 })
 it('keeps an immediate ordinary return if everyone has recovered enough to work',()=>{
  const data=fixture([{name:'A',hours:0,options:{mood:24}},{name:'B',hours:1,options:{restingPriority:'low',mood:22}}])
  expect(returnTask(data)!.timeMicros).toBeLessThanOrEqual(data.nowMicros)
 })
 it('does not invent a wait if there is no usable deadline',()=>{
  const data=fixture([{name:'A',hours:0,options:{mood:24}},{name:'B',options:{restingPriority:'low'}}])
  expect(returnTask(data)!.timeMicros).toBeLessThanOrEqual(data.nowMicros)
 })
 it('does not switch timers for a real priority recovery that is now due',()=>{
  const data=fixture([{name:'A',hours:1,options:{mood:21}},{name:'B',hours:2,options:{restingPriority:'low'}}])
  data.nowMicros=toMowerMicros(1)
  expect(returnTask(data)!.timeMicros).toBeLessThanOrEqual(data.nowMicros)
 })
 it('keeps a valid ordinary return despite an old low reading',()=>{
  const data=fixture([{name:'A',hours:0,options:{mood:24}},{name:'B',hours:2,options:{restingPriority:'low',mood:12}}])
  data.nowMicros=toMowerMicros(1)
  data.recentShiftOnByRestUnit.set('group:G',data.nowMicros)
  expect(returnTask(data)!.timeMicros).toBeLessThanOrEqual(data.nowMicros)
 })
 it('keeps full-rest rules before the ordinary fallback',()=>{
  const data=fixture([{name:'A',hours:0,options:{mood:24}},{name:'B',hours:2,options:{restingPriority:'low',restInFull:true}},{name:'C',hours:1,options:{restingPriority:'low'}}])
  expect(returnTask(data)?.timeMicros).toEqual(toMowerMicros(2))
 })
})
