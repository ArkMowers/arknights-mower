use super::*;

fn completed(a: Amounts) -> Value {
    json!({"exp":a[Exp],"gold":a[Gold],"fragments":a[Fragment],"orderLmd":a[Lmd]})
}

impl Production {
    // Keep these messages aligned with the pinned productionTimeline diagnostics.
    pub(super) fn describe_model(&mut self, plan: &Value) {
        let settings = &plan["advanced_settings"];
        let d = &mut self.diagnostics;
        if self.config.switching.enabled {
            d.add("PRODUCT_SWITCH_SIMULATION_MODEL", if self.theoretical {
                "理论切产物按当前份基础工作量及配置用量和损耗推进，不等待无人机库存；旧配方有效工作和材料成本先预留，后续生成能力优先结算，不重复分配给普通目标。收入与成本按能力生成阶段归属，期末未结算份额不计收益。"
            } else {
                "切产物按当前份基础工作量、共享无人机库存及配置的损耗和等待规则推进；旧产物先收取，已有贸易订单保留。确认缓冲按暂停开工建模，未模拟设备识别、页面操作及换班前批量切换的驻场等待。"
            });
            if settings["product_switching"]["direct_when_drones_insufficient"] == true {
                d.add("PRODUCT_SWITCH_CANCEL_COST_MODEL", "直接取消当前制造份时不计完成产物，保留已发生的开工扣料；游戏取消时的材料返还规则未实测。");
            }
        }
        if self.config.potential {
            d.add("POTENTIAL_OUTPUT_MODEL", if self.theoretical {
                "理论期望按工作量累计产出；潜在模式忽略材料不足，库存记录仅供调度和观察，不代表实际到账。"
            } else {
                "直观产出模式：忽略材料库存不足，设施容量与收取按 Mower 排班执行，完成即计产出；账本为测算辅助，不代表实际到账。无人机仍按所选策略及实际生成量使用。"
            });
        }
        d.add(
            "MANUFACTURING_RECIPES_UNLOCKED",
            "制造配方默认已解锁，不根据当前制造站等级推断历史解锁状态。",
        );
        if self.theoretical {
            d.add("EXPECTED_ORDER_MODEL", concat!(
                "理论期望模式：按有效工作时间累计制造、订单、材料成本和回收的小数产出；订单按原始概率逐档应用特殊效果。",
                "无人机仅按采样期生成能力及当前生效目标分段计算，不模拟库存、容量、阈值和用机等待；切产物预留份额优先结算，未结算部分不计收益。",
                "调度、缺料、容量和库存阈值耦合下为连续平均模型的近似期望。",
            ));
        }
        d.add("IDEAL_RUN_ORDER_ASSUMPTIONS", if self.theoretical {
            "理论模式保留理想跑单的订单效果，不安排临时换人或原生读单唤醒，不消耗跑单干员心情和额外无人机。"
        } else {
            "理想跑单按已解锁的佩佩/可露希尔候选决定新单模式，在普通订单完成时应用但书或龙舌兰的跑单效果；保留 Mower 任务读取、排序与唤醒，不临时换人、不等待、不消耗跑单干员心情或无人机。常规排班和无人机目标策略仍执行。"
        });
        if self.theoretical {
            d.add("DRONE_ALLOCATION_POLICY", "理论模式按生成能力连续分配至当前生效目标；目标变更后按新房间和产物计算，切产物份额先结算，无法使用的能力不产生收益。不模拟无人机库存与使用阈值。");
        } else {
            let interval = settings["drone_interval"].as_f64().unwrap_or(3.0);
            let limit = settings["drone_count_limit"].as_f64().unwrap_or(100.0);
            d.add("DRONE_ALLOCATION_POLICY",format!("无人机由 Mower 的任务阶段使用：每 {interval} 小时待办检查；普通制造站保留 {limit} 架，贸易站按当前订单及跑单规则加速；产物切换沿用专用规则，不额外消耗跑单无人机。"));
        }
    }
    /// The initial roster includes dorm keepers. A backup candidate alone
    /// cannot activate the acquisition warmup explanation.
    pub fn append_diagnostics(&self, out: &mut Diagnostics, primary: &[Op; SLOTS]) {
        if primary
            .iter()
            .any(|&id| self.skills.get(id).is_some_and(|s| s.quality > 0))
        {
            out.add("TRADE_QUALITY_WARMUP_MODEL", "裁缝类订单概率采用满整小时等幅递增近似：α／β分别在原工位连续工作 3／5 小时达到峰值；移动工位或离岗后重新计时。理想跑单按换人后仍在岗的裁缝计算普通赤金订单概率。同站仍有多名裁缝生效时停止演算。中间暖机曲线未经实测核验。");
        }
        for item in &self.diagnostics.0 {
            out.add(item.code, &item.message);
        }
    }

