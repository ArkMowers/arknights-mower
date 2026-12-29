//! Value daily sample quantities with the frozen unit prices from the income dialog.
use super::{MEETING, Production};
use serde_json::{Value, json};

const ITEMS: [(&str, &str, &str); 11] = [
    ("exp", "经验", "经验值"),
    ("gold", "赤金净产出", "个"),
    ("lmd", "龙门币净产出", "龙门币"),
    ("fragment", "源石碎片净产出", "个"),
    ("orundum", "合成玉", "个"),
    ("orirock", "固源岩消耗", "个"),
    ("device", "装置消耗", "个"),
    ("recycle", "回收站产出", "次"),
    ("recruitment", "公招刷新", "次"),
    ("clue", "线索搜集与赠送", "个"),
    ("exchange", "连续线索交流", "天"),
];

const LMD: usize = 2;
const FRAGMENT: usize = 3;
const ORUNDUM: usize = 4;
const ORIROCK: usize = 5;
const DEVICE: usize = 6;

#[derive(Clone)]
pub(super) struct Valuation {
    prices: [Option<f64>; ITEMS.len()],
    credit_limit: f64,
}

impl Valuation {
    pub fn parse(value: &Value) -> Result<Self, String> {
        let units = &value["unitValues"];
        if value["version"].as_f64() != Some(1.0) || !units.is_object() {
            return Err("理智算法的材料价值尚未读取，请重新读取 Mower 设置".into());
        }
        let mut prices = [None; ITEMS.len()];
        for (i, (key, _, _)) in ITEMS.iter().enumerate() {
            prices[i] = match units.get(key) {
                Some(Value::Null) => None,
                v => Some(
                    v.and_then(Value::as_f64)
                        .filter(|x| x.is_finite() && (*key == "recruitment" || *x >= 0.0))
                        .ok_or(
                            "理智算法的估值必须是有限数值，材料单价不可为负；未估值项目请留空",
                        )?,
                ),
            };
        }
        let credit_limit = match value.get("creditDailyLimit") {
            Some(Value::Null) => f64::INFINITY,
            limit => limit
                .and_then(Value::as_f64)
                .filter(|x| x.is_finite() && *x >= 0.0)
                .ok_or("每日有效信用额度必须是有限的非负数，或留空不设上限")?,
        };
        Ok(Self {
            prices,
            credit_limit,
        })
    }

    fn sum(&self, entries: &[(f64, usize)]) -> (f64, bool) {
        let mut value = 0.0;
        let mut partial = false;
        for &(amount, i) in entries {
            partial |= amount.abs() > 1e-9 && self.prices[i].is_none();
            value += amount * self.prices[i].unwrap_or(0.0);
        }
        (value, partial)
    }

    /// The chain is a breakdown of amounts already in the score. A balanced
    /// fragment flow cancels even if the individual stage price is unknown.
    fn chain(
        &self,
        manufactured: f64,
        consumed: f64,
        lmd_cost: f64,
        input: &[f64; ITEMS.len()],
    ) -> Value {
        let costs = [(input[ORIROCK], ORIROCK), (input[DEVICE], DEVICE)];
        let manufacturing = [
            (manufactured, FRAGMENT),
            (-lmd_cost, LMD),
            costs[0],
            costs[1],
        ];
        let trading = [(input[ORUNDUM], ORUNDUM), (-consumed, FRAGMENT)];
        if manufacturing.iter().chain(&trading).all(|(n, _)| *n == 0.0) {
            return Value::Null;
        }
        let (factory, missing_factory) = self.sum(&manufacturing);
        let (orders, missing_orders) = self.sum(&trading);
        let net = manufactured - consumed;
        let (total, partial) = self.sum(&[
            (net, FRAGMENT),
            manufacturing[1],
            costs[0],
            costs[1],
            trading[0],
        ]);
        json!({"fragmentConsumed":consumed,"fragmentNet":net,
            "manufacturing":(!missing_factory).then_some(factory),
            "trading":(!missing_orders).then_some(orders),"total":total,"partial":partial})
    }

    fn value(
        &self,
        summary: &Value,
        consumption: (f64, f64),
        meeting: bool,
    ) -> Result<Value, String> {
        let read = |key: &str| summary[key].as_f64().unwrap_or(f64::NAN);
        let (gold, fragment) = consumption;
        let exchange = if meeting { 1.0 } else { 0.0 };
        let clues = read("clueCount");
        let costs = read("lmdConsumed");
        let amounts = [
            read("exp"),
            read("goldCount") - gold,
            read("orderLmd") - costs,
            read("fragments") - fragment,
            read("orundum"),
            -read("orirockConsumed"),
            -read("deviceConsumed"),
            read("recycleCount"),
            read("recruitmentCount"),
            clues,
            exchange,
        ];
        let exchange_credits = (210.0_f64 * exchange).min(self.credit_limit);
        let clue_credits = (40.0 * clues).min((self.credit_limit - exchange_credits).max(0.0));
        let mut parts = Vec::with_capacity(ITEMS.len());
        let mut unpriced = Vec::new();
        let mut total = 0.0;
        for (i, (key, label, unit)) in ITEMS.iter().copied().enumerate() {
            let quantity = amounts[i];
            if !quantity.is_finite() {
                return Err(format!("理智算法缺少{label}数量"));
            }
            let mut price = self.prices[i];
            let credits = match key {
                "exchange" => Some((exchange_credits, 210.0)),
                "clue" => Some((clue_credits, 40.0)),
                _ => None,
            };
            if quantity > 0.0
                && let Some((paid, base)) = credits
            {
                price = if paid == 0.0 {
                    Some(0.0)
                } else {
                    price.map(|v| v * paid / (base * quantity))
                };
            }
            let value = price.map(|unit| unit * quantity);
            total += value.unwrap_or(0.0);
            if price.is_none() && quantity.abs() > 1e-9 {
                unpriced.push(label);
            }
            parts.push(
                json!({"key":key,"label":label,"unit":unit,"quantity":quantity,
                "unitValue":price,"value":value}),
            );
        }
        if !total.is_finite() {
            return Err("理智算法的收益超出有效数值范围".into());
        }
        let chain = self.chain(read("fragments"), fragment, costs, &amounts);
        Ok(json!({"total":total,"orundumChain":chain,
            "credits":{"produced":40.0*clues+210.0*exchange,"valued":exchange_credits+clue_credits},
            "partial":!unpriced.is_empty(),"unpriced":unpriced,"parts":parts}))
    }
}

impl Production {
    /// Apply the separate sanity score after recruitment and clue counts are known.
    pub fn apply_sanity(&self, summary: &mut Value, hours: f64) -> Result<(), String> {
        let Some(valuation) = &self.config.sanity else {
            return Ok(());
        };
        if !hours.is_finite() || hours / 24.0 <= 0.0 {
            return Err("理智算法的统计时长无效".into());
        }
        summary["sanity"] = valuation.value(
            summary,
            self.order_consumption(hours),
            self.layout.levels[MEETING] > 0,
        )?;
        Ok(())
    }
}
