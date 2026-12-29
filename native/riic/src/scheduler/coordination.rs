//! Replacement handoffs and recovery dependencies from
//! mowerReplacementCoordination.ts and mowerUrgentRecovery.ts (MIT).
use super::{
    data::{Data, Transitions},
    ordinary::Options,
    requests, shared,
    task::{T, Task},
};
use crate::{
    arrangement::{Arrangement, OpSet},
    matching::ordered_match,
    model::*,
};
use indexmap::IndexMap;
use smallvec::SmallVec;

mod forecast;
mod reservations;
#[cfg(test)]
mod tests;
pub use forecast::{can_sustain, mood_admissible, recall_ready};
pub use requests::forced as forced_work;
pub(crate) use reservations::reserved_by;
pub use reservations::{forced_covers, pending_supporters, reservations, urgent_blocked};

pub fn held(d: &Data, g: Group) -> bool {
    requests::held(d, g, true)
}

pub fn covers(d: &Data, owner: Op, request: &[Op]) -> Vec<Op> {
    cover_list(d, owner, &d.request_groups(request)).into_vec()
}

// Every requested transition in a handoff is to rest. A direct test avoids
// allocating a transition map per candidate and retains binding order.
pub(super) fn resting_groups(d: &Data, owner: Op, requested: &[Group]) -> SmallVec<[Group; 4]> {
    d.spec(owner)
        .bindings
        .iter()
        .map(|b| b.group)
        .filter(|&g| g != 0 && (requested.contains(&g) || d.group_resting(g)))
        .collect()
}

pub(super) fn cover_list(d: &Data, owner: Op, requested: &[Group]) -> SmallVec<[Op; 8]> {
    if !d.spec(owner).multi() {
        return SmallVec::from_slice(d.replacements(owner));
    }
    let groups = resting_groups(d, owner, requested);
    shared::replacement_iter(d, owner, &groups).collect()
}

pub fn ranked(d: &Data, owner: Op, raw: &[Op]) -> Vec<Op> {
    d.rank_candidates(owner, raw).into_vec()
}

pub fn primary_replacement(d: &Data, owner: Op, cover: Op, request: &[Op]) -> bool {
    if !d.spec(owner).multi() {
        return shared::same_primary(d, owner, cover, Some(d.group(owner)));
    }
    resting_groups(d, owner, &d.request_groups(request))
        .into_iter()
        .any(|g| shared::same_primary(d, owner, cover, Some(g)))
}

fn slot_reserved(mask: u128, s: Slot) -> bool {
    s != NONE && mask & (1 << s) != 0
}

fn eligible(
    d: &Data,
    id: Op,
    owner: Op,
    o: &Options,
    request: &[Op],
    forced: OpSet,
    required: bool,
) -> bool {
    let pos = d.pos(id);
    d.has(id)
        && (!forced.contains(id) || pos == d.spec(owner).home)
        && !d.claims.busy.contains(id)
        && !o.names.contains(id)
        && !d.claims.reserved.contains(id)
        && !d.claims.excluded.contains(id)
        && !d.dorm_replacement(id, pos)
        && !slot_reserved(o.slots, pos)
        && (!(required || d.spec(id).high()) || primary_replacement(d, owner, id, request))
        && (d.spec(owner).dorm() || !d.replacement_exhausted(id, owner))
}

fn covered_owner(d: &Data, id: Op) -> Option<Op> {
    if !d.working(id) || room(d.pos(id)) == TRAIN {
        return None;
    }
    let owner = d.rules.primary[d.pos(id)];
    (d.has(owner) && owner != id && !d.working(owner) && !d.claims.busy.contains(owner))
        .then_some(owner)
}

/// Follow only confirmed same-group work swaps. A cycle of occupied slots
/// cannot manufacture an idle owner.
pub fn recall_owner(d: &Data, mut cover: Op, o: &Options) -> Option<Op> {
    let protected = d.claims.busy.union(d.claims.reserved).union(o.names);
    let original = cover;
    let mut visited = OpSet::default();
    while d.working(cover) && room(d.pos(cover)) != TRAIN {
        let pos = d.pos(cover);
        if !visited.insert(cover)
            || protected.contains(cover)
            || slot_reserved(o.slots, pos)
            || d.claims.reserved_beds.contains_key(&pos)
        {
            return None;
        }
        let owner = d.rules.primary[pos];
        if !d.has(owner)
            || owner == cover
            || protected.contains(owner)
            // A backup may replace the list while the old cover remains
            // in the slot. Only a direct return can rely on occupancy alone.
            || (cover != original || d.working(owner)) && !cover_list(d, owner, &[]).contains(&cover)
        {
            return None;
        }
        if !d.working(owner) {
            return Some(owner);
        }
        if !shared::same_primary(d, d.rules.primary[d.pos(owner)], owner, None) {
            return None;
        }
        cover = owner;
    }
    None
}

