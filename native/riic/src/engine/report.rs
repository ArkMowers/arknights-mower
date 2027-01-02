//! The score path omits interval and view allocation but resolves the same
//! scheduled work, random streams and resources as a full report.
use super::{Detail, Simulation};
use crate::{model::*, plan::Plan};
use serde_json::{Value, json};
use std::sync::LazyLock;

static SOURCE: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../../../ui/src/riic/vendor/source.json"))
        .expect("bundled RIIC source metadata")
});

impl Simulation {
    /// Consume the recorded ledger once. Run a fresh sample for a second report.
    pub fn result(&mut self) -> Result<Value, String> {
        Ok(self.recorded()?.into_value())
    }
    pub fn recorded(&mut self) -> Result<crate::Recorded, String> {
        let p = &self.plan;
        if !self.production.success() {
            return Ok(crate::Recorded {
                metadata: self.incomplete(None),
                ..Default::default()
            });
        }
        let mut summary = self.production.checked_summary(self.observed)?;
        let observations = self.observations.result(self.observed, p.theoretical);
        summary["clueCount"] = observations["clueCount"].clone();
        summary["recruitmentCount"] = observations["recruitmentCount"].clone();
        self.production.apply_sanity(&mut summary, self.observed)?;
        let diagnostics = self.report_diagnostics(None);
        let mut result = json!({"success":true,"summary":summary,"observedHours":self.observed,
            "dormRecovery":observations["dormRecovery"],"diagnostics":worker_diagnostics(p,&diagnostics)});
        if self.detail == Detail::Score {
            result["steps"] = self.steps.into();
            result["shifts"] = self.record.event_count.into();
            result["productionEvents"] = self.production.event_count.into();
            return Ok(crate::Recorded {
                metadata: result,
                ..Default::default()
            });
        }
        let assumptions = assumptions(p);
        let mut report = json!({"schemaVersion":1,"engine":"mower-morale-v1","success":true,
            "observedHours":self.observed,"elapsedHours":self.physical.time,
            "assumptions":assumptions,"diagnostics":diagnostics});
        report["inputs"] = crate::inputs::report(p);
        report["operators"] = self.record.operators(&self.physical, p, self.observed);
        report["rooms"] = self.record.rooms(p, self.observed);
        report["events"] = Value::Array(std::mem::take(&mut self.record.events));
        report["shiftDeferrals"] = Value::Array(std::mem::take(&mut self.record.deferrals));
        report["compactSegments"] = self.record.take_legend(&self.physical, &p.game);
        result["orderDistribution"] = self.production.order_distribution(self.observed);
        result["initialConditions"] = json!({"fiammettaMorale":16});
        result["clueExchangeMode"] = "always-on".into();
        result["rooms"]=report["rooms"].as_array().unwrap().iter()
            .map(|r|json!({"roomId":r["roomId"],"averageEfficiencyPercent":r["averageEfficiencyPercent"],"occupiedHours":r["occupiedHours"]})).collect();
        let (production, log) = self.production.take_compact_report();
        let model = &production["assumptions"];
        let mut provenance = json!({
            "timingModel":model["timingModel"],
            "calculatorBaseRevision":SOURCE["revision"],
            "calculatorSyncRevision":SOURCE["schedulingSync"]["calculatorRevision"],
            "mowerBaseReference":SOURCE["mowerReference"],
            "mowerCheckedRevision":SOURCE["mowerCheckedRevision"],
            "moodControlStrategyVersion":assumptions["moodControlStrategyVersion"],
            "predictiveMoodControl":assumptions["predictiveMoodControl"],
            "ordinaryRecallHorizon":"ordinary-return-v1"
        });
        if let Some(drone) = model.get("droneAllocationModel") {
            provenance["droneAllocationModel"] = drone.clone()
        }
        result["modelProvenance"] = provenance;
        result["resources"] = production["sample"].clone();
        result["inventoryMode"] = model["inventoryMode"].clone();
        result["goldInventory"] = json!({"initial":production["ledger"]["initial"]["gold"],
            "sampleOpening":production["sample"]["opening"]["gold"],"closing":production["sample"]["closing"]["gold"]});
        report["production"] = production;
        result["assumptions"] = assumptions;
        result["simulationReport"] = report;
        let columns = std::mem::take(&mut self.record.columns);
        let timeline = crate::display::build_recorded(&mut result, p, &columns, &log)?;
        Ok(crate::Recorded {
            metadata: result,
            columns,
            production: log,
            timeline,
        })
    }
    pub fn incomplete(&self, problem: Option<&str>) -> Value {
        // A failed observation aborts the bridge before it returns a
        // simulation report. Only workspace diagnostics are available.
        if self.observation_failed
            && let Some(error) = problem
        {
            return json!({
                "success":false,
                "error":error,
                "diagnostics":worker_diagnostics(&self.plan, &Diagnostics::default())
            });
        }
        let (label, elapsed, end) = if self.physical.time < self.plan.warmup {
            ("预热", self.physical.time, self.plan.warmup)
        } else {
            ("统计", self.observed, self.plan.sample)
        };
        let diagnostics = self.report_diagnostics(problem);
        let reason = if let Some(problem) = problem {
            display_reason(self, problem)
        } else {
            "未取得完整的生产报告，请查看演算日志。".to_owned()
        };
        let error = format!(
            "演算未完成：{label}已算 {} / {} 小时。{reason}",
            progress(elapsed),
            progress(end)
        );
        json!({"success":false,"error":error,"diagnostics":worker_diagnostics(&self.plan,&diagnostics)})
    }
    fn report_diagnostics(&self, problem: Option<&str>) -> Diagnostics {
        let mut d = Diagnostics::default();
        if !self.production.settings().potential {
            d.add("FINITE_INVENTORY_MODEL","使用预设初始库存；从预热开始连续扣料、收取和交付，采样时不重置。日均外源材料按时间补入且不计收益；是否允许材料负余额由本次亏空设置决定。回收站随机材料未计入物品库存。")
        }
        d.add(
            "MOWER_SCHEDULING_MODEL",
            "使用 Mower alpha 排班模型（80c97ee60 增量适配）：副表收敛、共享绑组与宿舍隔离",
        );
        d.add("TIME_INTEGRATION_MODEL","使用整小时暖机，最大步长 0.25 h；复制取整等非线性效率采用区间中点数值积分，可缩小步长检查敏感性");
        d.add("DORM_FREE_FILL_MODEL","真实待恢复干员优先使用 Free 床位，剩余空位使用无基建技能的填充干员；填充干员只占床位和人数，不参与工作替班、恢复计时或回班任务，理想跑单干员不作普通填床。");
        d.add("SINGLE_RECOVERY_TARGET_ASSUMPTION","单回始终排除自身和菲亚梅塔；单回技能持有者仅在唯一待恢复候选时合格，不主动锁单回；后续入住可使其资格失效，确认或显式指定不能绕过资格。普通有效目标保持至回满、离宿或宿管变化，重选按最低心情，同心情按槽位顺序");
        if self.plan.theoretical {
            d.add("THEORETICAL_EVENT_MODEL","理论期望模式按换班、心情、技能、生产和材料事件推进；安排即时完成，产物及时收取，无人机按生成能力分配，不模拟库存和用机等待，不模拟读房和页面等待。")
        } else {
            d.add("MOWER_IO_CLOCK_MODEL","Mower 每房返回 0.5 秒及无临近任务时的通知检查 1 秒已纳入时间线；识别与其他点击耗时按 0 处理。已完成 run 后仍有同刻任务时，外层单调时钟推进 1 微秒；该适配步长不改任务时刻。")
        }
        d.add("MOWER_CONTINUOUS_MOOD_MODEL","本地心情及读取值使用连续数值，未复现游戏心情条像素与识别误差。关闭菲亚梅塔防呆时，接近满心情的微小缺额可能产生密集充能；模拟保留该策略，不添加额外冷却。");
        let auxiliary = |item: &Diagnostic| {
            item.code == "PASSIVE_AUXILIARY_OCCUPANCY" || item.code == "UNQUANTIFIED_EFFICIENCY"
        };
        for item in self.diagnostics.0.iter().filter(|s| !auxiliary(s)) {
            d.add(item.code, &item.message)
        }
        self.production
            .append_diagnostics(&mut d, &self.plan.initial.primary);
        if !self.plan.theoretical {
            d.add(
                "MOWER_CLUE_OBSERVATION_MODEL",
                "线索交流固定关闭，Party Time 为空，不执行线索待办及交流任务。",
            );
            d.add("MOWER_ORDER_OBSERVATION_MODEL","理想跑单在新单开始时锁定佩佩/可露希尔模式，在普通订单完成时转换但书/龙舌兰收益；保留 Mower 订单读取、任务排序与唤醒，不执行临时换人；常规换班、收取及无人机任务仍按 Mower 时间线执行。");
        }
        for item in self.diagnostics.0.iter().filter(|s| auxiliary(s)) {
            d.add(item.code, &item.message)
        }
        // The clock fails before the final queue scan, followed by scheduler
        // messages and deferrals. This order is visible in the worker's limit.
        if let Some(problem) = problem {
            let code = if problem.starts_with("达到 ") {
                "SIMULATION_EVENT_LIMIT"
            } else if problem.starts_with("同刻调度") {
                "SIMULATION_SAME_TIME_ACTION"
            } else if problem.starts_with("无法确定下一个") {
                "SIMULATION_STALLED"
            } else {
                "BACKUP_EXECUTION_FAILED"
            };
            d.add(code, problem);
        }
        for resource in [true, false] {
            for t in &self.queue {
                let Some(f) = &t.failure else { continue };
                if resource != (t.dependency_wait || f.resource) {
                    continue;
                }
                let rooms = t
                    .plan
                    .rows()
                    .map(|(r, _)| ROOM_IDS[r])
                    .collect::<Vec<_>>()
                    .join("、");
                let (code, prefix) = if resource {
                    (
                        "MOWER_PENDING_RESOURCE_WAIT",
                        "统计结束仍有等待替班、床位或心情恢复的",
                    )
                } else {
                    ("MOWER_PENDING_TASK_FAILURE", "统计结束仍有未恢复的")
                };
                d.add(
                    code,
                    format!(
                        "{prefix}{}任务（{rooms}）：{}；保留原任务和时间，收益按实际在岗情况计算",
                        t.kind.display(),
                        f.reason
                    ),
                );
            }
        }
        for item in &self.messages.0 {
            d.add(item.code, &item.message)
        }
        for (key, episodes) in &self.record.blocked {
            let message = format!(
                "{}: insufficient available candidates or beds; original occupants retained",
                key.label(&self.plan)
            );
            // The reference resolves a message against the final schedule.
            // A historical recovery alone cannot identify a removed position.
            if problem.is_none()
                && self.physical.time >= self.total
                && !episodes.is_empty()
                && key.members(&self.data).next().is_some()
                && episodes
                    .iter()
                    .all(|&i| self.record.deferrals[i].get("resolvedAt").is_some())
            {
                d.add(
                    "SHIFT_DEFERRED_RECOVERED",
                    format!(
                        "{message}; {} 次延后均已由后续完整分组下班事件确认恢复",
                        episodes.len()
                    ),
                );
            } else {
                d.add("group-blocked", message)
            }
        }
        d
    }
}

