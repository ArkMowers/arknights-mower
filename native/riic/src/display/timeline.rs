//! A span stores indices into the timeline's dictionaries. Only serialization
//! expands the shared names, slot keys, avatars and formatted start times.
use super::{
    compact::{Location, Sample, Samples},
    events::{Marker, markers},
    names::{avatar, facility, sort_key},
    number, operator_name, rows,
    stability::Stability,
    string,
};
use crate::{engine::record::Columns, model::*, plan::Plan};
use serde::Serialize;
use serde_json::Value;

mod wire;

#[derive(Default)]
pub struct Timeline {
    warmup: f64,
    observed: f64,
    dict: Dictionary,
    facilities: Vec<FacilityTrack>,
    operators: Vec<OperatorTrack>,
    events: Vec<Marker>,
}

impl Timeline {
    /// Materialize the same object as the streaming serializer for callers
    /// explicitly requesting a mutable JSON tree.
    pub fn into_value(self) -> Value {
        serde_json::to_value(self).expect("timeline has only string keys")
    }
}

#[derive(Default)]
struct Dictionary {
    workers: Vec<Worker>,
    rooms: Vec<Facility>,
    slots: Vec<String>,
    starts: Vec<Start>,
}

struct Worker {
    id: String,
    name: String,
    track_name: Option<String>,
    avatar: String,
}

impl Worker {
    fn track_name(&self) -> &str {
        self.track_name.as_deref().unwrap_or(&self.name)
    }
}

struct Facility {
    kind: Kind,
    name: String,
}

struct Start {
    hours: f64,
    text: String,
}

struct FacilityTrack {
    room: Room,
    level: u8,
    efficiency: f64,
    slots: Vec<SlotTrack>,
}

struct SlotTrack {
    slot: Slot,
    index: usize,
    role: &'static str,
    spans: Track,
}

struct OperatorTrack {
    worker: usize,
    work: f64,
    rest: f64,
    idle: f64,
    exhausted: f64,
    fraction: f64,
    spans: Track,
}

#[derive(Clone, Copy, Eq, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
enum Status {
    Idle,
    Working,
    Resting,
    Exhausted,
}

struct Span {
    worker: usize,
    slot: Slot,
    bed: bool,
    status: Status,
    start: usize,
    end: f64,
    first: Option<f64>,
    last: Option<f64>,
    efficiency: Option<f64>,
}

#[derive(Default)]
struct Track(Vec<Span>);

/// During uninterrupted staffing only a change of morale availability
/// or exhaustion can start a new span. Retain the first efficiency, both
/// morale endpoints and the final timestamp. Stability uses every sample.
struct Run<'a> {
    first: Sample<'a>,
    end: f64,
    moods: &'a [f64],
}

impl<'a> Run<'a> {
    fn new(first: Sample<'a>) -> Self {
        Self {
            end: first.end,
            moods: first.moods,
            first,
        }
    }

    fn extend(&mut self, next: &Sample<'a>) -> bool {
        if !std::ptr::eq(self.first.placement, next.placement)
            || self.moods.len() != next.moods.len()
            || self
                .moods
                .iter()
                .zip(next.moods)
                .any(|(&a, &b)| (a <= 0.) != (b <= 0.))
        {
            return false;
        }
        self.end = next.end;
        self.moods = next.moods;
        true
    }
}

impl Track {
    fn record(
        &mut self,
        worker: usize,
        location: Location,
        samples: &Samples,
        run: &Run,
        start: usize,
        warmup: f64,
    ) -> bool {
        let r = room(location.slot);
        let column = samples
            .roster
            .get_index(worker)
            .map_or(NONE, |(_, entry)| entry.column);
        let first = run.first.moods.get(column).copied();
        let last = run.moods.get(column).copied();
        let status = if worker == NONE || r == NONE {
            Status::Idle
        } else if location.bed || dorm(r) {
            Status::Resting
        } else if first.is_some_and(|m| m <= 0.) {
            Status::Exhausted
        } else {
            Status::Working
        };
        let end = run.end - warmup;
        // A worker track follows the room, so moving between slots in the
        // same facility does not split the worker's interval.
        if let Some(prev) = self.0.last_mut()
            && prev.worker == worker
            && room(prev.slot) == r
            && prev.status == status
        {
            prev.end = end;
            prev.last = last.or(prev.last);
            return false;
        }
        self.0.push(Span {
            worker,
            slot: location.slot,
            bed: location.bed,
            start,
            end,
            first,
            last,
            efficiency: run.first.efficiency.get(r).copied().flatten(),
            status,
        });
        true
    }
}

fn facility_order(kind: Kind) -> usize {
    match kind {
        Kind::Manufacture => 0,
        Kind::Trading => 1,
        Kind::Power => 2,
        Kind::Central => 3,
        Kind::Dormitory => 4,
        Kind::Meeting => 5,
        Kind::Recycle => 9,
        _ => 99,
    }
}

fn slot_role(plan: &Plan, s: Slot) -> &'static str {
    let r = room(s);
    if plan.layout.capacity[r] == 0 {
        return if dorm(r) { "free-rest" } else { "work" };
    }
    match plan.initial.primary[s] {
        FREE => "free-rest",
        id if id == plan.fia && id != NONE => "fiammetta",
        _ if dorm(r) => "dorm-keeper",
        _ => "work",
    }
}

