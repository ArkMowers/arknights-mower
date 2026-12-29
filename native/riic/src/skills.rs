//! RIIC skills for one physical roster and its scheduling projections.
//! Keep the selected skill stages immutable across repeated simulations.

use crate::catalog::{GameData, Skill};
use crate::model::*;
use serde_json::{Value, json};
mod cache;
mod compile;
mod control;
use compile::*;
use control::{ControlEffects, Support};
mod global;
use global::*;
mod manufacture;
mod morale;
mod recovery;
mod trade;

fn unquantified(v: View, r: Room, op: Op, skill: &Skill, diag: &mut Diagnostics) {
    diag.add(
        "UNQUANTIFIED_EFFICIENCY",
        format!("{}: {}·{}", ROOM_IDS[r], v.game.name(op), skill.name),
    );
}

fn recycle(v: View, diag: &mut Diagnostics) -> RoomEval {
    let level = v.layout.levels[RECYCLE];
    if level == 0 {
        return RoomEval::default();
    }
    let mut efficiency = if level == 3 { 120. } else { 100. };
    efficiency += v.awake(RECYCLE).count() as f64;
    for op in v.awake(RECYCLE) {
        for (skill, _) in v.skills(op, RECYCLE) {
            efficiency += match skill.buff_id.as_str() {
                "recycle_spd&cost[000]" | "recycle_spd&cost[001]" | "recycle_spd&cost[100]" => 20.,
                "recycle_spd&cost[010]" | "recycle_spd&cost[011]" | "recycle_spd&cost[110]" => 30.,
                _ => {
                    unquantified(v, RECYCLE, op, skill, diag);
                    0.
                }
            };
        }
    }
    RoomEval {
        efficiency,
        ..Default::default()
    }
}

pub const THRESHOLDS: [f64; 6] = [4., 8., 12., 16., 18., 20.];

#[derive(Clone, Debug)]
pub struct SkillBook {
    hours: Vec<Vec<f64>>,
    profiles: Vec<Profile>,
    pub(crate) trade: std::sync::Arc<[crate::production::TradeSkill]>,
}

impl SkillBook {
    pub fn new(game: &GameData) -> Self {
        let profiles: Vec<_> = game.ops.iter().map(|op| Profile::new(game, op)).collect();
        let hours = game
            .ops
            .iter()
            .zip(&profiles)
            .map(|(op, profile)| {
                let mut peak = op.quality_hours;
                let mut twelve = false;
                for buff in &profile.buffs {
                    match buff.curve {
                        compile::Curve::Ramp { base, slope, cap } => {
                            peak = peak.max((cap - base) / slope)
                        }
                        compile::Curve::TwelveHours => twelve = true,
                        compile::Curve::None => {}
                    }
                }
                let mut out: Vec<f64> = (1..=peak).map(f64::from).collect();
                if twelve && peak < 12 {
                    out.push(12.);
                }
                out
            })
            .collect();
        Self {
            hours,
            profiles,
            trade: (0..game.len())
                .map(|op| crate::production::TradeSkill::new(game, op))
                .collect(),
        }
    }
    pub fn boundaries(&self, op: Op) -> &[f64] {
        self.hours.get(op).map_or(&[], Vec::as_slice)
    }
    pub fn forecast(&self, game: &GameData, layout: &Layout, board: &Board, mood: &[f64]) -> Rates {
        let mut out = Rates::new(game);
        self.forecast_into(game, layout, board, mood, &mut out);
        out
    }
    pub(crate) fn forecast_into(
        &self,
        game: &GameData,
        layout: &Layout,
        board: &Board,
        mood: &[f64],
        out: &mut Rates,
    ) {
        let v = View {
            book: self,
            game,
            layout,
            board,
            mood,
        };
        morale::compute(v, &mut out.work, true);
        out.recovery.fill(f64::NAN);
        recovery::forecast(v, &mut out.recovery);
    }
}

