import { readMowerProductSwitchSettings, MOWER_MANUFACTURING_FORMULAS, manufacturingProductId, planMowerProductSwitchDrones } from './mowerProductSwitching'
import { hasOperatorSkill, runOrderSkillRank } from '../domain/operatorContext'
import { resolveDroneCapacity } from '../domain/droneCapacity'
import { MOWER_INVENTORY_ITEMS, MOWER_RAW_MATERIALS, normalizeDailyExternalResources } from '../domain/simulationInventory'
import { parseProduct, serializeProduct } from '../domain/mowerProducts'
import type {AppConfig} from '../domain/types'
import {OPERATOR_MAP} from '../domain/operators'
import type {RiicGlobalContext} from '../engine/globalContext'
import {evaluateManufacturingCapacity,type OperatorEfficiencyResult} from '../engine/operatorRules'
import {qualitySkillWarmupHours,temporalTradeQuality,type TimeContext} from '../engine/timeDependentSkills'
import {evaluateTradeOrderCapacity} from '../engine/orderCapacity'
import {tradeRunOrderSlots} from '../scheduler/compileRosterSchedule'
import type {CompiledSchedule} from '../scheduler/types'
import type {RuntimeState} from '../scheduler/rosterRuntime'
import {getOrderDistribution,selectBaseOrder,expectedBaseOrder,captureOrder,type SpecialCapture,type OrderMode} from '../rules/orderRules'
import {startOrder,advanceTimelineOrder as advanceOrder,finishOrder,type ActiveOrder} from './orderTimeline'
import {createLedger,type ResourceAmounts,type ResourceKind} from './resourceLedger'
import {createDroneState,generateDrones,spendDrones} from './droneTimeline'
import {startManufacturing,authorizeManufacturingBatch,advanceManufacturing,collectManufacturing,nextManufacturingEvent,updateManufacturingCapacity,type ManufacturingFormulaId,type ManufacturingState} from './manufacturingTimeline'
import { virtualGoldEquivalent } from '../rules/orderValue'
import { RECYCLE_RULES } from '../engine/supportFacilitySkills'
import type { CompletedProduction } from '../domain/productionScore'
import { evaluateRecycleEfficiency } from '../engine/supportFacilitySkills'
import { createRecycleTimeline, type RecycleProduction } from './recycleTimeline'

/** Reject legacy persisted/API options as well as typed callers. */
export function assertRunOrderMode(mode: unknown): void {
 if(mode==='natural')throw new Error('自然跑单已全面禁用，当前仅支持理想跑单')
 if(mode!==undefined&&mode!=='ideal')throw new Error('当前仅支持理想跑单')
}