fn facilities(plan: &Plan, report: &Value, samples: &Samples) -> Vec<FacilityTrack> {
    let mut tracks = Vec::new();
    for (r, &id) in ROOM_IDS.iter().enumerate() {
        let level = plan.layout.levels[r];
        if level == 0 {
            continue;
        }
        let efficiency = rows(report, "rooms")
            .iter()
            .find(|stats| stats["roomId"] == id)
            .and_then(|stats| stats["averageEfficiencyPercent"].as_f64())
            .unwrap_or(100.);
        let mut slots = Vec::new();
        let size = plan.layout.capacity[r];
        for s in slot(r, 0)..slot(r + 1, 0) {
            if s % WIDTH < size || size == 0 && samples.seen[s] {
                slots.push(SlotTrack {
                    slot: s,
                    index: slots.len(),
                    role: slot_role(plan, s),
                    spans: Track::default(),
                });
            }
        }
        tracks.push(FacilityTrack {
            room: r,
            level,
            efficiency,
            slots,
        });
    }
    tracks.sort_by_key(|f| (facility_order(plan.layout.kinds[f.room]), ROOM_IDS[f.room]));
    tracks
}

fn workers(plan: &Plan, samples: &Samples) -> (Vec<Worker>, Vec<OperatorTrack>) {
    let mut workers = Vec::with_capacity(samples.roster.len());
    let mut tracks = Vec::with_capacity(samples.roster.len());
    for (i, (&id, entry)) in samples.roster.iter().enumerate() {
        let name = operator_name(&plan.game, id);
        let track_name = entry
            .stats
            .map(|s| string(s, "operatorName"))
            .filter(|s| !s.is_empty() && *s != name)
            .map(str::to_owned);
        workers.push(Worker {
            id: id.to_owned(),
            name: name.to_owned(),
            track_name,
            avatar: avatar(&plan.game, id),
        });
        let stat = |key: &str| entry.stats.and_then(|x| x[key].as_f64()).unwrap_or(0.);
        tracks.push(OperatorTrack {
            worker: i,
            work: stat("workHours"),
            rest: stat("restHours"),
            idle: stat("idleHours"),
            exhausted: stat("exhaustedHours"),
            fraction: stat("workFraction"),
            spans: Track::default(),
        });
    }
    (workers, tracks)
}

impl Timeline {
    fn record(&mut self, samples: &Samples, run: &Run) {
        let position = run.first.placement;
        let start = self.dict.starts.len();
        let mut used = false;
        for facility in &mut self.facilities {
            for track in &mut facility.slots {
                let slot = track.slot;
                let location = Location {
                    slot,
                    bed: dorm(facility.room),
                };
                used |= track.spans.record(
                    position.occupants[slot],
                    location,
                    samples,
                    run,
                    start,
                    self.warmup,
                );
            }
        }
        for track in &mut self.operators {
            let i = track.worker;
            used |= track
                .spans
                .record(i, position.locations[i], samples, run, start, self.warmup);
        }
        if used {
            let hours = (run.first.start - self.warmup).max(0.);
            self.dict.starts.push(Start {
                hours,
                text: number(hours),
            });
        }
    }

    fn sort_workers(&mut self) {
        let keys = self
            .dict
            .workers
            .iter()
            .map(|w| sort_key(w.track_name()))
            .collect::<Vec<_>>();
        self.operators.sort_by(|a, b| {
            b.fraction
                .total_cmp(&a.fraction)
                .then_with(|| keys[a.worker].cmp(&keys[b.worker]))
        });
    }
}

pub(super) fn build(
    report: &Value,
    plan: &Plan,
    warmup: f64,
    columns: &Columns,
) -> Result<(Timeline, Value), String> {
    let samples = Samples::read(report, columns)?;
    let observed = report["observedHours"]
        .as_f64()
        .filter(|&x| x != 0.)
        .or_else(|| report["assumptions"]["sampleHours"].as_f64())
        .unwrap_or(24.);
    let end = report["elapsedHours"].as_f64().unwrap_or(warmup + observed);
    let (workers, operators) = workers(plan, &samples);
    let mut stability = Stability::new(warmup, end, &samples.rooms, workers.len());
    let mut timeline = Timeline {
        warmup,
        observed,
        dict: Dictionary {
            workers,
            rooms: plan
                .layout
                .kinds
                .iter()
                .enumerate()
                .map(|(r, &kind)| Facility {
                    kind,
                    name: facility(r, kind),
                })
                .collect(),
            slots: (0..SLOTS).map(slot_name).collect(),
            starts: Vec::new(),
        },
        facilities: facilities(plan, report, &samples),
        operators,
        events: markers(report, &plan.game, warmup, observed),
    };
    let mut pending: Option<Run<'_>> = None;
    samples.visit(|sample| {
        stability.record(&sample);
        if sample.end <= sample.start.max(warmup) {
            return;
        }
        if let Some(run) = pending.as_mut() {
            if run.extend(&sample) {
                return;
            }
            timeline.record(&samples, run);
        }
        pending = Some(Run::new(sample));
    })?;
    if let Some(run) = pending {
        timeline.record(&samples, &run);
    }
    timeline.sort_workers();
    Ok((timeline, stability.finish(report)))
}