    /// Daily gold and fragment costs of orders credited to the sample.
    /// Physical payments may include warmup orders collected after sampling began.
    pub fn order_consumption(&self, hours: f64) -> (f64, f64) {
        let days = hours / 24.0;
        if self.theoretical {
            (
                self.expected.costs[Gold] / days,
                self.expected.costs[Fragment] / days,
            )
        } else {
            (self.order_gold / days, self.order_fragments / days)
        }
    }

    pub fn order_distribution(&self, _observed_hours: f64) -> Value {
        self.distribution.json(self.theoretical)
    }

    fn expected_report(&self) -> Value {
        let x = &self.expected;
        let mut out = completed(x.output);
        out["orundum"] = x.output[Orundum].into();
        out["virtualGold"] = x.premium.into();
        json!({"output":out,"costs":x.costs,"orders":self.distribution.json(true),
            "droneGenerated":x.generated,"droneAllocated":x.allocated,"recycleCount":x.recycle,
            "droneUnallocated":x.unallocated,"droneLost":x.lost,"droneSwitchAllocated":x.switched,
            "pendingSwitchDrones":x.reserved.iter().fold(0., |total,s| total+s.remaining)})
    }
    /// Export a snapshot while retaining the event history for later observations.
    pub fn report(&self) -> Value {
        let mut report = self.report_totals();
        self.log.expand(&mut report);
        report
    }

    /// Transfer the history without building the JSON arrays in memory.
    pub fn take_compact_report(&mut self) -> (Value, ProductionLog) {
        (self.report_totals(), std::mem::take(&mut self.log))
    }

    /// Scores, balances and counts remain available after final export.
    pub fn take_report(&mut self) -> Value {
        let (mut report, log) = self.take_compact_report();
        log.attach(&mut report);
        report
    }

    fn report_totals(&self) -> Value {
        let (p, o, d, c) = (&self.physical, &self.opening, &self.drones, &self.config);
        let mut assumptions = json!({
            "expectationMode":self.theoretical,"timingModel":if self.theoretical{"theoretical-events-v1"}else{"native-io-v1"},
            "outputMode":if c.potential{"potential"}else{"settled"},"inventoryMode":if c.potential{"unlimited"}else{"finite"},
            "allowGoldDebt":c.gold_debt,"allowMaterialDebt":c.debt,"dailyExternalResources":c.daily,
            "runOrderMode":"ideal","droneTarget":c.drone_target,"droneReserve":0,"collectionIntervalHours":0,
            "orderSnapshotPolicy":"acquisition-start-v1: base distribution and Pepe/Closure workload at start; U-Official/Proviso/Tequila conversion at completion; payment at collection; simultaneous facilities use schedule order"
        });
        if self.theoretical {
            assumptions["droneAllocationModel"] = "generated-capacity-v1".into();
        }
        if let Some(seed) = c.seed {
            assumptions["seed"] = seed.into();
        }
        if c.drone_room != NONE {
            assumptions["droneRoomId"] = ROOM_IDS[c.drone_room].into();
        }
        let manufacturing=self.manufactures.iter().map(|&r|{
            let m=self.machine[r];
            json!({"roomId":ROOM_IDS[r],"product":Formula::of(self.products[r]).name(),
                "completedItems":m.lifetime,"sampleCompletedItems":m.lifetime-m.opening,"pendingItems":m.pending,
                "remainingBaseMinutes":m.left,"blockedHours":m.blocked,"blockedMaterialHours":m.unfunded})
        }).collect::<Vec<_>>();
        let trading=self.trades.iter().map(|&r|{
            let t=&self.trade[r];
            json!({"roomId":ROOM_IDS[r],"completedOrders":t.completed,"collectedOrders":t.collected,
                "pendingOrders":t.pending.iter().map(|a|a.view(r)).collect::<Vec<_>>(),
                "remainingBaseMinutes":t.active.map(|a|a.left),"blockedHours":t.blocked})
        }).collect::<Vec<_>>();
        let mut report = json!({
            "success":self.valid,
            "ledger":{"initial":c.initial,"balances":p.balances,"inflows":p.inflows,"outflows":p.outflows,
                "entries":[],"appliedReasons":[]},
            "sample":{"external":p.external.difference(&o.external),"completed":completed(p.completed.difference(&o.completed)),
                "warmupReceipts":self.carried,"opening":o.balances,"closing":p.balances,
                "inflows":p.inflows.difference(&o.inflows),"outflows":p.outflows.difference(&o.outflows),"net":p.balances.difference(&o.balances)},
            "materialsConsumed":self.materials,"drones":{"capacity":DRONE_CAPACITY,"initial":0,"stock":d.stock,
                "generated":d.generated,"overflow":d.overflow,"consumed":d.consumed},
            "events":[],"assumptions":assumptions,"manufacturing":manufacturing,"trading":trading
        });
        let q = &self.recycle;
        if q.capacity > 0 {
            report["recycle"] = json!({"roomId":"recycle","capacity":q.capacity,"completedItems":q.completed,
                "sampleCompletedItems":q.completed-q.opening,"collectedItems":q.completed-q.pending,
                "pendingItems":q.pending,"remainingBaseHours":q.left,"blockedHours":q.blocked});
        }
        if self.theoretical {
            report["expected"] = self.expected_report();
        } else {
            let b = &self.opening_drones;
            report["sampleDrones"] = json!({"opening":b.stock,"closing":d.stock,"generated":d.generated-b.generated,
                "consumed":d.consumed-b.consumed,"overflow":d.overflow-b.overflow});
        }
        report
    }

