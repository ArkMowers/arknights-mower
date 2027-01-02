//! Resolve operator identities and select one unlocked stage per skill slot.

use crate::{
    arrangement::OpSet,
    model::{DORM, OUTPUT, Op, ROOM_IDS, Slot, WIDTH, slot},
};
use serde::Deserialize;
use std::{collections::HashMap, sync::Arc};

mod inventory;

pub const OPERATORS_JSON: &[u8] =
    include_bytes!("../../../arknights_mower/data/riic/operators.json");

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Skill {
    pub buff_id: String,
    pub name: String,
    pub room_type: String,
    pub skill_icon: String,
    pub description: String,
    pub unlock_phase: u8,
    pub unlock_level: u8,
}

#[derive(Clone, Debug, Default, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Operator {
    pub char_id: String,
    pub name: String,
    pub appellation: String,
    pub rarity: u8,
    pub profession: String,
    pub sub_profession_id: String,
    pub nation_id: Option<String>,
    pub group_id: Option<String>,
    pub team_id: Option<String>,
    pub is_alter: bool,
    pub skill_slots: Arc<[Vec<Skill>]>,
    #[serde(skip)]
    pub skills: Vec<Skill>,
    #[serde(skip)]
    pub elite_phase: u8,
    #[serde(skip)]
    pub level: u8,
    #[serde(skip)]
    pub single_recovery: bool,
    #[serde(skip)]
    pub quality_hours: u8,
}

fn caps(rarity: u8) -> &'static [u8] {
    match rarity {
        1 | 2 => &[30],
        3 => &[40, 55],
        4 => &[45, 60, 70],
        5 => &[50, 70, 80],
        6 => &[50, 80, 90],
        _ => &[],
    }
}

impl Operator {
    fn select(&mut self, phase: u8, level: u8, maximum: bool) -> Result<(), String> {
        if level == 0
            || level
                > caps(self.rarity)
                    .get(phase as usize)
                    .copied()
                    .unwrap_or_default()
        {
            return Err(format!("{}：无效精英阶段或等级", self.name));
        }
        self.elite_phase = phase;
        self.level = level;
        self.skills = self
            .skill_slots
            .iter()
            .filter_map(|stages| {
                if maximum {
                    return stages.last();
                }
                stages
                    .iter()
                    .filter(|s| (s.unlock_phase, s.unlock_level) <= (phase, level))
                    .max_by_key(|s| (s.unlock_phase, s.unlock_level))
            })
            .cloned()
            .collect();
        self.quality_hours = self
            .skills
            .iter()
            .map(|skill| {
                if ["裁缝·β", "手工艺品·β", "鉴定师的手段"]
                    .iter()
                    .any(|term| skill.name.contains(term))
                {
                    5
                } else if ["裁缝·α", "手工艺品·α", "鉴定师的眼光", "懂行", "千金的眼光"]
                    .iter()
                    .any(|term| skill.name.contains(term))
                {
                    3
                } else {
                    0
                }
            })
            .max()
            .unwrap_or(0);
        self.single_recovery = self.skills.iter().any(|s| {
            s.room_type == "DORMITORY"
                && (s.description.contains("某个干员每小时恢复+")
                    || s.description.contains("某个干员的心情每小时恢复+"))
        });
        Ok(())
    }
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Payload {
    schema_version: u32,
    source_version: String,
    operator_count: usize,
    operators: Vec<Operator>,
}

#[derive(Clone, Debug)]
pub struct GameData {
    pub source_version: String,
    pub ops: Vec<Operator>,
    pub real_count: usize,
    by_id: HashMap<String, Op>,
    by_name: HashMap<String, Op>,
    by_alias: HashMap<String, Op>,
    runners: OpSet,
    frequent_reads: OpSet,
    pub owned: Option<Vec<Op>>,
    stages: inventory::StageCache,
    book: std::sync::OnceLock<Arc<crate::skills::SkillBook>>,
}

impl GameData {
    pub fn bundled() -> Result<Self, String> {
        Self::load(OPERATORS_JSON)
    }

    pub fn load(json: &[u8]) -> Result<Self, String> {
        let payload: Payload =
            serde_json::from_slice(json.strip_prefix(&[239, 187, 191]).unwrap_or(json))
                .map_err(|e| format!("Invalid operator catalog: {e}"))?;
        if payload.schema_version != 1
            || payload.operator_count != payload.operators.len()
            || payload.operator_count == 0
            || payload.operator_count > OpSet::LIMIT - (OUTPUT - DORM) * WIDTH - 1
        {
            return Err("Invalid operator catalog version or size".into());
        }
        let mut ops = payload.operators;
        let mut by_id = HashMap::with_capacity(ops.len());
        let mut by_name = HashMap::with_capacity(ops.len());
        let mut by_alias = HashMap::with_capacity(ops.len());
        let mut runners = OpSet::default();
        let mut frequent_reads = OpSet::default();
        for (id, op) in ops.iter_mut().enumerate() {
            let levels = caps(op.rarity);
            let level = *levels
                .last()
                .ok_or_else(|| format!("{}：稀有度无效", op.name))?;
            op.select((levels.len() - 1) as u8, level, true)?;
            if by_id.insert(op.char_id.clone(), id).is_some() {
                return Err(format!("Duplicate operator {}", op.char_id));
            }
            by_name.insert(op.name.clone(), id);
            by_alias.insert(op.appellation.to_lowercase(), id);
            if matches!(op.name.as_str(), "但书" | "龙舌兰" | "可露希尔" | "佩佩") {
                runners.insert(id);
            }
            if matches!(op.name.as_str(), "歌蕾蒂娅" | "见行者") {
                frequent_reads.insert(id);
            }
        }
        // Neutral fillers belong only to their physical bed and cannot appear in a plan.
        let real_count = ops.len();
        for room in &ROOM_IDS[DORM..OUTPUT] {
            for i in 0..WIDTH {
                ops.push(Operator {
                    char_id: format!("mower-dorm-filler:{room}:{i}"),
                    name: "填充干员".into(),
                    ..Operator::default()
                });
            }
        }
        // A literal Free in a replacement list has its own column in historical
        // income reports. It is never selectable or present on the board.
        ops.push(Operator {
            char_id: "Free".into(),
            name: "Free".into(),
            ..Operator::default()
        });
        Ok(Self {
            source_version: payload.source_version,
            ops,
            real_count,
            by_id,
            by_name,
            by_alias,
            runners,
            frequent_reads,
            owned: None,
            stages: Default::default(),
            book: std::sync::OnceLock::new(),
        })
    }