fn progress(value: f64) -> String {
    let s = format!("{value:.1}");
    let n = s.strip_suffix(".0").unwrap_or(&s);
    let digits = n.split('.').next().unwrap().len();
    if digits > 3 {
        format!("{},{}", &n[..digits - 3], &n[digits - 3..])
    } else {
        n.to_owned()
    }
}

fn display_reason(sim: &Simulation, problem: &str) -> String {
    if problem.starts_with("达到 ") {
        let limit = progress(sim.plan.max_steps as f64);
        return format!(
            "已达到本次演算的计算次数上限（{limit} 次），尚未算完。可缩短统计天数后重试；这条记录不能确定演算变慢的原因。"
        );
    }
    let mut text = problem.to_owned();
    for &op in &sim.physical.tracked {
        let id = sim.plan.game.id(op);
        if id.starts_with("char_") || id.starts_with("mower-dorm-filler:") {
            text = text.replace(id, sim.plan.game.name(op));
        }
    }
    for (r, id) in ROOM_IDS.iter().enumerate() {
        if text.contains(id) {
            text = text.replace(id, &crate::display::facility_label(r, Kind::Empty));
        }
    }
    text
}
fn worker_diagnostics(plan: &Plan, diagnostics: &Diagnostics) -> Value {
    plan.issues.iter().cloned().chain(diagnostics.0.iter().map(|s|{
        let message=match s.code{
            "MOWER_CLUE_OBSERVATION_MODEL"=>"线索产量按交流固定开启计算；调度侧 Party Time 仍为空，不执行线索待办及交流任务。".to_owned(),
            "FINITE_INVENTORY_MODEL" if plan.settings["allowMaterialDebt"]==true=>format!("{} 本次允许原材料亏空，负数表示材料缺口；外源补入不计收益。",s.message),
            _=>s.message.clone(),
        };
        json!({"code":s.code,"message":message})
    })).take(200).collect()
}
fn assumptions(plan: &Plan) -> Value {
    json!({"dormFreeFillModel":"neutral-filler-v1","moodControlStrategyVersion":"ordinary-threshold-v1",
        "predictiveMoodControl":plan.advanced.test_mood_calculation,"schedulingModel":"mower-alpha",
        "sampleHours":plan.sample,"warmupHours":plan.warmup,"maxStepHours":0.25,"warmupModel":"hourly",
        "restingThreshold":plan.advanced.resting_threshold,"operationDurationHours":0,
        "dormAtmosphere":"各宿舍默认等级上限；可逐室覆盖",
        "singleRecoveryTarget":"先检查单回资格；禁止自身和菲亚梅塔，单回技能持有者仅在唯一待恢复候选时合格；有效普通目标保持至失效，重选按最低心情和槽位顺序"})
}