struct Handoff<'a> {
    d: &'a Data,
    o: &'a Options<'a>,
    request: &'a [Op],
    groups: SmallVec<[Group; 4]>,
    required: OpSet,
    forced: OpSet,
    seen: OpSet,
    rows: SmallVec<[(Op, SmallVec<[Op; 8]>); 8]>,
}
impl Handoff<'_> {
    fn visit(&mut self, id: Op) -> Option<()> {
        let d = self.d;
        if self.seen.contains(id)
            || !d.has(id)
            || !d.spec(id).high()
            || self.o.names.contains(id)
            || slot_reserved(self.o.slots, d.spec(id).home)
        {
            return Some(());
        }
        // Record the owner before visiting successors to close cycles in the
        // handoff graph while preserving the depth-first matching order.
        self.seen.insert(id);
        let raw = cover_list(d, id, &self.groups);
        if d.spec(id).dorm() && raw.contains(&FREE) {
            return Some(());
        }
        let row = self.rows.len();
        self.rows.push((id, SmallVec::new()));
        for cover in d.rank_candidates(id, &raw) {
            let required = self.required.contains(cover);
            if !eligible(d, cover, id, self.o, self.request, self.forced, required) {
                continue;
            }
            if d.working(cover) && !(required && d.pos(cover) == d.spec(cover).home) {
                let Some(occupant) = covered_owner(d, cover) else {
                    continue;
                };
                if slot_reserved(self.o.slots, d.spec(occupant).home)
                    || !cover_list(d, occupant, &self.groups).contains(&cover)
                {
                    continue;
                }
                self.visit(occupant)?;
            }
            self.rows[row].1.push(cover);
        }
        // Every non-free row must receive a distinct cover. Later visits
        // cannot add candidates to an already explored row.
        (!self.rows[row].1.is_empty()).then_some(())
    }
}

pub fn handoff(d: &Data, members: &[Op], o: &Options) -> Option<Arrangement> {
    let required = members.iter().copied().collect();
    let request = o.request_names.unwrap_or(members);
    let mut graph = Handoff {
        d,
        o,
        request,
        groups: d.request_groups(request),
        required,
        forced: forced_covers(d).0,
        seen: OpSet::default(),
        rows: SmallVec::new(),
    };
    for &id in members {
        graph.visit(id)?;
    }
    if members.iter().any(|&id| !graph.seen.contains(id)) {
        return None;
    }
    let mut rows = graph.rows;
    rows.sort_by_key(|&(id, _)| required.contains(id));
    let mut result = Arrangement::default();
    for (id, cover) in ordered_match(&rows, false)? {
        let s = d.spec(id).home;
        if !required.contains(id) && d.at(s) != cover {
            result.set(s, cover, d.rules.sizes[room(s)]);
        }
    }
    Some(result)
}

/// A newly activated explicit task can undo an apparent handoff. Evaluate
/// the projected roster against the occupants at the start of the move.
pub(super) fn restores_cover(d: &Data, projected: &Data, edit: &Arrangement) -> Option<bool> {
    let added = projected.select().ok()?.plans & !d.selection.plans;
    Some(d.plan.layers.iter().enumerate().any(|(i, layer)| {
        added & (1 << i) != 0
            && edit
                .cells()
                .any(|(s, n)| n != CURRENT && d.has(d.at(s)) && layer.task.get(s) == d.at(s))
    }))
}