    pub fn resolve(&self, s: &str) -> Option<Op> {
        self.by_id
            .get(s)
            .or_else(|| self.by_name.get(s))
            .or_else(|| self.by_alias.get(&s.to_lowercase()))
            .copied()
    }
    pub fn lookup(&self, s: &str) -> Result<Op, String> {
        self.resolve(s.trim())
            .ok_or_else(|| format!("未知干员：{s}"))
    }
    pub fn id(&self, op: Op) -> &str {
        &self.ops[op].char_id
    }
    pub fn name(&self, op: Op) -> &str {
        &self.ops[op].name
    }
    pub fn has(&self, op: Op, buff: &str) -> bool {
        self.ops
            .get(op)
            .is_some_and(|o| o.skills.iter().any(|s| s.buff_id == buff))
    }
    #[inline]
    pub fn is_runner(&self, op: Op) -> bool {
        self.runners.contains(op)
    }
    #[inline]
    pub fn read_age(&self, op: Op, normal: f64) -> f64 {
        if self.frequent_reads.contains(op) {
            0.5
        } else {
            normal
        }
    }
    pub fn is_filler(&self, op: Op) -> bool {
        op >= self.real_count && op < self.free_column()
    }
    pub fn free_column(&self) -> Op {
        self.ops.len() - 1
    }
    pub fn filler(&self, s: Slot) -> Op {
        debug_assert!((slot(DORM, 0)..slot(OUTPUT, 0)).contains(&s));
        self.real_count + s - slot(DORM, 0)
    }
    pub fn len(&self) -> usize {
        self.ops.len()
    }
    pub fn is_empty(&self) -> bool {
        self.ops.is_empty()
    }

    pub fn book(&self) -> &crate::skills::SkillBook {
        self.book
            .get_or_init(|| Arc::new(crate::skills::SkillBook::new(self)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn identical_imports_share_selected_skills_only_while_referenced() {
        let game = Arc::new(GameData::bundled().unwrap());
        let custom = json!({"operatorMode":"custom","operatorText":"\n孑，0，01\n芬\t1\t30"});
        let cached = json!({"operatorMode":"cache","cachedOperators":[
            {"operator":"char_272_strong","elitePhase":0.0,"level":1.0},
            {"operator":"芬","elitePhase":1,"level":30}
        ]});
        let selected = game.for_settings(&custom).unwrap();
        let weak = Arc::downgrade(&selected);
        let repeat = game.for_settings(&cached).unwrap();
        assert!(Arc::ptr_eq(&selected, &repeat));
        assert!(std::ptr::eq(selected.book(), repeat.book()));
        for text in ["芬,1,30\n孑,0,1", "孑,0,2\n芬,1,30"] {
            let other = game
                .for_settings(&json!({"operatorMode":"custom","operatorText":text}))
                .unwrap();
            assert!(!Arc::ptr_eq(&other, &selected));
        }
        drop((repeat, selected));
        assert!(weak.upgrade().is_none());
        assert!(game.owned.is_none());
    }

    #[test]
    fn imported_diagnostics_keep_the_original_lines_and_all_errors() {
        let game = Arc::new(GameData::bundled().unwrap());
        let custom = json!({"operatorMode":"custom","operatorText":
            "\n孑,0,1\n孑,0,1\n芬,2,1\n\n芬,+0,1\n不存在,2,1"});
        assert_eq!(
            game.for_settings(&custom).unwrap_err(),
            "第 3 行：孑 重复录入；第 4 行：芬：无效精英阶段或等级；第 6 行：请填写“干员代号,精英阶段,等级”；第 7 行：未知干员"
        );
        let cached = json!({"operatorMode":"cache","cachedOperators":[
            {"operator":"孑","elitePhase":1.5,"level":1},
            {"operator":"char_272_strong","elitePhase":0,"level":1},null
        ]});
        assert_eq!(
            game.for_settings(&cached).unwrap_err(),
            "第 1 行：孑：无效精英阶段或等级；第 2 行：孑 重复录入；第 3 行：未知干员"
        );
    }

    #[test]
    fn independent_skill_slots_and_progression() {
        let game = Arc::new(GameData::bundled().unwrap());
        let jaye = game.lookup("孑").unwrap();
        assert_eq!(game.resolve("char_272_strong"), Some(jaye));
        assert_eq!(game.resolve("Jaye"), Some(jaye));
        let low = game
            .for_settings(&serde_json::json!({"operatorMode":"custom","operatorText":"孑,0,1"}))
            .unwrap();
        assert!(!low.has(jaye, "trade_ord_limit_count[000]"));
        assert!(game.has(jaye, "trade_ord_limit_count[000]"));
        assert!(
            game.for_settings(
                &serde_json::json!({"operatorMode":"custom","operatorText":"孑,0,90"})
            )
            .is_err()
        );
        assert_eq!(
            game.id(game.filler(slot(DORM, 3))),
            "mower-dorm-filler:dormitory_1:3"
        );
    }
}
