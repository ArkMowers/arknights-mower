//! A trial can release a cover's bed but cannot publish the new binding.
//! Merge the selected covers and beds together only after all required
//! admissions succeeded. Earlier admissions survive a later Free placeholder.
use super::*;
use crate::matching::ordered_match;
use smallvec::{SmallVec, smallvec};
use std::sync::Arc;

/// The TS finally block restores shifts and follower bindings. It intentionally
/// does not reinstate obsolete recovery evidence cleared by the transition.
struct TrialGroups<'a> {
    d: &'a mut Data,
    undo: Option<(crate::scheduler::data::ShiftState, Arc<Vec<Group>>)>,
}

impl<'a> TrialGroups<'a> {
    fn new(d: &'a mut Data, changes: &Transitions) -> Self {
        let touches_binding = d.rules.followers.iter().any(|&id| {
            d.spec(id)
                .bindings
                .iter()
                .any(|b| changes.contains_key(&b.group))
        });
        let undo = touches_binding.then(|| (d.shifts.clone(), d.groups.clone()));
        let trial = Self { d, undo };
        if touches_binding {
            trial.d.commit(changes);
        }
        trial
    }
}

impl Drop for TrialGroups<'_> {
    fn drop(&mut self) {
        if let Some((shifts, groups)) = self.undo.take() {
            self.d.shifts = shifts;
            self.d.groups = groups;
        }
    }
}

pub fn get_resting_plan(
    d: &mut Data,
    names: &[Op],
    existing: &mut Vec<Op>,
    plan: &mut Arrangement,
    o: &Options,
) -> bool {
    let Some(request) = o.request_names else {
        return attempt(d, names, existing, plan, o, &mut IndexMap::new());
    };
    let mut expanded = names.to_vec();
    for g in d.request_groups(request) {
        for &id in &d.rules.members[g] {
            if !expanded.contains(&id) {
                expanded.push(id);
            }
        }
    }
    attempt(d, &expanded, existing, plan, o, &mut IndexMap::new())
}