#[cfg(test)]
#[test]
fn event_limit_explains_the_cutoff_without_publishing_a_score() {
    let plan = std::sync::Arc::new(crate::plan::tests::fixture("shared-working-swap").unwrap());
    let sim = Simulation::new(plan, Detail::Score).unwrap();
    let reason = format!("达到 {} 个积分区间，结果未完成", sim.plan.max_steps);
    let result = sim.incomplete(Some(&reason));
    assert_eq!(result["success"], false);
    assert!(result.get("summary").is_none());
    assert!(
        result["error"]
            .as_str()
            .unwrap()
            .contains("计算次数上限（200,000 次）")
    );
    assert!(
        result["diagnostics"]
            .as_array()
            .unwrap()
            .iter()
            .any(|entry| entry["code"] == "SIMULATION_EVENT_LIMIT" && entry["message"] == reason)
    );
}

#[cfg(test)]
#[test]
fn failures_precede_scheduler_messages_even_when_the_worker_truncates_the_list() {
    let plan = std::sync::Arc::new(crate::plan::tests::fixture("shared-working-swap").unwrap());
    let mut sim = Simulation::new(plan, Detail::Score).unwrap();
    for i in 0..220 {
        sim.messages
            .add("mower-backup-deferred", format!("床位 {i}"));
    }
    let failure = sim.incomplete(Some("Mower source task chain did not converge"));
    let d = failure["diagnostics"].as_array().unwrap();
    assert_eq!(d.len(), 200);
    let first = d
        .iter()
        .position(|x| x["code"] == "mower-backup-deferred")
        .unwrap();
    assert_eq!(d[first - 1]["code"], "BACKUP_EXECUTION_FAILED");
    assert_eq!(d[first]["message"], "床位 0");
}

