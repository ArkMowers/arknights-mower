//! One copy of each distinct staffing arrangement and flat numeric
//! columns per interval. A score run keeps only aggregate ledgers and counts.
use super::{Detail, OpSet, Physical};
use crate::{catalog::GameData, model::*, plan::Plan, scheduler::data::Data};
use indexmap::{IndexMap, IndexSet};
use serde_json::{Value, json};
use smallvec::SmallVec;
mod positions;
pub use positions::Positions;

#[derive(Default)]
struct OperatorStats {
    main: f64,
    sub: f64,
    work: f64,
    exhausted: f64,
    rest: f64,
    idle: f64,
    permanent: f64,
}

#[derive(Clone, Copy)]
enum Duty {
    Idle,
    Rest,
    Work { main: bool, permanent: bool },
}

impl Duty {
    fn at(d: &Data, p: &Physical, id: Op) -> Self {
        let s = p.positions[id];
        if s == NONE {
            return Self::Idle;
        }
        let primary = d.rules.primary[s];
        if p.bed_mask & (1 << s) != 0 || dorm(room(s)) && primary < CURRENT {
            Self::Rest
        } else if primary >= CURRENT {
            Self::Idle
        } else {
            Self::Work {
                main: primary == id,
                permanent: primary == id && d.spec(id).permanent,
            }
        }
    }
}
#[derive(Default)]
struct RoomStats {
    efficiency: f64,
    occupied: f64,
    teams: Vec<(SmallVec<[Op; 3]>, f64)>,
    active: usize,
}
#[derive(Hash, PartialEq, Eq)]
struct Placement {
    slots: [u16; SLOTS],
    beds: u128,
}
impl Placement {
    fn capture(p: &Physical) -> Self {
        // A registered operator fits in OpSet. Empty cells use a separate
        // sentinel. Bed membership is part of placement identity.
        let slots = p.board.slots.map(|id| {
            if id == NONE {
                u16::MAX
            } else {
                debug_assert!(id < OpSet::LIMIT);
                id as u16
            }
        });
        Self {
            slots,
            beds: p.bed_mask,
        }
    }
}
/// A plan switch can remove the last eligible position for a diagnostic
/// without erasing the episodes recorded while that position was active.
#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub(super) enum DeferralKey {
    Group(Group),
    Slot(Slot),
}

impl DeferralKey {
    pub(super) fn new(group: Group, home: Slot) -> Self {
        if group == 0 {
            Self::Slot(home)
        } else {
            Self::Group(group)
        }
    }
    pub(super) fn label(self, plan: &Plan) -> String {
        match self {
            Self::Group(group) => format!("group:{}", plan.name(group)),
            Self::Slot(NONE) => "slot:_-1".to_owned(),
            Self::Slot(home) => format!("slot:{}", slot_name(home)),
        }
    }
    pub(super) fn members(self, d: &Data) -> impl Iterator<Item = Op> + '_ {
        d.rules.owners.iter().copied().filter(move |&id| {
            let spec = d.spec(id);
            !spec.dorm() && !spec.permanent && Self::new(spec.bindings[0].group, spec.home) == self
        })
    }
}

#[derive(Default)]
pub struct Record {
    pub(super) deferred: Vec<DeferralKey>,
    pub event_count: usize,
    pub events: Vec<Value>,
    pub deferrals: Vec<Value>,
    pub(super) blocked: IndexMap<DeferralKey, Vec<usize>>,
    pending: IndexMap<DeferralKey, usize>,
    operators: Vec<OperatorStats>,
    duties: Vec<Duty>,
    rooms: [RoomStats; ROOMS],
    outputs: Vec<Room>,
    efficiency_ids: Vec<Room>,
    placements: IndexSet<Placement>,
    revision: Option<u64>,
    placement: u32,
    pub columns: Columns,
}

/// Interval columns are always dense. Earlier intervals can have fewer
/// operators if a later activation added an operator to the simulation.
#[derive(Default, serde::Deserialize)]
pub struct Columns {
    #[serde(skip)]
    pub positions: Option<Positions>,
    pub times: Vec<f64>,
    pub indexes: Vec<u32>,
    // Keep complete rows together without repeatedly growing a single allocation
    // that can exceed hundreds of megabytes during long random samples.
    #[serde(deserialize_with = "read_moods")]
    pub moods: Vec<Vec<f64>>,
    pub widths: Vec<u32>,
    pub efficiency: Vec<f64>,
}

const BLOCK_ROWS: usize = 1024;

fn read_moods<'de, D: serde::Deserializer<'de>>(input: D) -> Result<Vec<Vec<f64>>, D::Error> {
    use serde::Deserialize;
    let values = Vec::<f64>::deserialize(input)?;
    Ok(if values.is_empty() {
        Vec::new()
    } else {
        vec![values]
    })
}