pub(super) fn attempt(
    d: &mut Data,
    names: &[Op],
    existing: &mut Vec<Op>,
    plan: &mut Arrangement,
    o: &Options,
    admissions: &mut IndexMap<Slot, Op>,
) -> bool {
    if names.iter().any(|&id| !d.has(id)) {
        return false;
    }
    let groups = d.request_groups(o.request_names.unwrap_or(names));
    let (reserved, slots) = o.protected(d);
    if groups.iter().any(|&g| coordination::forced_work(d, g))
        || names
            .iter()
            .any(|&id| d.claims.reserved.contains(id) || reserved.contains(id))
        || shared::working_blocked(d, names, plan, Some(&groups))
    {
        return false;
    }
    let mut changes = shared::transitions(d, plan);
    for g in groups {
        changes.insert(g, true);
    }
    let trial = TrialGroups::new(d, &changes);
    let view = &*trial.d;

    let mut agents = SmallVec::<[Op; 16]>::from_slice(names);
    agents.sort_by(|&a, &b| {
        let key = |id: Op| {
            (
                view.spec(id).dorm(),
                !view.rules.fia_targets.contains(&id),
                matches!(room(view.pos(id)), FACTORY | TRAIN),
            )
        };
        key(a).cmp(&key(b)).then_with(|| {
            (view.current_mood(a) - view.spec(a).lower)
                .total_cmp(&(view.current_mood(b) - view.spec(b).lower))
        })
    });
    let mut rows: SmallVec<[(Op, SmallVec<[Op; 8]>); 8]> =
        shared::working_assignments(view, names, plan)
            .into_iter()
            .filter(|&(_, n)| view.spec(n).multi())
            .map(|(id, n)| (id, smallvec![n]))
            .collect();
    let mut superseded = OpSet::default();
    for &id in &view.rules.followers {
        let owner = view.spec(id);
        let previous = plan.get(owner.home);
        if previous < CURRENT
            && owner
                .bindings
                .iter()
                .any(|b| changes.contains_key(&b.group))
            && !{
                let active: SmallVec<[Group; 4]> =
                    shared::active_bindings(view, id, &changes).collect();
                shared::replacement_iter(view, id, &active).any(|n| n == previous)
            }
        {
            superseded.insert(previous);
        }
    }
    let mut next = Arrangement::default();
    for &id in &agents {
        let owner = view.spec(id);
        let s = owner.home;
        if s == NONE {
            return false;
        }
        if !owner.multi() && view.bed_index(id).is_some() {
            continue;
        }
        let active: SmallVec<[Group; 4]> = if owner.multi() {
            shared::active_bindings(view, id, &changes).collect()
        } else {
            SmallVec::new()
        };
        let raw: SmallVec<[Op; 8]> = shared::replacement_iter(view, id, &active).collect();
        if owner.dorm() && view.group(id) != 0 && raw.contains(&FREE) {
            let resident = view
                .beds
                .iter()
                .find(|b| !b.group && b.position == s)
                .map_or(NONE, |b| b.name);
            let desired = if owner.multi() && resident != NONE && resident != id {
                resident
            } else {
                FREE
            };
            next.set(s, desired, view.rules.sizes[room(s)]);
            continue;
        }
        let mut candidates = view.rank_candidates(id, &raw);
        candidates.retain(|&mut cover| {
            if !view.has(cover) {
                return false;
            }
            let pos = view.pos(cover);
            let here = pos == s;
            let same = if owner.multi() {
                active
                    .iter()
                    .any(|&g| shared::same_primary(view, id, cover, Some(g)))
            } else {
                shared::same_primary(view, id, cover, None)
            };
            let moving = same && agents.contains(&cover);
            let departing = moving && pos == view.spec(cover).home;
            (!view.working(cover) || here || departing)
                && (owner.dorm() || here || !view.replacement_exhausted(cover, id))
                && !view.claims.excluded.contains(cover)
                && !reserved.contains(cover)
                && !view.claims.reserved.contains(cover)
                && !view.claims.busy.contains(cover)
                && (!existing.contains(&cover)
                    || superseded.contains(cover)
                    || plan.get(s) == cover)
                && (!view.dorm_replacement(cover, pos) || here || departing)
                && (owner.dorm() || room(pos) != room(s) || moving || here)
        });
        if let Some((_, options)) = rows.iter_mut().find(|(n, _)| *n == id) {
            *options = candidates;
        } else {
            rows.push((id, candidates));
        }
    }
    let Some(matched) = ordered_match(&rows, false) else {
        return false;
    };
    let mut assigned = OpSet::default();
    for &(id, cover) in &matched {
        assigned.insert(cover);
        let s = view.spec(id).home;
        if !names.contains(&id) && view.pos(cover) == s {
            continue;
        }
        next.set(s, cover, view.rules.sizes[room(s)]);
    }
    let mut combined = plan.clone();
    combined.overlay(&next, &view.rules.sizes);
    if !shared::normalize(view, &mut combined, &changes, 0) {
        return false;
    }
    if !view.rules.followers.is_empty() {
        for (r, row) in combined.rows() {
            next.insert(r, row.iter().copied());
        }
    }
    assigned.extend(next.names());
    assigned.extend(admissions.values().copied());
    agents.retain(|&mut id| {
        !view.spec(id).workaholic
            && !view.spec(id).dorm()
            && !assigned.contains(id)
            && view.bed_index(id).is_none()
    });
    for (&s, &id) in admissions.iter() {
        if matches!(combined.get(s), NONE | CURRENT | FREE) {
            combined.set(s, id, view.rules.sizes[room(s)]);
        }
    }
    let active: SmallVec<[Group; 4]> = changes
        .iter()
        .filter_map(|(&g, &off)| off.then_some(g))
        .collect();
    let mut projection = view.project(&[&combined], &Transitions::new());
    let Some(beds) = dorm::assign_group(
        &mut projection,
        &agents,
        &active,
        &combined,
        slots,
        &IndexMap::new(),
        &IndexMap::new(),
    ) else {
        return false;
    };

    drop(trial);
    for bed in beds {
        let actual = d
            .beds
            .iter_mut()
            .find(|b| !b.group && b.position == bed.position)
            .expect("admitted bed belongs to the same configuration");
        actual.name = bed.name;
        actual.time = bed.time;
        admissions.insert(bed.position, bed.name);
    }
    existing.retain(|&n| !superseded.contains(n));
    for (_, cover) in matched {
        if !existing.contains(&cover) {
            existing.push(cover);
        }
    }
    for (r, row) in next.0 {
        if !plan.has(r) {
            plan.insert(r, row);
            continue;
        }
        for (i, n) in row.into_iter().enumerate() {
            let s = slot(r, i);
            let owner = d.rules.primary[s];
            if n != CURRENT && (plan.get(s) == CURRENT || d.has(owner) && d.spec(owner).multi()) {
                plan.set(s, n, d.rules.sizes[r]);
            }
        }
    }
    true
}