pub fn preferred_restore(d: &Data, names: OpSet, slots: u128) -> Arrangement {
    let mut plan = Arrangement::default();
    let mut trial = None;
    loop {
        let mut changed = false;
        // A projection changes positions, never the order of owners. No
        // intersection of one-candidate bindings can yield a better cover.
        for &id in &d.rules.ranked_owners {
            let state = trial.as_ref().unwrap_or(d);
            let s = state.spec(id).home;
            if state.working(id)
                || names.contains(id)
                || state.claims.busy.contains(id)
                || slot_reserved(slots, s)
            {
                continue;
            }
            let current = state.at(s);
            let shared;
            let ordered = if state.spec(id).multi() {
                shared = cover_list(state, id, &[]);
                shared.as_slice()
            } else {
                state.replacements(id)
            };
            let Some(index) = ordered.iter().position(|&n| n == current) else {
                continue;
            };
            if index == 0 || names.contains(current) {
                continue;
            }
            let forced = forced_covers(state).0;
            if !eligible(state, current, id, &Options::default(), &[], forced, false) {
                continue;
            }
            let options = Options {
                slots,
                ..Options::default()
            };
            let preferred = ordered[..index].iter().copied().find(|&n| {
                !names.contains(n)
                    && eligible(state, n, id, &options, &[], forced, false)
                    && (state.pos(n) == NONE
                        || state.resting(n)
                            && state.candidate_mood(n).is_some_and(|m| {
                                m >= if state.spec(n).rest_full {
                                    state.spec(n).upper
                                } else {
                                    state.rescue(n)
                                }
                            }))
            });
            let Some(next) = preferred else {
                continue;
            };
            plan.set(s, next, state.rules.sizes[room(s)]);
            trial = Some(d.project(&[&plan], &Transitions::new()));
            changed = true;
        }
        if !changed {
            return plan;
        }
    }
}

/// The transitive closure includes all owners sharing a replacement and all
/// peers of their active groups. A follower can join several peer lists.
pub fn dependencies(d: &Data, seeds: &[Op]) -> OpSet {
    let mut names: OpSet = seeds.iter().copied().collect();
    if names.is_empty() {
        return names;
    }
    let mut expanded = OpSet::default();
    let followers: IndexMap<_, _> = d
        .rules
        .followers
        .iter()
        .map(|&id| (id, cover_list(d, id, &[])))
        .collect();
    loop {
        let previous = names;
        for &id in d.order.iter() {
            if expanded.contains(id) {
                continue;
            }
            let g = d.group(id);
            let peers = if g == 0 {
                &[][..]
            } else {
                d.rules.members[g].as_slice()
            };
            let choices = followers
                .get(&id)
                .map_or_else(|| d.replacements(id), |v| v.as_slice());
            if names.contains(id) || choices.iter().chain(peers).any(|&n| names.contains(n)) {
                expanded.insert(id);
                names.insert(id);
                names.extend(choices.iter().chain(peers).copied());
            }
        }
        if names == previous {
            return names;
        }
    }
}

pub fn recovery_members(d: &Data, names: &[Op], ordinary: bool) -> Vec<Op> {
    let groups = d.request_groups(names);
    let mut requested = Vec::new();
    if ordinary {
        for &g in &groups {
            requested.extend_from_slice(&d.rules.members[g]);
        }
        requested.extend_from_slice(names);
    } else {
        for &n in names {
            if !d.has(n) {
                continue;
            }
            let g = d.group(n);
            if g == 0 {
                requested.push(n)
            } else if groups.contains(&g) {
                requested.extend_from_slice(&d.rules.members[g]);
            }
        }
    }
    let mut seen = OpSet::default();
    requested.retain(|&n| {
        if !d.has(n) || !seen.insert(n) {
            return false;
        }
        let op = d.spec(n);
        if !op.high() {
            return ordinary && names.contains(&n);
        }
        !op.dorm()
            && !op.workaholic
            && (!ordinary || !op.standby() || names.contains(&n))
            && (!op.multi()
                || op.independent() && (!ordinary || names.contains(&n))
                || op.shift_group != 0 && groups.contains(&op.shift_group))
    });
    requested
}

pub fn fulfilled(d: &Data, names: &[Op], ordinary: bool) -> bool {
    let anchors = recovery_members(d, names, ordinary);
    !anchors.is_empty()
        && anchors.iter().all(|&id| {
            if !d.spec(id).high() {
                return d.resting(id) && d.at(d.pos(id)) == id;
            }
            d.resting(id)
                || !ordinary && d.is_standby(id)
                || d.pos(id) == NONE && (!ordinary || !d.obs(id).prediction) && d.observed_full(id)
        })
}