impl Columns {
    pub(crate) fn mood_values(&self) -> impl serde::Serialize + '_ {
        struct Values<'a>(&'a [Vec<f64>]);
        impl serde::Serialize for Values<'_> {
            fn serialize<S: serde::Serializer>(&self, output: S) -> Result<S::Ok, S::Error> {
                output.collect_seq(self.0.iter().flatten())
            }
        }
        Values(&self.moods)
    }

    pub fn attach(&self, compact: &mut Value) {
        if let Some(p) = &self.positions {
            compact["positions"] = json!(p);
        }
        compact["times"] = json!(self.times);
        compact["indexes"] = json!(self.indexes);
        compact["moods"] = json!(self.mood_values());
        compact["widths"] = json!(self.widths);
        compact["efficiency"] = json!(self.efficiency);
    }
}
impl Record {
    pub fn new(plan: &Plan, detail: Detail) -> Self {
        if detail == Detail::Score {
            return Self::default();
        }
        let outputs: Vec<_> = (OUTPUT..ROOMS)
            .filter(|&r| plan.layout.kinds[r] != Kind::Empty)
            .collect();
        let mut efficiency_ids = outputs.clone();
        if plan.layout.kinds[RECYCLE] == Kind::Recycle {
            efficiency_ids.push(RECYCLE)
        }
        let mut record = Self {
            outputs: efficiency_ids.clone(),
            efficiency_ids,
            ..Self::default()
        };
        record
            .operators
            .resize_with(plan.game.len(), OperatorStats::default);
        record
    }
    pub fn interval(
        &mut self,
        d: &Data,
        p: &Physical,
        derivative: &[f64],
        eval: &[RoomEval; ROOMS],
        dt: f64,
    ) {
        if self.revision != Some(p.revision) {
            self.revision = Some(p.revision);
            self.placement = self.placements.insert_full(Placement::capture(p)).0 as u32;
            // Both confirmation and plan activation advance the revision.
            // A new plan can change a duty without moving anyone.
            self.duties.clear();
            self.duties
                .extend(p.tracked.iter().map(|&id| Duty::at(d, p, id)));
            for &r in &self.outputs {
                let mut ids: SmallVec<[Op; 3]> = p.board.occupants(r).collect();
                ids.sort_by_key(|&n| d.game().id(n));
                let stat = &mut self.rooms[r];
                stat.active = stat
                    .teams
                    .iter()
                    .position(|(v, _)| v == &ids)
                    .unwrap_or_else(|| {
                        stat.teams.push((ids, 0.));
                        stat.teams.len() - 1
                    })
            }
        }
        let columns = &mut self.columns;
        columns.indexes.push(self.placement);
        columns.times.extend([p.time, p.time + dt]);
        columns
            .efficiency
            .extend(self.efficiency_ids.iter().map(|&r| eval[r].efficiency));
        if columns.widths.len().is_multiple_of(BLOCK_ROWS) {
            columns
                .moods
                .push(Vec::with_capacity(BLOCK_ROWS * p.tracked.len()));
        }
        columns.widths.push(p.tracked.len() as u32);
        let moods = columns.moods.last_mut().unwrap();
        debug_assert_eq!(p.tracked.len(), self.duties.len());
        for (&id, &duty) in p.tracked.iter().zip(&self.duties) {
            let m = p.mood[id];
            moods.push(m);
            let stat = &mut self.operators[id];
            match duty {
                Duty::Idle => stat.idle += dt,
                Duty::Rest => stat.rest += dt,
                Duty::Work { main, permanent } => {
                    if permanent {
                        stat.permanent += dt;
                    }
                    if m <= 0. && derivative[id] <= 0. {
                        stat.exhausted += dt
                    } else {
                        stat.work += dt;
                        if main {
                            stat.main += dt
                        } else {
                            stat.sub += dt
                        }
                    }
                }
            }
        }
        for &r in &self.outputs {
            let s = &mut self.rooms[r];
            s.efficiency += eval[r].efficiency * dt;
            let (ids, hours) = &mut s.teams[s.active];
            *hours += dt;
            if !ids.is_empty() {
                s.occupied += dt
            }
        }
    }
    pub fn event(
        &mut self,
        p: &Physical,
        plan: &Plan,
        kind: &'static str,
        ids: &[Op],
        extra: Value,
    ) {
        if kind == "shift-off" {
            self.pending.retain(|_, i| {
                let episode = &mut self.deferrals[*i];
                if p.time > episode["blockedAt"].as_f64().unwrap_or_default() + EPS
                    && episode["operatorIds"].as_array().is_some_and(|v| {
                        v.len() == ids.len()
                            && ids.iter().all(|&n| v.iter().any(|x| x == plan.game.id(n)))
                    })
                {
                    episode["resolvedAt"] = p.time.into();
                    false
                } else {
                    true
                }
            })
        }
        if p.time < plan.warmup - EPS {
            return;
        }
        self.event_count += 1;
        if self.operators.is_empty() {
            return;
        }
        let mut event = json!({"time":p.time,"type":kind,"operators":ids.iter().map(|&n|plan.game.id(n)).collect::<Vec<_>>()});
        if let Value::Object(map) = extra {
            event.as_object_mut().unwrap().extend(map)
        }
        self.events.push(event)
    }
    pub(super) fn flush_blocked(&mut self, p: &Physical, d: &Data) {
        for key in self.deferred.drain(..) {
            if self.pending.contains_key(&key) {
                continue;
            }
            let episodes = self.blocked.entry(key).or_default();
            let ids: Vec<_> = key.members(d).map(|n| d.plan.game.id(n)).collect();
            if ids.is_empty() {
                continue;
            }
            let i = self.deferrals.len();
            self.pending.insert(key, i);
            episodes.push(i);
            self.deferrals.push(json!({
                "key":key.label(&d.plan),"operatorIds":ids,"blockedAt":p.time
            }));
        }
    }
    pub fn operators(&self, p: &Physical, plan: &Plan, hours: f64) -> Value {
        p.tracked.iter().map(|&id|{
            let s=&self.operators[id];
            json!({"operatorId":plan.game.id(id),"operatorName":plan.game.name(id),
                "mainWorkHours":s.main,"substituteWorkHours":s.sub,"workHours":s.work,"exhaustedHours":s.exhausted,
                "restHours":s.rest,"idleHours":s.idle,"permanentPrimaryOccupancyHours":s.permanent,
                "workFraction":if hours>0.{s.work/hours}else{0.},"workRestRatio":(s.rest>EPS).then(||s.work/s.rest),
                "initialMorale":p.initial[id],"finalMorale":p.mood[id]})
        }).collect()
    }
    pub fn rooms(&self, plan: &Plan, hours: f64) -> Value {
        self.outputs
            .iter()
            .map(|&r| {
                let s = &self.rooms[r];
                let teams: Vec<_> = s
                    .teams
                    .iter()
                    .map(|(ids, t)| {
                        json!({
                "operatorIds":ids.iter().map(|&n|plan.game.id(n)).collect::<Vec<_>>(),
                "hours":t,"fraction":if hours>0.{t/hours}else{0.}})
                    })
                    .collect();
                json!({"roomId":ROOM_IDS[r],"roomType":plan.layout.kinds[r],
                "averageEfficiencyPercent":if hours>0.{s.efficiency/hours}else{0.},
                "efficiencyPercentHours":s.efficiency,"occupiedHours":s.occupied,"teams":teams})
            })
            .collect()
    }
    pub fn compact(&self, p: &Physical, game: &GameData) -> Value {
        let mut compact = self.legend(p, game);
        self.columns.attach(&mut compact);
        compact
    }
    pub(super) fn take_legend(&mut self, p: &Physical, game: &std::sync::Arc<GameData>) -> Value {
        self.columns.positions = Some(Positions {
            game: game.clone(),
            rows: std::mem::take(&mut self.placements),
        });
        self.labels(p, game)
    }
    fn labels(&self, p: &Physical, game: &GameData) -> Value {
        json!({
            "operators":p.tracked.iter().map(|&n|game.id(n)).collect::<Vec<_>>(),
            "rooms":self.efficiency_ids.iter().map(|&r|ROOM_IDS[r]).collect::<Vec<_>>(),
            "positions":null
        })
    }
    pub fn legend(&self, p: &Physical, game: &GameData) -> Value {
        let mut legend = self.labels(p, game);
        legend["positions"] = match &self.columns.positions {
            Some(table) => json!(table),
            None => json!(positions::Layouts(&self.placements, game)),
        };
        legend
    }
}

#[test]
fn intervals_keep_exhaustion_live_and_change_duty_on_confirmation() {
    let plan = std::sync::Arc::new(crate::plan::tests::fixture("21trade-3proviso").unwrap());
    let d = Data::new(plan.clone());
    let mut p = Physical::new(&plan);
    let mut record = Record::new(&plan, Detail::Full);
    let id = d.game().lookup("令").unwrap();
    let derivative = vec![0.; plan.game.len()];
    let eval = [RoomEval::default(); ROOMS];
    record.interval(&d, &p, &derivative, &eval, 1.);
    p.mood[id] = 0.;
    record.interval(&d, &p, &derivative, &eval, 2.);
    let bed = d.beds[0].position;
    let r = room(bed);
    let mut row = p.occupants(r, d.rules.sizes[r]).to_vec();
    row[bed % WIDTH] = id;
    p.confirm(&d, r, &mut row);
    record.interval(&d, &p, &derivative, &eval, 3.);
    let stat = &record.operators[id];
    assert_eq!((stat.main, stat.exhausted, stat.rest), (1., 2., 3.));
    assert_eq!(record.columns.indexes, [0, 0, 1]);
}