#[derive(Clone, Debug)]
pub struct Rates {
    pub work: Vec<f64>,
    pub recovery: Vec<f64>,
    pub targets: Vec<Op>,
}
impl Rates {
    pub fn new(game: &GameData) -> Self {
        Self {
            work: vec![0.; game.len()],
            recovery: vec![0.; game.len()],
            targets: vec![NONE; game.len()],
        }
    }
}

#[derive(Clone, Debug)]
pub struct SkillState {
    rates: Rates,
    jaye_elite0: bool,
    adjusted: Vec<f64>,
    choices: recovery::Choices,
    rate_cache: Option<cache::RateCache>,
    recovery_resources: Global,
    frame_cache: cache::FrameCache,
}

impl SkillState {
    pub(crate) fn current_frame(&self) -> [RoomEval; ROOMS] {
        self.frame_cache.previous
    }
    pub(crate) fn current_rates(&self) -> &Rates {
        &self.rates
    }
    pub(crate) fn invalidate_rates(&mut self) {
        if let Some(cache) = &mut self.rate_cache {
            cache.reselect = true;
        }
    }
    pub fn new(game: &GameData, jaye_elite0: bool) -> Self {
        Self {
            rates: Rates::new(game),
            jaye_elite0,
            adjusted: vec![0.; game.len()],
            choices: recovery::Choices::new(),
            rate_cache: None,
            recovery_resources: Global::default(),
            frame_cache: cache::FrameCache::default(),
        }
    }
    #[allow(clippy::too_many_arguments)]
    pub fn rates(
        &mut self,
        book: &SkillBook,
        game: &GameData,
        layout: &Layout,
        board: &Board,
        mood: &[f64],
        confirmed: &[Op],
        positions: &[Position],
        versions: &[u32],
        diag: &mut Diagnostics,
    ) -> &Rates {
        self.refresh_rates(
            book, game, layout, board, mood, confirmed, positions, versions, diag,
        );
        &self.rates
    }
    /// Report whether the integrator needs new slopes. A production or
    /// scheduling breakpoint need not change any physical recovery skill.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn refresh_rates(
        &mut self,
        book: &SkillBook,
        game: &GameData,
        layout: &Layout,
        board: &Board,
        mood: &[f64],
        confirmed: &[Op],
        positions: &[Position],
        versions: &[u32],
        diag: &mut Diagnostics,
    ) -> bool {
        let v = View {
            book,
            game,
            layout,
            board,
            mood,
        };
        let cache::Update::Refresh {
            work: refresh_work,
            thresholds,
            auxiliary,
        } = cache::RateCache::refresh(&mut self.rate_cache, v, confirmed, positions, versions)
        else {
            return false;
        };
        let mood = morale::physical(
            v,
            &mut self.rates.work,
            &mut self.adjusted,
            refresh_work,
            thresholds,
        );
        let v = View { mood, ..v };
        recovery::select(
            v,
            &mut self.choices,
            &mut self.rates.targets,
            confirmed,
            positions,
            versions,
        );
        self.rates.recovery.fill(0.);
        if refresh_work {
            self.recovery_resources = Global::derive(v);
        }
        recovery::recovery(v, &self.recovery_resources, &mut self.rates, diag);
        if !auxiliary {
            return true;
        }
        for r in [FACTORY, TRAIN] {
            for op in v.present(r) {
                diag.add(
                    "PASSIVE_AUXILIARY_OCCUPANCY",
                    format!(
                        "{} / {}：本次只模拟闲置进驻，不执行加工或训练任务，心情消耗 0/h",
                        ROOM_IDS[r],
                        game.name(op)
                    ),
                );
            }
        }
        true
    }
    #[allow(clippy::too_many_arguments)]
    pub fn frame(
        &mut self,
        book: &SkillBook,
        game: &GameData,
        layout: &Layout,
        board: &Board,
        mood: &[f64],
        entered: &[f64],
        time: f64,
        diag: &mut Diagnostics,
    ) -> [RoomEval; ROOMS] {
        let v = View {
            book,
            game,
            layout,
            board,
            mood,
        };
        self.frame_cache
            .evaluate(v, entered, time, self.jaye_elite0, diag)
    }
}

mod observe;
pub use observe::Observations;
#[cfg(test)]
mod tests;
