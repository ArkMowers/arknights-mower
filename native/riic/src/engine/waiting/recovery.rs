//! A projected free bed justifies a timed read only if it makes this particular
//! admission feasible and the corresponding physical resident has a valid timer.
use super::{Arrangement, Data, IndexMap, IndexSet, Task, beds, correction};
use crate::model::*;

type Timers = IndexMap<Room, i64>;

fn measured_below_limit(d: &Data, n: Op) -> bool {
    if !d.has(n) {
        return false;
    }
    let op = d.obs(n);
    !op.prediction && op.stamp.is_some() && op.mood >= 0. && op.mood < d.spec(n).upper
}

fn add(timers: &mut Timers, s: Slot, due: i64) {
    let entry = timers.entry(room(s)).or_insert(due);
    *entry = (*entry).min(due);
}

fn available(d: &Data, names: &[Op], groups: &[Group], mask: u128) -> bool {
    let mut trial = d.project(&[], &Default::default());
    beds::assign_group(
        &mut trial,
        names,
        groups,
        &Arrangement::default(),
        mask,
        &IndexMap::new(),
        &IndexMap::new(),
    )
    .is_some()
}

fn release(trial: &mut Data, index: usize, n: Op) {
    trial.beds[index].reset();
    // This is a hypothetical departure. Do not write a new room observation.
    trial.positions[n] = Position::default();
    trial.versions[n] += 1;
    trial.clear_recovery(n);
}

pub(super) fn return_timers(d: &Data, t: &Task) -> Timers {
    let mut timers = Timers::new();
    for (s, n) in t.plan.cells() {
        if !dorm(room(s))
            && measured_below_limit(d, n)
            && d.spec(n).home == s
            && d.resting(n)
            && let Some(i) = d.bed_index(n)
            && d.beds[i].name == n
            && let Some(due) = d.beds[i].time.filter(|&time| time > d.now)
        {
            add(&mut timers, d.pos(n), due);
        }
    }
    if !timers.is_empty() {
        return timers;
    }

    let groups: Vec<_> = t
        .plan
        .names()
        .map(|n| d.group(n))
        .filter(|&g| g != 0 && d.group_resting(g))
        .collect::<IndexSet<_>>()
        .into_iter()
        .collect();
    let waiting: Vec<_> = d
        .order
        .iter()
        .copied()
        .filter(|&n| {
            let op = d.spec(n);
            groups.contains(&d.group(n))
                && op.high()
                && !op.workaholic
                && !op.dorm()
                && d.pos(n) == NONE
                && measured_below_limit(d, n)
        })
        .collect();
    if waiting.is_empty() || available(d, &waiting, &groups, 0) {
        return timers;
    }

    let mut trial = d.project(&[], &Default::default());
    for (i, b) in d.beds.iter().enumerate() {
        let n = b.name;
        if d.resting(n)
            && d.pos(n) == b.position
            && measured_below_limit(d, n)
            && let Some(due) = b.time.filter(|&time| time > d.now)
        {
            add(&mut timers, b.position, due);
            release(&mut trial, i, n);
        }
    }
    if !timers.is_empty() && !available(&trial, &waiting, &groups, 0) {
        timers.clear()
    }
    timers
}

pub(super) fn departure_timers(d: &Data, f: &correction::Blocked) -> Option<Timers> {
    let p = &f.projection;
    let groups: Vec<_> = f
        .names
        .iter()
        .map(|&n| p.group(n))
        .filter(|&g| g != 0)
        .collect::<IndexSet<_>>()
        .into_iter()
        .collect();
    if available(p, &f.names, &groups, f.explicit | f.reserved) {
        return None;
    }
    let reservation_only = f.reserved != 0 && available(p, &f.names, &groups, f.explicit);
    let mut trial = p.project(&[], &Default::default());
    let mut timers = Timers::new();
    for (i, b) in p.beds.iter().enumerate() {
        let n = b.name;
        if f.explicit & (1 << b.position) == 0
            && p.resting(n)
            && d.resting(n)
            && d.pos(n) == b.position
            && measured_below_limit(d, n)
            && let Some(j) = d.bed_index(n)
            && let Some(due) = d.beds[j].time.filter(|&time| time > d.now)
        {
            add(&mut timers, b.position, due);
            release(&mut trial, i, n);
        }
    }
    (reservation_only || !timers.is_empty() && available(&trial, &f.names, &groups, f.explicit))
        .then_some(timers)
}
