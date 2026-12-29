//! Alpha replacement coordination for exhausted primaries.
//! Port of mowerAlphaExhaustSupport.ts and mowerExhaustReservations.ts (MIT).
use super::{
    coordination as coord,
    data::{Data, Transitions},
    dorm,
    ordinary::{self, Options},
    shared,
    task::{T, Task},
};
use crate::{
    arrangement::{Arrangement, OpSet},
    matching::ordered_match,
    model::*,
};
use indexmap::IndexSet;
mod reservations;
mod search;
pub use ordinary::{coordination_needed, exhaust_groups, pending_departure};
pub use reservations::{Signatures, invalidate, pending, signatures};

/// Before branching on urgent recalls, reject impossible fixed-slot matches.
/// A recall can change the free list but cannot create another qualified worker.
fn possible(d: &Data, members: &[Op], o: &Options) -> bool {
    let mut rows = smallvec::SmallVec::<[(Op, smallvec::SmallVec<[Op; 8]>); 8]>::new();
    for &owner in members {
        let s = d.spec(owner);
        if s.multi() || s.dorm() {
            continue;
        }
        let allowed: smallvec::SmallVec<[Op; 8]> = d
            .replacements(owner)
            .iter()
            .copied()
            .filter(|&id| {
                if id == FREE
                    || d.claims.busy.contains(id)
                    || d.claims.reserved.contains(id)
                    || o.names.contains(id)
                {
                    return false;
                }
                !d.has(id)
                    || d.snapshot.as_ref().is_some_and(|(time, _)| {
                        *time == d.now
                            && (!d.predictive()
                                || room(d.pos(id)) == TRAIN
                                || room(d.spec(id).home) == TRAIN
                                || room(s.home) == TRAIN)
                    })
                    || !d.replacement_exhausted(id, owner)
            })
            .collect();
        if allowed.is_empty() {
            return false;
        }
        rows.push((owner, allowed));
    }
    ordered_match(&rows, false).is_some()
}

/// Breadth-first search over the dependencies encountered during each failed
/// attempt. Within a level the source chooses seeds in external operator ID order.
pub fn support(d: &Data, members: &[Op], o: &Options) -> Option<Arrangement> {
    if members.iter().any(|&n| !d.has(n))
        || d.request_groups(o.request_names.unwrap_or(members))
            .iter()
            .any(|&g| coord::forced_work(d, g))
    {
        return None;
    }
    let mut search = search::Search::new(d, members, o);
    if !o.urgent {
        return search.attempt(&[]);
    }
    let mut pending = IndexSet::new();
    pending.insert(Vec::new());
    let mut cursor = 0;
    while cursor < pending.len() {
        let seeds = pending.get_index(cursor)?.clone();
        if let Some(plan) = search.attempt(&seeds) {
            return Some(plan);
        }
        if coord::urgent_blocked(d, members, o.pending_supporters) {
            return None;
        }
        if cursor == 0 && !search.dependencies.is_empty() && !possible(d, members, o) {
            return None;
        }
        for id in search.dependencies.drain(..) {
            if seeds.contains(&id) {
                continue;
            }
            let mut next = seeds.clone();
            next.push(id);
            next.sort_by_key(|&id| d.game().id(id));
            pending.insert(next);
        }
        cursor += 1;
    }
    None
}

pub fn validate(d: &Data, plan: &Arrangement, members: &[Op], o: &Options) -> bool {
    outcome(d, plan, members, o, None) == Some(true)
}

/// None means a second recall may make the incomplete admission feasible.
/// A completed yet unsafe admission must instead try another candidate.
fn outcome(
    d: &Data,
    plan: &Arrangement,
    members: &[Op],
    o: &Options,
    prepared: Option<&Data>,
) -> Option<bool> {
    let (forced, slots) = coord::forced_covers(d);
    let locked = |s: Slot, id: Op| (slots & (1 << s) != 0 || forced.contains(id)) && d.at(s) != id;
    if plan.cells().any(|(s, id)| id != CURRENT && locked(s, id)) {
        return Some(false);
    }
    let projected;
    let state = if let Some(state) = prepared {
        state
    } else {
        projected = d.project(&[plan], &Transitions::new());
        &projected
    };
    if members.iter().any(|&id| !state.has(id)) {
        return Some(false);
    }
    let mut trial = state.project(&[], &Transitions::new());
    let mut result = Arrangement::default();
    ordinary::get_resting_plan(&mut trial, members, &mut vec![], &mut result, o);
    if result.is_empty() {
        return None;
    }
    for (r, row) in ordinary::reorder(&mut trial, &result, &Options::default()).0 {
        result.insert(r, row);
    }
    let protected = d.claims.busy.union(d.claims.reserved).union(o.names);
    if plan.cells().chain(result.cells()).any(|(s, id)| {
        id != CURRENT && (o.slots & (1 << s) != 0 || protected.contains(id) || locked(s, id))
    }) {
        return Some(false);
    }
    let admitted = state.project(&[&result], &Transitions::new());
    let recalled: OpSet = d
        .order
        .iter()
        .copied()
        .filter(|&id| {
            let s = d.spec(id);
            s.high() && !s.dorm() && d.pos(id) != s.home && admitted.pos(id) == s.home
        })
        .collect();
    Some(recalled.is_empty() || coord::can_sustain(d, &admitted, recalled, members, o))
}