#[cfg(test)]
#[test]
fn recovered_deferrals_must_still_identify_a_position_in_the_final_plan() {
    use super::record::DeferralKey;
    use crate::conditions::Selection;

    let plan = crate::Engine::load_game_data(&[])
        .unwrap()
        .compile(
            json!({
                "plan1":{
                    "room_3_3":{"name":"发电站","plans":[]},
                    "meeting":{"plans":[{"agent":"芬","replacement":["香草"]}]},
                    "dormitory_1":{"plans":[{"agent":"Free"}]}
                },
                "backup_plans":[{"name":"grouped","trigger":"True","plan":{
                    "meeting":{"plans":[{"agent":"芬","group":"a","replacement":["香草"]}]}
                }}]
            }),
            json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,
                "expectationMode":true,"weightMode":"custom","inventorySource":"manual"}),
        )
        .unwrap();
    let mut sim = Simulation::new(plan, Detail::Full).unwrap();
    let home = slot(MEETING, 0);
    let primary = sim.data.rules.primary[home];
    for _ in 0..2 {
        sim.record.deferred.push(DeferralKey::Slot(home));
        sim.record.flush_blocked(&sim.physical, &sim.data);
    }
    assert_eq!(sim.record.deferrals.len(), 1);
    sim.physical.time = sim.total;
    sim.record.event(
        &sim.physical,
        &sim.plan,
        "shift-off",
        &[primary],
        Value::Null,
    );
    let code = |sim: &Simulation| sim.report_diagnostics(None).0.last().unwrap().code;
    assert_eq!(code(&sim), "SHIFT_DEFERRED_RECOVERED");
    let original = sim.record.deferrals.clone();
    sim.data
        .change_rules(Selection {
            plans: 1,
            groups: 1,
        })
        .unwrap();
    assert_eq!(code(&sim), "group-blocked");
    assert_eq!(sim.record.deferrals, original);
    sim.data.change_rules(Selection::default()).unwrap();
    assert_eq!(code(&sim), "SHIFT_DEFERRED_RECOVERED");
}