export interface ProductionOptions {
 expectationMode?:boolean
 theoreticalMode?:boolean
 outputMode?:'settled'|'potential'
 inventoryMode?:'unlimited'|'finite'
 allowMaterialDebt?:boolean
 dailyExternalResources?:ResourceAmounts
 allowGoldDebt?:boolean
 seed?:number;initialResources?:ResourceAmounts;collectionIntervalHours?:number
 runOrderMode?:'ideal'
 droneTarget?:'gold'|'exp'|'none'|'trading';droneTradingRoomId?:string;droneRoomId?:string;droneReserve?:number
 fragmentFormulaByRoom?:Record<string,'fragment-orirock'|'fragment-device'>
}
export interface ProductionFrame {context?:RiicGlobalContext;skillTime?:TimeContext;desiredProducts?:Record<string,string>;time:number;config:AppConfig;active:Set<string>;morale:Map<string,number>;evaluations:Record<string,OperatorEfficiencyResult>}
export interface ProductionEvent {time:number;type:string;roomId?:string;orderId?:string;amount?:number;operatorIds?:string[];delta?:ResourceAmounts;order?:CompletedOrder;fromProduct?:string;toProduct?:string}
type CompletedOrder=ReturnType<typeof finishOrder>
interface ManufactureRoom {completedByProduct:Record<string,number>;pendingSwitch?:{target:string;accelerated:boolean;readyAt?:number};roomId:string;state:ManufacturingState;blockedHours:number;blockedMaterialHours:number;collectedItems:number}
interface TradeRoom {product:string;roomId:string;active:ActiveOrder|null;pending:CompletedOrder[];completedOrders:number;collectedOrders:number;blockedHours:number;limit:number|null;disabled:boolean;rng:number}
export interface ExpectedProduction {
 output:CompletedProduction
 costs:ResourceAmounts
 orders:{total:number;other:number;rows:{gold:number;count:number;ratio:number}[];expected:true}
 droneGenerated:number;droneAllocated:number;recycleCount:number
 droneUnallocated?:number;droneLost?:number;droneSwitchAllocated?:number;pendingSwitchDrones?:number
}
export interface ProductionReport {
 expected?:ExpectedProduction
 recycle?: RecycleProduction
 success:boolean;ledger:ReturnType<typeof createLedger>;sample:{external?:ResourceAmounts;completed:{exp:number;gold:number;fragments:number;orderLmd:number};warmupReceipts?:ResourceAmounts;opening:ResourceAmounts;closing:ResourceAmounts;inflows:ResourceAmounts;outflows:ResourceAmounts;net:ResourceAmounts}
 materialsConsumed:ResourceAmounts
 drones:ReturnType<typeof createDroneState>
 manufacturing:{roomId:string;product:string;completedItems:number;sampleCompletedItems:number;pendingItems:number;remainingBaseMinutes:number;blockedHours:number;blockedMaterialHours:number}[]
 trading:{roomId:string;completedOrders:number;collectedOrders:number;pendingOrders:CompletedOrder[];remainingBaseMinutes:number|null;blockedHours:number}[]
 sampleDrones?:{opening:number;closing:number;generated:number;consumed:number;overflow:number}
 events:ProductionEvent[];assumptions:{expectationMode?:boolean;timingModel?:'theoretical-events-v1'|'native-io-v1';droneAllocationModel?:'threshold-v1'|'generated-capacity-v1';outputMode:'settled'|'potential';inventoryMode:'unlimited'|'finite';allowGoldDebt:boolean;allowMaterialDebt?:boolean;dailyExternalResources?:ResourceAmounts;seed?:number;runOrderMode:'ideal';droneTarget:'gold'|'exp'|'none'|'trading';droneRoomId?:string;droneReserve:number;collectionIntervalHours:number;orderSnapshotPolicy:string}
}
const EPS=1e-8
const resources:ResourceKind[]=['gold','lmd','exp','fragment','orundum','drone','orirock','device']
const difference=(a:ResourceAmounts,b:ResourceAmounts)=>Object.fromEntries(resources.map(k=>[k,(a[k]??0)-(b[k]??0)])) as ResourceAmounts
function capture(frame:ProductionFrame,roomId:string):SpecialCapture {
 const room=frame.config.rooms.find(r=>r.id===roomId)!
 const skill=(id:string,buffId:string)=>frame.active.has(id)&&hasOperatorSkill(frame.config,id,buffId)
 const rank=(kind:'proviso'|'tequila')=>Math.max(0,...room.operatorIds.filter(id=>frame.active.has(id)).map(id=>runOrderSkillRank(frame.config,id,kind))) as 0|1|2
 // Preserve the configured level restriction even when low-level quality produces four-gold orders.
 return {proviso:rank('proviso'),tequila:room.level===3?rank('tequila'):0,uOfficial:room.operatorIds.some(id=>skill(id,'trade_ord_spd&wt[000]')),closure:room.operatorIds.some(id=>skill(id,'trade_ord_closure[000]')),pepe:room.operatorIds.some(id=>skill(id,'trade_ord_pepe[000]'))}
}
/** Shares the roster clock. Only this controller owns inventories and immutable order snapshots. */
export function createProductionTimeline(schedule:CompiledSchedule,state:RuntimeState,options:ProductionOptions,warmupHours:number,diagnostic:(code:string,message:string)=>void,nativeScheduler=false){
 assertRunOrderMode(options.runOrderMode)
 const advanced=schedule.sourceWorkspace.compatibility.unrecognizedFields.advanced_settings as Record<string,unknown>|undefined
 const switchSettings=readMowerProductSwitchSettings(advanced?.product_switching)
 const switchErrors=new Set<string>()
 const outputMode=options.outputMode??'settled',potential=outputMode==='potential',inventoryMode=options.inventoryMode??'unlimited',unlimitedMaterials=potential||inventoryMode==='unlimited'
 if(!['unlimited','finite'].includes(inventoryMode))throw new Error('Invalid inventory mode')
 if(!['settled','potential'].includes(outputMode))throw new Error('Invalid output mode')
 const seed=options.seed??1,target=options.droneTarget??'gold',reserve=options.droneReserve??0,interval=potential||options.theoreticalMode&&options.expectationMode?0:options.collectionIntervalHours??schedule.assumptions.collectionIntervalHours
 const expectationMode=options.expectationMode??false
 const theoretical=expectationMode&&options.theoreticalMode===true
 if(typeof expectationMode!=='boolean'||(!expectationMode&&(!Number.isSafeInteger(seed)||seed<0||seed>0xffffffff))||!['gold','exp','none','trading'].includes(target))throw new Error('Invalid production strategy/seed')
 const dailyExternal=normalizeDailyExternalResources(options.dailyExternalResources)
 const externalRates=Object.entries(dailyExternal).filter(([,amount])=>amount>0)
 const debtAllowed=(resource:string)=>options.allowMaterialDebt===true&&MOWER_RAW_MATERIALS.some(item=>item.resource===resource)||resource==='gold'&&options.allowGoldDebt===true
 const externalInflows:ResourceAmounts={};let openingExternal:ResourceAmounts={}
 const droneCapacity=resolveDroneCapacity(schedule.sourceWorkspace)
 if(![reserve,interval].every(x=>Number.isFinite(x)&&x>=0)||!Number.isInteger(reserve)||(droneCapacity>0?reserve>=droneCapacity:reserve>0))throw new Error('Invalid production timing/reserve')
 const initial={gold:schedule.assumptions.initialGold,fragment:schedule.assumptions.initialFragments,drone:schedule.assumptions.initialDrones,...options.initialResources,...(potential?{gold:0,fragment:0,lmd:0,exp:0,orundum:0,orirock:0,device:0}:{})}
 if(theoretical)initial.drone=0
 if(theoretical&&schedule.assumptions.droneRoom===undefined&&state.config.mowerDroneRoom==null){
  state.config.mowerDroneRoom=target==='none'?null:options.droneRoomId??options.droneTradingRoomId??schedule.rooms.find(room=>target==='trading'?room.type==='trading':room.type==='manufacture'&&room.product===target)?.roomId??null
 }
 for(const k of Object.keys(initial))if(!resources.includes(k as ResourceKind))throw new Error(`Unknown initial resource ${k}`)
 const ledger=createLedger(initial),materialsConsumed:ResourceAmounts={}
 let drones=createDroneState(initial.drone??0,droneCapacity),serial=0,valid=true,nextCollection=interval||Infinity
 let openingDrones={...drones}
 const events:ProductionEvent[]=[],manufactures=new Map<string,ManufactureRoom>(),trades=new Map<string,TradeRoom>()
 // Capture the original main plan once; a speculative backup must not change its own predicate.
 const baseProducts=Object.fromEntries(Object.values(schedule.sourceWorkspace.mainPlan.facilities).map(room=>{
  const raw=schedule.sourceWorkspace.compatibility.facilityMetadata?.[room.roomId]?.rawProduct
  return [room.roomId,typeof raw==='string'&&parseProduct(raw)===room.product?raw:serializeProduct(room.type,room.product)??null]
 }))
 Object.defineProperties(state,{
  mowerInventoryCounts:{configurable:true,enumerable:true,get:()=>Object.fromEntries(MOWER_INVENTORY_ITEMS.map(item=>[item.name,ledger.balances[item.resource]??0]))},
  mowerFacilityProducts:{configurable:true,enumerable:true,get:()=>{
   indexedProducts()
   return {...facilityProducts}
  }},
 })
 let recycle: ReturnType<typeof createRecycleTimeline> | undefined
 const capacityByEvaluation=new WeakMap<ProductionFrame['evaluations'],Map<string,{moodBand:string;bonus:number}>>()
 let opening:ResourceAmounts|undefined=warmupHours===0?{...ledger.balances}:undefined,openingIn:ResourceAmounts={},openingOut:ResourceAmounts={}
 const unsupported=(code:string,message:string)=>{valid=false;diagnostic(code,message)}
 const record=(type:string,extra:Omit<ProductionEvent,'type'|'time'>={},time=state.time)=>events.push({time,type,...extra})
 // Append-only, local ownership: avoid cloning the complete ledger for every manufactured item.
 const tolerance=expectationMode||externalRates.length?EPS:0
 const transact=(delta:ResourceAmounts,reason:string,time=state.time)=>{
  for(const [key,n] of Object.entries(delta))if(!resources.includes(key as ResourceKind)||!Number.isFinite(n))throw new Error('Invalid production transaction')
  for(const [key,n] of Object.entries(delta))if((ledger.balances[key as ResourceKind]??0)+n<-tolerance&&!debtAllowed(key))return false
  for(const [key,n] of Object.entries(delta)){const k=key as ResourceKind,next=(ledger.balances[k]??0)+n;ledger.balances[k]=tolerance&&next<0&&next>=-tolerance?0:next;const totals=n>=0?ledger.inflows:ledger.outflows;totals[k]=(totals[k]??0)+Math.abs(n)}
  const id=`${++serial}:${reason}`;ledger.entries.push({reason:id,delta:{...delta}});ledger.appliedReasons.push(id);record(reason,{delta},time);return true
 }
 const completedTotals=()=>({exp:[...manufactures.values()].reduce((n,m)=>n+(m.completedByProduct.exp??0)*1000,0),gold:[...manufactures.values()].reduce((n,m)=>n+(m.completedByProduct.gold??0),0),fragments:[...manufactures.values()].reduce((n,m)=>n+(m.completedByProduct.fragment??0),0),orderLmd:events.filter(e=>e.type==='order-completed').reduce((n,e)=>n+(e.order?.lmdReward??0),0)})
 let openingCompleted={exp:0,gold:0,fragments:0,orderLmd:0}
 let openingManufactured=new Map<string,number>()
 let observationMarked=false
 const openingPendingManufacture=new Map<string,{product:string;quantity:number}>(),warmupReceipts:ResourceAmounts={}
 const completedSample=()=>{const total=completedTotals();return {exp:total.exp-openingCompleted.exp,gold:total.gold-openingCompleted.gold,fragments:total.fragments-openingCompleted.fragments,orderLmd:total.orderLmd-openingCompleted.orderLmd}}
 const markObservation=()=>{if(state.time<warmupHours-EPS||observationMarked)return
  if(!opening){opening={...ledger.balances};openingIn={...ledger.inflows};openingOut={...ledger.outflows};openingCompleted=completedTotals();openingManufactured=new Map([...manufactures].map(([id,m])=>[id,m.state.lifetimeItems]));recycle?.markObservation()}
  for(const m of manufactures.values())if(m.state.pendingItems)openingPendingManufacture.set(m.roomId,{product:m.state.formula.product,quantity:m.state.pendingItems})
  observationMarked=true
  if(theoretical&&warmupHours>0&&expectedBalances){
   const required:ResourceAmounts={gold:0,fragment:0}
   for(const event of events)if(event.type==='order-completed'&&event.time<=warmupHours&&event.order){required.gold!+=event.order.goldCost;required.fragment!+=event.order.fragmentCost}
   for(const t of trades.values())if(t.active&&t.active.startedAt<warmupHours){
    const snapshot=captureOrder(t.active.base,orderCapture(t,currentFrame),currentFrame.time),fraction=Math.max(0,Math.min(1,1-t.active.remainingBaseMinutes/t.active.base.baseMinutes))
    required.gold!+=snapshot.goldCost*fraction;required.fragment!+=snapshot.fragmentCost*fraction
   }
   // Warmup acquisition can continue without payment; reserve its still-unfunded work.
   for(const resource of ['gold','fragment'] as const)expectedBalances[resource]=(expectedBalances[resource]??0)-Math.max(0,(required[resource]??0)-(warmupTradeCosts[resource]??0))
  }
  if(warmupHours>0){openingDrones={...drones};openingExternal={...externalInflows}}
 }
 const cost=(m:ManufacturingState):ResourceAmounts=>Object.fromEntries(m.formula.costs.map(c=>[c.id==='4001'?'lmd':c.id==='30012'?'orirock':'device',-c.count]))
 const advanceManufacture=(m:ManufactureRoom,work:number)=>{
  const progress=advanceManufacturing(m.state,work)
  m.completedByProduct[m.state.formula.product]=(m.completedByProduct[m.state.formula.product]??0)+progress.completedItems
  m.state=progress.state
  return progress
 }
 const fund=(m:ManufactureRoom)=>{
  if(!staffedRooms.has(m.roomId))return
  if(m.pendingSwitch&&m.state.awaitingPayment)return
  if(!m.state.awaitingPayment||m.state.storedWeight+m.state.formula.storageWeight>m.state.capacityWeight+EPS)return
  const delta=cost(m.state)
  if(!Object.keys(delta).length||unlimitedMaterials||transact(delta,`manufacture-start:${m.roomId}`)){
   if(unlimitedMaterials&&Object.keys(delta).length)record('manufacture-cost',{roomId:m.roomId,delta},state.time)
   for(const [key,value] of Object.entries(delta)){const k=key as ResourceKind;materialsConsumed[k]=(materialsConsumed[k]??0)-value}
   m.state=authorizeManufacturingBatch(m.state,true).state
  }
 }
 const collect=(roomId?:string,includeTrade=true,includeManufacture=true,orderLimit=Infinity)=>{
  for(const m of manufactures.values())if(includeManufacture&&(roomId===undefined||roomId===m.roomId)&&m.state.pendingItems){const product=m.state.formula.product,n=m.state.pendingItems*(product==='exp'?1000:1);transact({[product]:n},`collect-manufacture:${m.roomId}`);const carried=openingPendingManufacture.get(m.roomId);if(carried&&carried.product===product){const excluded=Math.min(carried.quantity,m.state.pendingItems);warmupReceipts[product]=(warmupReceipts[product]??0)+excluded*(product==='exp'?1000:1);carried.quantity-=excluded}m.collectedItems+=m.state.pendingItems;m.state=collectManufacturing(m.state).state}
  for(const t of trades.values())if(includeTrade&&(roomId===undefined||roomId===t.roomId)){let count=0;while(t.pending.length&&count++<orderLimit){const o=t.pending[0]!,delta={gold:unlimitedMaterials?0:-o.goldCost,fragment:unlimitedMaterials?0:-o.fragmentCost,lmd:o.lmdReward,orundum:o.orundumReward};if(!transact(delta,`collect-order:${o.id}`))break;materialsConsumed.gold=(materialsConsumed.gold??0)+o.goldCost;materialsConsumed.fragment=(materialsConsumed.fragment??0)+o.fragmentCost;if(observationMarked&&o.completedAt<=warmupHours){warmupReceipts.lmd=(warmupReceipts.lmd??0)+o.lmdReward;warmupReceipts.orundum=(warmupReceipts.orundum??0)+o.orundumReward}t.pending.shift();t.collectedOrders++;record('order-collected',{roomId:t.roomId,orderId:o.id,order:o})}}
 }
 const rng=(t:TradeRoom)=>{t.rng=(Math.imul(1664525,t.rng)+1013904223)>>>0;return t.rng/4294967296}
 let staffedRooms=new Set<string>()
 let currentFrame:ProductionFrame
 const synchronize=(frame:ProductionFrame)=>{
  currentFrame=frame
  staffedRooms=new Set(frame.config.rooms.filter(room=>room.operatorIds.length>0).map(room=>room.id))
  if(frame.config.facilities.recycle&&!recycle)recycle=createRecycleTimeline(frame.config.facilities.recycle)
  for(const room of frame.config.rooms){
   const evaluation=frame.evaluations[room.id]!
   if(room.type==='manufacture'){
    let m=manufactures.get(room.id)
    if(!m){const formula:ManufacturingFormulaId=room.product==='exp'?'exp-medium':room.product==='fragment'?(options.fragmentFormulaByRoom?.[room.id]??(schedule.sourceWorkspace.compatibility.facilityMetadata?.[room.id]?.rawProduct==='orirock_device'?'fragment-device':'fragment-orirock')):'gold'
     m={completedByProduct:{},roomId:room.id,state:startManufacturing({formula,capacityWeight:0,paymentAuthorized:false}),blockedHours:0,blockedMaterialHours:0,collectedItems:0};manufactures.set(room.id,m);productVersion++}
    // The same efficiency snapshot has stable staffing and capacity-relevant mood boundaries.
    let capacities=capacityByEvaluation.get(frame.evaluations)
    if(!capacities){capacities=new Map();capacityByEvaluation.set(frame.evaluations,capacities)}
    const moodBand=room.operatorIds.map(id=>Number((frame.morale.get(id)??24)<12)).join('')
    let cached=capacities.get(room.id)
    if(!cached||cached.moodBand!==moodBand){cached={moodBand,bonus:evaluateManufacturingCapacity(room,frame.config,frame.active,frame.morale,frame.context)};capacities.set(room.id,cached)}
    const bonus=cached.bonus
    const capacity=[24,36,54][room.level-1]!+bonus
    m.state=updateManufacturingCapacity(m.state,Math.max(0,capacity))
   }else if(room.type==='trading'){
    let t=trades.get(room.id)
    if(!t){let hash=0;if(!expectationMode){hash=seed;for(const c of room.id)hash=Math.imul(hash^c.charCodeAt(0),16777619)>>>0}t={product:room.strategy==='orundum'?'orundum':'lmd',roomId:room.id,active:null,pending:[],completedOrders:0,collectedOrders:0,blockedHours:0,limit:0,disabled:false,rng:hash};trades.set(room.id,t);productVersion++}
    const capacity=evaluateTradeOrderCapacity(room,frame.config,frame.active,evaluation);t.limit=capacity.limit
    if(capacity.limit===null)unsupported('UNQUANTIFIED_ORDER_CAPACITY',`${room.id}：${capacity.unquantified.join('；')}，停止新单获取`)
   }
  }
 }
 const switchProduct=(m:ManufactureRoom,target:string,direct=false)=>{
  const formula=MOWER_MANUFACTURING_FORMULAS[target]!
  const fromProduct=manufacturingProductId(m.state.formula.id)
  if(direct&&!m.state.awaitingPayment)record('product-switch-cancelled-work',{roomId:m.roomId,amount:m.state.formula.baseMinutes-m.state.remainingBaseMinutes,fromProduct,toProduct:target})
  // Collect completed old products before replacing the formula; partial work has no output.
  collect(m.roomId,false,true)
  const previous=m.state
  m.state={...startManufacturing({formula,capacityWeight:previous.capacityWeight,paymentAuthorized:false}),lifetimeItems:previous.lifetimeItems,lifetimeBatches:previous.lifetimeBatches}
  delete m.pendingSwitch;productVersion++
  record('product-switched',{roomId:m.roomId,fromProduct,toProduct:target})
 }
 const synchronizeProducts=(frame:ProductionFrame)=>{
  if(!switchSettings.enable||!frame.desiredProducts)return
  const reject=(room:string,target:string,reason:string)=>{const key=room+':'+target+':'+reason;if(!switchErrors.has(key)){switchErrors.add(key);unsupported('PRODUCT_SWITCH_UNSUPPORTED',`${room}：${reason}`)}}
  for(const m of manufactures.values()){
   const target=frame.desiredProducts[m.roomId]??manufacturingProductId(m.state.formula.id)
   if(target===manufacturingProductId(m.state.formula.id)){delete m.pendingSwitch;continue}
   const formula=MOWER_MANUFACTURING_FORMULAS[target]
   if(!formula){reject(m.roomId,target,'切换目标配方未知');delete m.pendingSwitch;continue}
   if(m.pendingSwitch?.target!==target)m.pendingSwitch={target,accelerated:false}
   if(m.state.awaitingPayment){
    // An unfunded idle facility has no current unit to finish.
    if(m.pendingSwitch.readyAt===undefined)m.pendingSwitch.readyAt=state.time+(m.pendingSwitch.accelerated&&switchSettings.grandet_mode?switchSettings.waiting_seconds/3600:0)
    if(state.time>=m.pendingSwitch.readyAt-EPS)switchProduct(m,target)
   }
  }
  const pending=[...manufactures.values()].filter(m=>staffedRooms.has(m.roomId)&&m.pendingSwitch&&!m.pendingSwitch.accelerated&&!m.state.awaitingPayment)
  const plans=pending.map(m=>({m,...planMowerProductSwitchDrones(m.state.remainingBaseMinutes*60,switchSettings,manufacturingProductId(m.state.formula.id),m.pendingSwitch!.target)}))
  const required=plans.reduce((sum,p)=>sum+p.drones,0),insufficient=!theoretical&&required>Math.floor(drones.stock+EPS)
  for(const plan of plans){
   const {m}=plan,pendingSwitch=m.pendingSwitch!
   if(insufficient&&!plan.naturalOnly){if(switchSettings.direct_when_drones_insufficient)switchProduct(m,pendingSwitch.target,true);continue}
   pendingSwitch.accelerated=true
   if(plan.drones){
    if(theoretical)ensureExpectedBalances(frame)
    else {const spent=spendDrones(drones,plan.drones);drones=spent.state;transact({drone:-plan.drones},'product-switch-drone')}
    const formula=structuredClone(m.state.formula),result=advanceManufacture(m,plan.drones*3)
    if(theoretical)reserveSwitchWork(formula,result.consumedBaseMinutes,plan.drones)
    record(theoretical?'generated-switch-reserved':'product-switch-drone',{roomId:m.roomId,amount:plan.drones})
    if(result.unusedBaseMinutes>EPS)record('product-switch-drone-loss',{roomId:m.roomId,amount:result.unusedBaseMinutes})
   }
   if(m.state.awaitingPayment){pendingSwitch.readyAt=state.time+(switchSettings.grandet_mode?switchSettings.waiting_seconds/3600:0);if(state.time>=pendingSwitch.readyAt-EPS)switchProduct(m,pendingSwitch.target)}
  }
  for(const t of trades.values()){
   const target=frame.desiredProducts[t.roomId]??t.product
   if(target===t.product)continue
   const room=frame.config.rooms.find(r=>r.id===t.roomId)!
   if(!['lmd','orundum'].includes(target)||room.level<3){reject(t.roomId,target,'贸易订单类型切换需要三级设施及有效订单类型');continue}
   const previous=t.product;t.product=target;productVersion++
   record('product-switched',{roomId:t.roomId,fromProduct:previous,toProduct:target})
  }
 }
 let productVersion=0
 let snapshotVersion=-1,products:Record<string,string>
 let facilityProducts:Record<string,string|null>
 const indexedProducts=()=>{
  if(snapshotVersion!==productVersion){
   products={}
   for(const m of manufactures.values())products[m.roomId]=manufacturingProductId(m.state.formula.id)
   for(const t of trades.values())products[t.roomId]=t.product
   facilityProducts={...baseProducts,...products}
   snapshotVersion=productVersion
  }
  return products
 }
 const actualProducts=()=>({...indexedProducts()})
 const orderCapture=(t:TradeRoom,frame:ProductionFrame,recordRunners=false):SpecialCapture=>{
  const a=t.active!,c=capture(frame,t.roomId)
   if(a.base.mode==='gold'){
    const policy=(state.config.runOrderPolicies??schedule.runOrderPolicies).find(p=>p.roomId===t.roomId)
    const level=schedule.rooms.find(r=>r.roomId===t.roomId)!.level
    const runners=policy?.orderedOperatorIds.filter(id=>{const name=OPERATOR_MAP.get(id)?.name;return name==='但书'||level===3&&name==='龙舌兰'})??[]
    if(runners.length){
     c.proviso=Math.max(c.proviso??0,...runners.map(id=>runOrderSkillRank(frame.config,id,'proviso'))) as 0|1|2
     c.tequila=Math.max(c.tequila??0,...runners.map(id=>runOrderSkillRank(frame.config,id,'tequila'))) as 0|1|2
     if(recordRunners)record('run-order-ideal',{roomId:t.roomId,orderId:a.id,operatorIds:[...new Set(runners)]})
    }
   }
   // Workload-changing modes are explicit acquisition-start snapshots; later staffing cannot reroll them.
   c.pepe=a.base.mode==='pepe';c.closure=a.base.mode==='closure'
  return c
 }
 const finish=(frame:ProductionFrame)=>{
  for(const t of trades.values())if(t.active&&t.active.remainingBaseMinutes<=EPS){
   const a=t.active,c=orderCapture(t,frame,true)
   const snapshot=finishOrder({...a,remainingBaseMinutes:0},c,state.time)
   t.pending.push(snapshot);t.completedOrders++;t.active=null
   record('order-completed',{roomId:t.roomId,orderId:a.id,order:snapshot})
  }
 }
 const openWork=(frame:ProductionFrame)=>{
  for(const m of manufactures.values())fund(m)
  for(const t of trades.values())if(staffedRooms.has(t.roomId)&&!t.active&&!t.disabled&&t.limit!==null&&t.pending.length<t.limit){
   const room=frame.config.rooms.find(r=>r.id===t.roomId)!,c=capture(frame,t.roomId)
   const policy=(state.config.runOrderPolicies??schedule.runOrderPolicies).find(p=>p.roomId===t.roomId)
   if(t.product!=='orundum'){
    for(const id of policy?.orderedOperatorIds??[]){
     if(hasOperatorSkill(frame.config,id,'trade_ord_pepe[000]'))c.pepe=true
     if(hasOperatorSkill(frame.config,id,'trade_ord_closure[000]'))c.closure=true
    }
   }
   const orderMode:OrderMode=t.product==='orundum'?'orundum':c.pepe?'pepe':c.closure?'closure':'gold'
   let orderQuality:Pick<OperatorEfficiencyResult,'quality'|'qualityWarmup'>=frame.evaluations[t.roomId]!
   if(orderMode==='gold'){
    let activeIds=room.operatorIds.filter(id=>frame.active.has(id))
    if(policy){
     const slots=schedule.rooms.find(r=>r.roomId===t.roomId)!.slots
     const displaced=tradeRunOrderSlots(slots)
      .filter(slot=>policy.orderedOperatorIds.includes(slot.operatorId))
      .map(slot=>state.occupants[`${t.roomId}_${slot.slotIndex}`])
     activeIds=activeIds.filter(id=>!displaced.includes(id))
     orderQuality=temporalTradeQuality(activeIds,room.quality,frame.config,frame.skillTime,room.level)
    }
    const tailors=activeIds.filter(id=>qualitySkillWarmupHours(id,frame.config)>0)
    if(tailors.length>1)throw new Error(`${room.id}：暂不支持多名裁缝类干员同时影响订单概率（${tailors.map(id=>OPERATOR_MAP.get(id)?.name??id).join('、')}）；请调整排班后重新演算。`)
   }
   if(orderMode==='pepe'&&target==='trading')diagnostic('PEPE_DRONE_UNVERIFIED',`${t.roomId}：佩佩订单无人机加速未核实；保留无人机库存，不计加速`)
   try{const distribution=getOrderDistribution(room.level,orderQuality.quality,orderMode,orderQuality.qualityWarmup),base=expectationMode?expectedBaseOrder(distribution):selectBaseOrder(distribution,rng(t));t.active=startOrder({id:`${t.roomId}:${t.completedOrders+1}`,startedAt:state.time,base});record('order-started',{roomId:t.roomId,orderId:t.active.id})}
   catch(error){t.disabled=true;unsupported('ORDER_DISTRIBUTION_UNSUPPORTED',`${t.roomId}：${String(error)}`)}
  }
 }
 const chargeRate=(f:ProductionFrame)=>Math.max(0,1+f.config.rooms.filter(r=>r.type==='power').reduce((n,r)=>n+(f.evaluations[r.id]!.efficiencyPercent-100)/100,0))/6
 const expected:ExpectedProduction={output:{exp:0,gold:0,fragments:0,orderLmd:0,orundum:0,virtualGold:0},costs:{},orders:{total:0,other:0,rows:[2,3,4].map(gold=>({gold,count:0,ratio:0})),expected:true},droneGenerated:0,droneAllocated:0,recycleCount:0,...(theoretical?{droneUnallocated:0,droneLost:0,droneSwitchAllocated:0}: {})}
 let expectedBalances:ResourceAmounts|undefined
 const warmupTradeCosts:ResourceAmounts={}
 let recordExpectedWork=true
 const expectedCost=(resource:ResourceKind,amount:number)=>{if(recordExpectedWork)expected.costs[resource]=(expected.costs[resource]??0)+amount;expectedBalances![resource]=(expectedBalances![resource]??0)-amount}
 const fundedFraction=(fraction:number,costs:ResourceAmounts,goldDebt=false)=>{
  if(unlimitedMaterials||options.allowMaterialDebt===true)return fraction
  for(const [resource,amount] of Object.entries(costs))if(amount>0&&!(resource==='gold'&&goldDebt))fraction=Math.min(fraction,Math.max(0,expectedBalances![resource as ResourceKind]??0)/amount)
  return Math.max(0,fraction)
 }
 const receivedExpected=(resource:ResourceKind,amount:number)=>{expectedBalances![resource]=(expectedBalances![resource]??0)+amount}
 const creditManufacture=(m:ManufactureRoom,work:number)=>{
  const formula=m.state.formula,costs=Object.fromEntries(Object.entries(cost(m.state)).map(([resource,value])=>[resource,-value]))
  const batches=fundedFraction(work/formula.baseMinutes,costs),fraction=batches*formula.batchSize
  if(recordExpectedWork){
   if(formula.product==='exp')expected.output.exp+=fraction*1000
   else if(formula.product==='gold')expected.output.gold+=fraction
   else expected.output.fragments=(expected.output.fragments??0)+fraction
  }
  for(const [resource,value] of Object.entries(costs))expectedCost(resource as ResourceKind,value*batches)
  receivedExpected(formula.product,fraction*(formula.product==='exp'?1000:1))
  return batches*formula.baseMinutes
 }
 const expectedSnapshots=new Map<string,{key:string;snapshot:ReturnType<typeof captureOrder>}>()
 const creditTrade=(t:TradeRoom,work:number,frame:ProductionFrame)=>{
  const a=t.active;if(!a||work<=0)return 0
  const effects=orderCapture(t,frame),key=[a.id,effects.proviso,effects.tequila,effects.uOfficial,effects.pepe,effects.closure].join(':')
  let cached=expectedSnapshots.get(t.roomId)
  if(!cached||cached.key!==key){cached={key,snapshot:captureOrder(a.base,effects,frame.time)};expectedSnapshots.set(t.roomId,cached)}
  const snapshot=cached.snapshot,fraction=fundedFraction(work/a.base.baseMinutes,{gold:snapshot.goldCost,fragment:snapshot.fragmentCost},options.allowGoldDebt===true)
  if(recordExpectedWork){
   expected.output.orderLmd+=fraction*snapshot.lmdReward
   expected.output.orundum=(expected.output.orundum??0)+fraction*snapshot.orundumReward
   expected.output.virtualGold=(expected.output.virtualGold??0)+fraction*virtualGoldEquivalent(snapshot)
  }
  expectedCost('gold',fraction*snapshot.goldCost);expectedCost('fragment',fraction*snapshot.fragmentCost)
  if(theoretical&&!recordExpectedWork){warmupTradeCosts.gold=(warmupTradeCosts.gold??0)+fraction*snapshot.goldCost;warmupTradeCosts.fragment=(warmupTradeCosts.fragment??0)+fraction*snapshot.fragmentCost}
  receivedExpected('lmd',fraction*snapshot.lmdReward);receivedExpected('orundum',fraction*snapshot.orundumReward)
  if(recordExpectedWork){expected.orders.total+=fraction
  for(const component of a.base.expectationComponents??[a.base]){
   const row=component.mode==='gold'?expected.orders.rows.find(row=>row.gold===component.goldCost):undefined
   if(row)row.count+=fraction*component.probability
   else expected.orders.other+=fraction*component.probability
  }}
  return fraction*a.base.baseMinutes
 }
 const staffed=(frame:ProductionFrame,roomId:string)=>!!frame.config.rooms.find(room=>room.id===roomId)?.operatorIds.length
 const ensureExpectedBalances=(frame:ProductionFrame)=>{
  if(!expectedBalances){
   expectedBalances={...ledger.balances}
   // Open manufacturing batches were paid up front; restore their unused material share.
   for(const m of manufactures.values())if(!m.state.awaitingPayment)for(const [resource,value] of Object.entries(cost(m.state)))expectedBalances[resource as ResourceKind]=(expectedBalances[resource as ResourceKind]??0)-value*m.state.remainingBaseMinutes/m.state.formula.baseMinutes
   if(!theoretical&&warmupHours>0)for(const t of trades.values()){
    // Completed warmup orders and the worked share of a crossing order already used these inputs.
    const reserve=(gold:number,fragment:number,fraction=1)=>{
     expectedBalances!.gold=(expectedBalances!.gold??0)-gold*fraction
     expectedBalances!.fragment=(expectedBalances!.fragment??0)-fragment*fraction
    }
    for(const order of t.pending)if(order.completedAt<=warmupHours)reserve(order.goldCost,order.fragmentCost)
    if(t.active&&t.active.startedAt<warmupHours){
     const snapshot=captureOrder(t.active.base,orderCapture(t,frame),frame.time)
     const fraction=Math.max(0,Math.min(1,1-t.active.remainingBaseMinutes/t.active.base.baseMinutes))
     reserve(snapshot.goldCost,snapshot.fragmentCost,fraction)
    }
   }
  }
 }
 type SwitchWork={remaining:number;workPerDrone:number;formula:ManufacturingState['formula'];costsPerDrone:ResourceAmounts}
 const switchWork:SwitchWork[]=[]
 const formulaCosts=(formula:ManufacturingState['formula']):ResourceAmounts=>Object.fromEntries(formula.costs.map(c=>[c.id==='4001'?'lmd':c.id==='30012'?'orirock':'device',c.count]))
 const reserveSwitchWork=(formula:ManufacturingState['formula'],work:number,count:number)=>{
  const costs=formulaCosts(formula),batches=fundedFraction(work/formula.baseMinutes,costs)
  for(const [resource,amount] of Object.entries(costs))expectedBalances![resource as ResourceKind]=(expectedBalances![resource as ResourceKind]??0)-amount*batches
  switchWork.push({remaining:count,workPerDrone:batches*formula.baseMinutes/count,formula,costsPerDrone:Object.fromEntries(Object.entries(costs).map(([resource,amount])=>[resource,amount*batches/count]))})
 }
 const generatedTarget=()=>{
  const roomId=state.config.mowerDroneRoom
  if(!roomId||!staffedRooms.has(roomId))return undefined
  const m=manufactures.get(roomId)
  if(m)return !m.pendingSwitch&&!m.state.awaitingPayment&&!m.state.blockedByStorage?m:undefined
  const t=trades.get(roomId)
  return t?.active&&t.product!=='orundum'&&t.active.base.mode!=='orundum'&&t.active.base.mode!=='pepe'?t:undefined
 }
 const allocateGenerated=(count:number,frame:ProductionFrame)=>{
  let available=count,allocated=0,lost=0,switchAllocated=0
  while(available>EPS&&switchWork.length){
   const reservation=switchWork[0]!,n=Math.min(available,reservation.remaining),work=n*reservation.workPerDrone
   const formula=reservation.formula,fraction=work/formula.baseMinutes*formula.batchSize,amount=fraction*(formula.product==='exp'?1000:1)
   receivedExpected(formula.product,amount)
   if(recordExpectedWork){
    if(formula.product==='exp')expected.output.exp+=amount
    else if(formula.product==='gold')expected.output.gold+=amount
    else expected.output.fragments=(expected.output.fragments??0)+amount
    for(const [resource,cost] of Object.entries(reservation.costsPerDrone))expected.costs[resource as ResourceKind]=(expected.costs[resource as ResourceKind]??0)+cost*n
   }
   allocated+=work/3;switchAllocated+=work/3;lost+=n-work/3
   reservation.remaining-=n;available-=n
   if(reservation.remaining<=EPS)switchWork.shift()
  }
  if(available>EPS){
   const room=generatedTarget()
   if(room)allocated+=('active' in room?creditTrade(room,available*3,frame):creditManufacture(room,available*3))/3
  }
  if(recordExpectedWork){
   expected.droneGenerated+=count;expected.droneAllocated+=allocated
   expected.droneSwitchAllocated!+=switchAllocated;expected.droneLost!+=Math.max(0,lost)
   expected.droneUnallocated!+=Math.max(0,count-allocated-lost)
  }
 }
 // Income integrates divisible work. The physical timeline remains the scheduling/stock model.
 const observeExpected=(hours:number,frame:ProductionFrame)=>{
  if(!expectationMode)return
  const sampled=Math.max(0,state.time+hours-Math.max(state.time,warmupHours));if(!theoretical&&sampled<=0)return
  recordExpectedWork=!theoretical||state.time>=warmupHours-EPS
  const observed=theoretical?hours:sampled
  ensureExpectedBalances(frame)
  for(const [resource,amount] of externalRates)receivedExpected(resource as ResourceKind,amount*observed/24)
  for(const m of manufactures.values())if(staffed(frame,m.roomId)&&!m.state.awaitingPayment&&!m.state.blockedByStorage)
   creditManufacture(m,Math.min(m.state.remainingBaseMinutes,observed*60*frame.evaluations[m.roomId]!.efficiencyPercent/100))
  for(const t of trades.values())if(t.active&&staffed(frame,t.roomId))
   creditTrade(t,Math.min(t.active.remainingBaseMinutes,observed*60*(t.active.base.efficiencyAffected?frame.evaluations[t.roomId]!.efficiencyPercent/100:1)),frame)
  if(theoretical){allocateGenerated(hours*60*chargeRate(frame),frame);return}
  const generated=sampled*60*chargeRate(frame);expected.droneGenerated+=generated
  if(theoretical||target==='none')return
  if(target==='trading'){
   const t=(options.droneRoomId||options.droneTradingRoomId)?trades.get((options.droneRoomId||options.droneTradingRoomId)!):[...trades.values()][0]
   if(t?.active&&t.active.base.mode!=='pepe'&&staffed(frame,t.roomId)){expected.droneAllocated+=creditTrade(t,generated*3,frame)/3}
  }else{
   const m=[...manufactures.values()].find(m=>options.droneRoomId?m.roomId===options.droneRoomId:m.state.formula.product===target)
   if(m&&staffed(frame,m.roomId)&&!m.state.awaitingPayment&&!m.state.blockedByStorage){expected.droneAllocated+=creditManufacture(m,generated*3)/3}
  }
 }
 let nextDailyClear=24
  const spendSurplus=()=>{
   if(nativeScheduler||theoretical)return
   const isDailyClear=state.time>=nextDailyClear-EPS
   const isCapacityReached=drones.stock>=drones.capacity-EPS
   if(target==='none'||(!isCapacityReached&&!isDailyClear))return
   let budget=Math.max(0,Math.floor(drones.stock+EPS)-reserve)
   if(budget<=0)return
   if(target==='trading'){
    const targetTrade=(options.droneRoomId||options.droneTradingRoomId)?trades.get((options.droneRoomId||options.droneTradingRoomId)!):[...trades.values()][0]
    if(targetTrade?.active&&staffedRooms.has(targetTrade.roomId)&&targetTrade.active.base.mode!=='pepe'&&targetTrade.active.remainingBaseMinutes>EPS){
     while(budget>0&&targetTrade.active&&targetTrade.active.remainingBaseMinutes>EPS){
      const remaining=targetTrade.active.remainingBaseMinutes
      const n=Math.min(budget,Math.ceil((remaining-EPS)/3))
      if(n<=0)break
      const spent=spendDrones(drones,n);drones=spent.state;transact({drone:-n},'trade-drone');budget-=n
      targetTrade.active=advanceOrder(targetTrade.active,{elapsedMinutes:0,efficiency:1,droneBaseMinutes:spent.baseMinutes}).order
      record('trade-drone',{roomId:targetTrade.roomId,amount:n})
     }
    }
    return
   }
   for(const m of manufactures.values()){
    if(!staffedRooms.has(m.roomId))continue
    if(options.droneRoomId ? m.roomId!==options.droneRoomId : m.state.formula.product!==target)continue
    // Whole drones supply base work; excess crosses a paid, capacity-checked batch boundary.
    while(budget>0){
     fund(m);let remaining=nextManufacturingEvent(m.state);if(remaining===null)break
     if(remaining<=EPS){advanceManufacture(m,remaining+EPS);if(interval===0)collect(m.roomId);fund(m);remaining=nextManufacturingEvent(m.state);if(remaining===null)break}
     const n=Math.min(budget,Math.max(1,Math.ceil((remaining-EPS)/3)))
     if(n<=0)break
     const spent=spendDrones(drones,n);drones=spent.state;transact({drone:-n},'manufacture-drone');budget-=n
     let remainingWork=spent.baseMinutes
     while(remainingWork>EPS){
      const progress=advanceManufacture(m,remainingWork);remainingWork=progress.unusedBaseMinutes
      if(interval===0)collect(m.roomId)
      fund(m)
      if(!progress.consumedBaseMinutes||nextManufacturingEvent(m.state)===null)break
     }
     if(remainingWork>EPS)record('unused-drone-base-minutes',{roomId:m.roomId,amount:remainingWork})
     record('manufacture-drone',{roomId:m.roomId,amount:n})
    }
    if(!budget)break
   }
  }
  const settle=(getFrame:()=>ProductionFrame)=>{
   let frame=getFrame();synchronize(frame);synchronizeProducts(frame);finish(frame)
   if(!nativeScheduler&&(interval===0||state.time>=nextCollection-EPS)){
    collect();const collected=recycle?.collect()??0;if(collected)record('recycle-collected',{roomId:'recycle',amount:collected})
    if(interval>0)nextCollection=(Math.floor((state.time+EPS)/interval)+1)*interval
   }
   frame=getFrame();synchronize(frame);synchronizeProducts(frame);openWork(frame)
   while(true){
    const beforeSpending=serial
    spendSurplus()
    if(serial===beforeSpending)break
    finish(getFrame());collect(undefined,!nativeScheduler);openWork(getFrame())
   }
   if(state.time>=nextDailyClear-EPS){
    nextDailyClear=(Math.floor((state.time+EPS)/24)+1)*24
   }
   markObservation()
  }
  const finalize=(frame:ProductionFrame)=>{
   if(!valid)return
   finish(frame)
   collect()
   const collected=recycle?.collect()??0
   if(collected)record('recycle-collected',{roomId:'recycle',amount:collected})
  }
  const droneWorkRate=(frame:ProductionFrame,roomId:string)=>theoretical&&!switchWork.length&&generatedTarget()?.roomId===roomId?chargeRate(frame)*3:0
  const workRate=(frame:ProductionFrame,roomId:string,natural:number)=>!staffed(frame,roomId)?0:natural+droneWorkRate(frame,roomId)
  const externalFundingHours=(required:ResourceAmounts)=>{
   let wait=0
   for(const [resource,amount] of Object.entries(required)){
    if(debtAllowed(resource))continue
    const gap=amount-(ledger.balances[resource as ResourceKind]??0)
    if(gap<=EPS)continue
    const rate=(dailyExternal[resource as keyof typeof dailyExternal]??0)/24
    if(rate<=0)return Infinity
    wait=Math.max(wait,gap/rate)
   }
   return wait>EPS?wait:Infinity
  }
  const nextStep=(maximum:number,getFrame:(offset:number)=>ProductionFrame,constantRates=false)=>{
   let dt=Math.min(maximum,nativeScheduler?Infinity:nextCollection-state.time)
   for(const m of manufactures.values())if(m.pendingSwitch){
    if(m.pendingSwitch.readyAt!==undefined)dt=Math.min(dt,Math.max(0,m.pendingSwitch.readyAt-state.time))
    else if(!m.pendingSwitch.accelerated&&staffedRooms.has(m.roomId))dt=Math.min(dt,1/60)
   }
   if(!unlimitedMaterials&&options.allowMaterialDebt!==true){
    for(const m of manufactures.values())if(m.state.awaitingPayment&&!m.state.blockedByStorage)
     dt=Math.min(dt,externalFundingHours(Object.fromEntries(Object.entries(cost(m.state)).map(([resource,delta])=>[resource,-delta]))))
    if(!nativeScheduler&&interval===0)for(const t of trades.values()){
     const order=t.pending[0]
     if(order)dt=Math.min(dt,externalFundingHours({gold:order.goldCost,fragment:order.fragmentCost}))
    }
   }
   const zero=getFrame(0)
   if(recycle)dt=Math.min(dt,recycle.nextEventHours(evaluateRecycleEfficiency(zero.config,{activeIds:zero.active}).efficiencyPercent))
   // Capped charging is an event; smaller numerical steps must not change spending policy.
   const targetTrade=(options.droneRoomId||options.droneTradingRoomId)?trades.get((options.droneRoomId||options.droneTradingRoomId)!):[...trades.values()][0]
   const rate=chargeRate(zero),canSpend=target==='trading'?(targetTrade?.active!==null&&targetTrade?.active!==undefined):(target!=='none'&&[...manufactures.values()].some(m=>(options.droneRoomId?m.roomId===options.droneRoomId:m.state.formula.product===target)&&nextManufacturingEvent(m.state)!==null))
   if(!nativeScheduler&&!theoretical&&target!=='none'){
    if(canSpend&&rate>0&&drones.stock<drones.capacity-EPS)dt=Math.min(dt,(drones.capacity-drones.stock)/rate/60)
    if(nextDailyClear>state.time+EPS)dt=Math.min(dt,nextDailyClear-state.time)
   }
   const boundaries=(f:ProductionFrame)=>{
    const limits:{rate:number;remaining:number}[]=[]
    if(theoretical&&switchWork.length)limits.push({rate:chargeRate(f),remaining:switchWork[0]!.remaining})
    for(const m of manufactures.values()){
     const remaining=nextManufacturingEvent(m.state)
     if(remaining!==null)limits.push({rate:workRate(f,m.roomId,f.evaluations[m.roomId]!.efficiencyPercent/100),remaining})
    }
    for(const t of trades.values())if(t.active){
     const factor=t.active.base.efficiencyAffected?f.evaluations[t.roomId]!.efficiencyPercent/100:1
     limits.push({rate:workRate(f,t.roomId,factor),remaining:Math.max(0,t.active.remainingBaseMinutes)})
    }
    return limits
   }
   const bisect=(reaches:(hours:number)=>boolean)=>{
    let lo=0,hi=dt
    for(let n=0;n<48;n++){
     const mid=(lo+hi)/2
     if(reaches(mid))hi=mid
     else lo=mid
    }
    return {lo,hi}
   }
   const fixed=constantRates?boundaries(zero):undefined
   const crosses=(h:number)=>(fixed??boundaries(getFrame(h/2))).some(b=>h*60*b.rate>=b.remaining)
   if(fixed){
    // With constant rates only the earliest completion can end this interval.
    // Use the same 48 bisection steps as the time-varying clock, including ties.
    let first:(typeof fixed)[number]|undefined
    for(const b of fixed)if(dt*60*b.rate>=b.remaining&&(!first||b.remaining/b.rate<first.remaining/first.rate))first=b
    if(!first)return dt
    const {rate,remaining}=first
    const {lo,hi}=bisect(h=>h*60*rate>=remaining)
    // Verify the lower endpoint against every room in case division rounded
    // two deadlines into the opposite order. The upper already crosses.
    if(!lo||!crosses(lo))return hi
   }
   if(crosses(dt))dt=bisect(crosses).hi
   return dt
  }
  const advance=(hours:number,frame:ProductionFrame)=>{
   const physicalDroneRoom=theoretical&&!switchWork.length?generatedTarget()?.roomId:undefined
   const physicalDroneWork=hours*60*chargeRate(frame)*3
   observeExpected(hours,frame)
   if(externalRates.length){const external=Object.fromEntries(externalRates.map(([resource,amount])=>[resource,amount*hours/24])) as ResourceAmounts;transact(external,'external-material',state.time+hours);for(const [resource,amount] of Object.entries(external))externalInflows[resource as ResourceKind]=(externalInflows[resource as ResourceKind]??0)+amount}
   if(recycle){
    const before=recycle.report();recycle.advance(hours,evaluateRecycleEfficiency(frame.config,{activeIds:frame.active}).efficiencyPercent)
    if(expectationMode&&state.time>=warmupHours-EPS){const after=recycle.report();expected.recycleCount+=after.completedItems-before.completedItems+(before.remainingBaseHours-after.remainingBaseHours)/(RECYCLE_RULES.recycleTimeRequirement/3600)}
   }
   const previous=drones;if(!theoretical)drones=generateDrones(drones,hours*60,chargeRate(frame))
   const accepted=drones.stock-previous.stock
   if(accepted>0)transact({drone:accepted},'drone-generated',state.time+hours)
   for(const m of manufactures.values()){
    if(m.state.blockedByStorage)m.blockedHours+=hours
    else if(m.state.awaitingPayment)m.blockedMaterialHours+=hours
    advanceManufacture(m,(!staffed(frame,m.roomId)?0:hours*60*frame.evaluations[m.roomId]!.efficiencyPercent/100)+(physicalDroneRoom===m.roomId?physicalDroneWork:0))
   }
   for(const t of trades.values())if(t.active)t.active=advanceOrder(t.active,{elapsedMinutes:!staffed(frame,t.roomId)?0:hours*60,efficiency:frame.evaluations[t.roomId]!.efficiencyPercent/100,droneBaseMinutes:physicalDroneRoom===t.roomId?physicalDroneWork:0}).order;else if(!t.disabled)t.blockedHours+=hours
  }
  const report=():ProductionReport=>({...(expectationMode?{expected:{...expected,...(theoretical?{pendingSwitchDrones:switchWork.reduce((sum,item)=>sum+item.remaining,0)}:{}),output:{...expected.output},costs:{...expected.costs},orders:{...expected.orders,rows:expected.orders.rows.map(row=>({...row,ratio:expected.orders.total?row.count/expected.orders.total:0}))}}}:{}),success:valid,ledger,sample:{external:difference(externalInflows,openingExternal),completed:completedSample(),warmupReceipts:{...warmupReceipts},opening:opening??{...ledger.balances},closing:{...ledger.balances},inflows:difference(ledger.inflows,openingIn),outflows:difference(ledger.outflows,openingOut),net:difference(ledger.balances,opening??ledger.balances)},materialsConsumed:{...materialsConsumed},drones,events,
   ...(recycle?{recycle:recycle.report()}:{}),
   ...(!theoretical?{sampleDrones:{opening:openingDrones.stock,closing:drones.stock,generated:drones.generated-openingDrones.generated,consumed:drones.consumed-openingDrones.consumed,overflow:drones.overflow-openingDrones.overflow}}:{}),
   assumptions:{expectationMode,timingModel:theoretical?'theoretical-events-v1':'native-io-v1',...(theoretical?{droneAllocationModel:'generated-capacity-v1' as const}:{}),outputMode,inventoryMode,allowGoldDebt:options.allowGoldDebt===true,allowMaterialDebt:options.allowMaterialDebt===true,dailyExternalResources:{...dailyExternal},...(expectationMode?{}:{seed}),runOrderMode:'ideal',droneTarget:target,droneRoomId:options.droneRoomId,droneReserve:reserve,collectionIntervalHours:interval,orderSnapshotPolicy:'acquisition-start-v1: base distribution and Pepe/Closure workload at start; U-Official/Proviso/Tequila conversion at completion; payment at collection; simultaneous facilities use schedule order'},
   manufacturing:[...manufactures.values()].map(m=>({roomId:m.roomId,product:m.state.formula.product,completedItems:m.state.lifetimeItems,sampleCompletedItems:m.state.lifetimeItems-(openingManufactured.get(m.roomId)??0),pendingItems:m.state.pendingItems,remainingBaseMinutes:m.state.remainingBaseMinutes,blockedHours:m.blockedHours,blockedMaterialHours:m.blockedMaterialHours})),
   trading:[...trades.values()].map(t=>({roomId:t.roomId,completedOrders:t.completedOrders,collectedOrders:t.collectedOrders,pendingOrders:t.pending,remainingBaseMinutes:t.active?.remainingBaseMinutes??null,blockedHours:t.blockedHours}))})
  if(switchSettings.enable)diagnostic('PRODUCT_SWITCH_SIMULATION_MODEL',theoretical?'理论切产物按当前份基础工作量及配置用量和损耗推进，不等待无人机库存；旧配方有效工作和材料成本先预留，后续生成能力优先结算，不重复分配给普通目标。收入与成本按能力生成阶段归属，期末未结算份额不计收益。':'切产物按当前份基础工作量、共享无人机库存及配置的损耗和等待规则推进；旧产物先收取，已有贸易订单保留。确认缓冲按暂停开工建模，未模拟设备识别、页面操作及换班前批量切换的驻场等待。')
  if(switchSettings.enable&&switchSettings.direct_when_drones_insufficient)diagnostic('PRODUCT_SWITCH_CANCEL_COST_MODEL','直接取消当前制造份时不计完成产物，保留已发生的开工扣料；游戏取消时的材料返还规则未实测。')
  if(potential)diagnostic('POTENTIAL_OUTPUT_MODEL',theoretical?'理论期望按工作量累计产出；潜在模式忽略材料不足，库存记录仅供调度和观察，不代表实际到账。':'直观产出模式：忽略材料库存不足，设施容量与收取按 Mower 排班执行，完成即计产出；账本为测算辅助，不代表实际到账。无人机仍按所选策略及实际生成量使用。')
  diagnostic('MANUFACTURING_RECIPES_UNLOCKED','制造配方默认已解锁，不根据当前制造站等级推断历史解锁状态。')
  if(expectationMode)diagnostic('EXPECTED_ORDER_MODEL',(theoretical?'理论期望模式：':'数学期望模式：')+'按有效工作时间累计制造、订单、材料成本和回收的小数产出；订单按原始概率逐档应用特殊效果。'+(theoretical?'无人机仅按采样期生成能力及当前生效目标分段计算，不模拟库存、容量、阈值和用机等待；切产物预留份额优先结算，未结算部分不计收益。':'无人机按采样期生成的加速能力折算，不计期初库存，也不重复计入实际消耗。')+'调度、缺料、容量和库存阈值耦合下为连续平均模型的近似期望。')
  diagnostic('IDEAL_RUN_ORDER_ASSUMPTIONS',theoretical?'理论模式保留理想跑单的订单效果，不安排临时换人或原生读单唤醒，不消耗跑单干员心情和额外无人机。':'理想跑单按已解锁的佩佩/可露希尔候选决定新单模式，在普通订单完成时应用但书或龙舌兰的跑单效果；保留 Mower 任务读取、排序与唤醒，不临时换人、不等待、不消耗跑单干员心情或无人机。常规排班和无人机目标策略仍执行。')
  diagnostic('DRONE_ALLOCATION_POLICY',theoretical?'理论模式按生成能力连续分配至当前生效目标；目标变更后按新房间和产物计算，切产物份额先结算，无法使用的能力不产生收益。不模拟无人机库存与使用阈值。':nativeScheduler?`无人机由 Mower 的任务阶段使用：每 ${schedule.assumptions.droneIntervalHours ?? 3} 小时待办检查；普通制造站保留 ${schedule.assumptions.droneCountLimit ?? 100} 架，贸易站按当前订单及跑单规则加速；产物切换沿用专用规则，不额外消耗跑单无人机。`:`无人机采用满仓及每日彻底清空加速${options.droneRoomId&&target!=='none'?`设施(${options.droneRoomId})`:target==='gold'?'赤金':target==='exp'?'作战记录':target==='trading'?`贸易站(${options.droneTradingRoomId??'默认'})`:'关闭'}、保留 ${reserve} 架策略，以保证计算稳定。`)

  // Concrete facilities are the only owner of production timers and drone stock.
  // Native scheduling adapters read these at the observation clock, never from a
  // projected daily total or a previous task deadline.
  const nativeManufactureDroneMaximum=(room:string)=>{
   const m=manufactures.get(room)
   if(!m||!staffedRooms.has(room)||nextManufacturingEvent(m.state)===null)return 0
   const batches=m.pendingSwitch?1:Math.max(0,Math.floor((m.state.capacityWeight-m.state.storedWeight+EPS)/m.state.formula.storageWeight))
   const baseMinutes=batches?m.state.remainingBaseMinutes+(batches-1)*m.state.formula.baseMinutes:0
   return Math.min(Math.floor(drones.stock+EPS),Math.ceil(Math.max(0,baseMinutes-EPS)/3))
  }
  const nativeSpendManufacturingDrones=(room:string,count:number)=>{
   const m=manufactures.get(room)
   if(!m)throw new Error('Native manufacture facility is unavailable: '+room)
   if(!Number.isInteger(count)||count<0||count>nativeManufactureDroneMaximum(room))throw new Error('Native manufacture drone selection exceeds available work')
   if(count===0)return
   const spent=spendDrones(drones,count)
   drones=spent.state
   transact({drone:-count},'native-manufacture-drone')
   let work=spent.baseMinutes
   while(work>EPS){
    fund(m)
    const progress=advanceManufacture(m,work);work=progress.unusedBaseMinutes
    fund(m)
    if(!progress.consumedBaseMinutes||nextManufacturingEvent(m.state)===null)break
   }
   if(work>EPS)record('unused-drone-base-minutes',{roomId:room,amount:work})
   record('native-manufacture-drone',{roomId:room,amount:count})
  }
  const nativeRemainingSeconds=(room:string,frame:ProductionFrame)=>{
   const trade=trades.get(room)
   if(!trade)throw new Error('Native trade facility is unavailable: '+room)
   const active=trade.active
   if(!active)return 0
   const efficiency=active.base.efficiencyAffected?frame.evaluations[room]!.efficiencyPercent/100:1
   if(efficiency<=0)throw new Error('Native trade timer is unavailable: '+room)
   return Math.max(0,active.remainingBaseMinutes/efficiency*60)
  }
  const nativeSpendTradeDrones=(room:string,count:number,frame:ProductionFrame)=>{
   const trade=trades.get(room)
   if(!trade?.active||!staffedRooms.has(room))throw new Error('Native drone request requires a staffed trade order: '+room)
   if(trade.active.base.mode==='pepe')throw new Error('Pepe drone interaction is unverified')
   if(trade.product==='orundum'||trade.active.base.mode==='orundum')throw new Error('Orundum trade orders cannot receive drone acceleration')
   const spent=spendDrones(drones,count)
   drones=spent.state
   transact({drone:-count},'native-trade-drone')
   trade.active=advanceOrder(trade.active,{elapsedMinutes:0,efficiency:1,droneBaseMinutes:spent.baseMinutes}).order
   record('native-trade-drone',{roomId:room,amount:count})
   finish(frame);openWork(frame)
  }
  const nativeTradeDroneAvailable=(room:string)=>{
   const trade=trades.get(room)
   return staffedRooms.has(room)&&!!trade?.active&&trade.product!=='orundum'&&trade.active.base.mode!=='orundum'&&trade.active.base.mode!=='pepe'
  }
  const nativeAcceptOrder=(room:string,frame:ProductionFrame)=>{finish(frame);const trade=trades.get(room);if(!trade)throw new Error('Native trade facility is unavailable: '+room);const before=trade.collectedOrders;collect(room,true,false,1);openWork(frame);return trade.collectedOrders>before}
  return {settle,finalize,nextStep,advance,report,actualProducts,productVersion:()=>productVersion,
   nativePendingRecycleItems:()=>recycle?.report().pendingItems??0,
   nativeCollectRecycleItems:()=>{const collected=recycle?.collect()??0;if(collected)record('recycle-collected',{roomId:'recycle',amount:collected})},
   nativeHasTrade:(room:string)=>trades.has(room),nativeHasManufacture:(room:string)=>manufactures.has(room),nativeManufactureDroneMaximum,nativeSpendManufacturingDrones,
   nativePendingTradeOrders:(room?:string)=>[...trades.values()].filter(t=>room===undefined||t.roomId===room).reduce((n,t)=>n+t.pending.length,0),
   nativePendingManufacturingItems:()=>[...manufactures.values()].reduce((n,m)=>n+m.state.pendingItems,0),
   nativeCollectTradeOrders:(frame:ProductionFrame)=>{finish(frame);collect(undefined,true,false);openWork(frame)},
   nativeCollectManufacturingItems:(frame:ProductionFrame)=>{finish(frame);collect(undefined,false,true);openWork(frame)},
   nativeRemainingSeconds,nativeTradeDroneAvailable,nativeTradeRequiredDrones:(room:string)=>{const active=trades.get(room)?.active;return active&&nativeTradeDroneAvailable(room)?Math.ceil(Math.max(0,active.remainingBaseMinutes-EPS)/3):0},nativeSpendTradeDrones,nativeAcceptOrder,nativeDroneCount:()=>Math.floor(drones.stock+EPS)}

}
