//! Unlock stages once per distinct imported roster. The order also determines
//! the order of entries in a complete report, so it belongs in the key.
use super::{Arc, GameData, HashMap, Op, OpSet, caps};
use serde_json::Value;
use std::sync::{Mutex, Weak};

#[derive(Clone, Copy, Debug, Hash, PartialEq, Eq)]
struct Stage {
    id: Op,
    phase: u8,
    level: u8,
}

#[derive(Default, Debug)]
pub(super) struct StageCache(Mutex<HashMap<Vec<Stage>, Weak<GameData>>>);

// Each cache belongs to one source catalog. A clone that selects other
// skills must never look up a derivative of its parent.
impl Clone for StageCache {
    fn clone(&self) -> Self {
        Self::default()
    }
}

#[derive(Default)]
struct Inventory {
    entries: Vec<Stage>,
    seen: OpSet,
    errors: Vec<String>,
}

impl Inventory {
    fn row(&mut self, game: &GameData, line: usize, name: &str, phase: u8, level: u8) {
        let name = name.trim();
        let Some(&id) = game.by_id.get(name).or_else(|| game.by_name.get(name)) else {
            self.errors.push(format!("第 {line} 行：未知干员"));
            return;
        };
        let op = &game.ops[id];
        if !self.seen.insert(id) {
            self.errors
                .push(format!("第 {line} 行：{} 重复录入", op.name));
        } else if level == 0
            || caps(op.rarity)
                .get(phase as usize)
                .is_none_or(|&cap| level > cap)
        {
            self.errors
                .push(format!("第 {line} 行：{}：无效精英阶段或等级", op.name));
        } else {
            self.entries.push(Stage { id, phase, level });
        }
    }

    fn custom(&mut self, game: &GameData, text: &str) {
        let digits = |field: &str| !field.is_empty() && field.bytes().all(|b| b.is_ascii_digit());
        for (i, line) in text.lines().enumerate() {
            if line.trim().is_empty() {
                continue;
            }
            let n = i + 1;
            let mut fields = line.split([',', '，', '\t']).map(str::trim);
            let name = fields.next().unwrap_or_default();
            let phase = fields.next().unwrap_or_default();
            let level = fields.next().unwrap_or_default();
            if fields.next().is_some() || !digits(phase) || !digits(level) {
                self.errors
                    .push(format!("第 {n} 行：请填写“干员代号,精英阶段,等级”"));
                continue;
            }
            self.row(
                game,
                n,
                name,
                phase.parse().unwrap_or(u8::MAX),
                level.parse().unwrap_or(0),
            );
        }
    }

    fn cached(&mut self, game: &GameData, rows: &Value) -> Result<(), String> {
        if rows.is_null() || rows == false || rows == "" || rows.as_f64() == Some(0.) {
            return Err("没有可用的森空岛练度缓存，请先同步或选择其他练度来源".into());
        }
        let rows = rows.as_array().ok_or("干员库必须为数组")?;
        let stage = |value: &Value| {
            value
                .as_f64()
                .filter(|n| n.fract() == 0. && (0.0..=u8::MAX as f64).contains(n))
                .map_or(u8::MAX, |n| n as u8)
        };
        for (i, item) in rows.iter().enumerate() {
            self.row(
                game,
                i + 1,
                item["operator"].as_str().unwrap_or_default(),
                stage(&item["elitePhase"]),
                stage(&item["level"]),
            );
        }
        Ok(())
    }
}

impl GameData {
    pub fn for_settings(self: &Arc<Self>, settings: &Value) -> Result<Arc<Self>, String> {
        let mut rows = Inventory::default();
        let empty = match settings
            .get("operatorMode")
            .and_then(Value::as_str)
            .unwrap_or("maximum")
        {
            "maximum" => return Ok(self.clone()),
            "custom" => {
                rows.custom(self, settings["operatorText"].as_str().unwrap_or_default());
                "请填写干员和练度"
            }
            "cache" => {
                rows.cached(self, &settings["cachedOperators"])?;
                "森空岛缓存中没有已拥有干员"
            }
            _ => return Err("干员练度选项无效".into()),
        };
        if !rows.errors.is_empty() {
            return Err(rows.errors.join("；"));
        }
        if rows.entries.is_empty() {
            return Err(empty.into());
        }
        let mut cache = self.stages.0.lock().map_err(|_| "练度缓存不可用")?;
        if let Some(data) = cache.get(&rows.entries).and_then(Weak::upgrade) {
            return Ok(data);
        }
        let mut data = (**self).clone();
        let mut owned = Vec::with_capacity(rows.entries.len());
        for &Stage { id, phase, level } in &rows.entries {
            data.ops[id].select(phase, level, false)?;
            owned.push(id);
        }
        data.owned = Some(owned);
        data.book = Default::default();
        let data = Arc::new(data);
        // Released plans relinquish all of their skill data. Cap the number
        // of keys even if a caller compiles many different rosters at once.
        const LIMIT: usize = 32;
        if cache.len() >= LIMIT {
            cache.retain(|_, v| v.strong_count() > 0);
        }
        if cache.len() < LIMIT {
            cache.insert(rows.entries, Arc::downgrade(&data));
        }
        Ok(data)
    }
}