    fn output(&self) -> (Amounts, f64) {
        if self.theoretical {
            return (self.expected.output, self.expected.premium);
        }
        if self.config.potential {
            let mut a = self.physical.completed.difference(&self.opening.completed);
            a[Orundum] = self.order_orundum;
            return (a, self.virtual_gold);
        }
        let incoming = self.physical.inflows.difference(&self.opening.inflows);
        let external = self.physical.external.difference(&self.opening.external);
        let mut a = Amounts::default();
        for k in [Gold, Lmd, Exp, Fragment, Orundum] {
            let amount = if external[k] > 0.0 && !self.receipts_at_opening[k as usize] {
                self.receipts[k] - self.carried[k]
            } else {
                incoming[k] - self.carried[k] - external[k]
            };
            a[k] = amount.max(0.0);
        }
        (a, self.virtual_gold)
    }
    /// Finite user weights can still overflow when multiplied by daily output.
    /// Reject such a score before the worker publishes a JSON null as a result.
    pub fn checked_summary(&self, hours: f64) -> Result<Value, String> {
        if !hours.is_finite() || hours <= 0.0 {
            return Err("无效的完成产出或采样时长".into());
        }
        let value = self.summary(hours);
        if !value["totalScore82"].is_number() {
            return Err("加权产出超出有效数值范围".into());
        }
        Ok(value)
    }

    pub fn summary(&self, hours: f64) -> Value {
        let (a, premium) = self.output();
        let days = hours / 24.0;
        let factor = 24.0 / hours;
        let [we, wg, wo, wf, wu] = self.config.weights;
        let exp = a[Exp] * 24.0 / hours;
        let gold_value = a[Gold] * 500.0 * 24.0 / hours;
        let order_value = a[Lmd] * 24.0 / hours;
        let weighted_exp = we * exp;
        let weighted_gold = wg * (gold_value + premium * 500.0 * factor);
        let weighted_orders = wo * order_value;
        let weighted_fragments = wf * a[Fragment] * factor;
        let weighted_orundum = wu * a[Orundum] * factor;
        let total =
            weighted_exp + weighted_gold + weighted_orders + weighted_fragments + weighted_orundum;
        let score = json!({"exp":exp,"goldValue":gold_value,"orderValue":order_value,"weightedExp":weighted_exp,
            "weightedGold":weighted_gold,"weightedOrders":weighted_orders,"weightedFragments":weighted_fragments,
            "weightedOrundum":weighted_orundum,"total":total});
        let costs = if self.theoretical {
            self.expected.costs
        } else if self.config.potential {
            let mut c = self.potential_costs;
            c[Gold] = self.order_gold;
            c
        } else {
            self.physical.outflows.difference(&self.opening.outflows)
        };
        let gold = a[Gold] / days;
        let net_gold = gold - costs[Gold] / days;
        let extra = premium / days;
        let reward = a[Lmd] / days;
        let net_lmd = if self.theoretical || self.config.potential {
            reward - costs[Lmd] / days
        } else {
            let net = self.physical.balances[Lmd] - self.opening.balances[Lmd];
            (net - (self.physical.external[Lmd] - self.opening.external[Lmd])) / days
        };
        let recycle = if self.theoretical {
            self.expected.recycle
        } else {
            (self.recycle.completed - self.recycle.opening) as f64
        };
        json!({
            "exp":a[Exp]/days,"goldCount":gold,"goldValue":gold*500.0,"virtualGoldCount":extra,"virtualGoldValue":extra*500.0,
            "orderLmd":reward,"fragments":a[Fragment]/days,"orundum":a[Orundum]/days,
            "goldConsumed":costs[Gold]/days,"fragmentsConsumed":costs[Fragment]/days,
            "netGoldCount":net_gold,"netGoldValue":net_gold*500.0,"totalScore82":total,"scoreBreakdown":score,
            "totalEquivalentLmd":reward+a[Exp]/days+(net_gold+extra)*500.0,
            "netLmd":net_lmd,"lmdConsumed":costs[Lmd]/days,"orirockConsumed":costs[Orirock]/days,
            "deviceConsumed":costs[Device]/days,"recycleCount":recycle/days
        })
    }
}
