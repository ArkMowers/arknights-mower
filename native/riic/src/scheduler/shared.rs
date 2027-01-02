//! Group followers and fixed-primary swaps from mowerSharedGroups.ts.
//! Changing bindings does not change a slot's identity or the order of its candidates.

use super::data::{Data, Transitions};
use crate::{
    arrangement::{Arrangement, OpSet},
    matching::ordered_match,
    model::{CURRENT, FREE, Group, NONE, Op, Slot, WIDTH, dorm, room, slot},
};
use indexmap::{IndexMap, IndexSet};
use smallvec::{SmallVec, smallvec};

pub(super) fn binding_slots(d: &Data, changes: &Transitions) -> u128 {
    changes.iter().fold(0, |mask, (&g, _)| {
        mask | d.rules.group_followers.get(g).copied().unwrap_or_default()
    })
}

/// Registration follows the home slots, including when two groups change at once.
pub(super) fn followers(d: &Data, mut slots: u128) -> impl Iterator<Item = Op> + '_ {
    std::iter::from_fn(move || {
        if slots == 0 {
            return None;
        }
        let s = slots.trailing_zeros() as usize;
        slots &= slots - 1;
        Some(d.rules.primary[s])
    })
}

/// mowerArrangementGroupTransitions
pub fn transitions(d: &Data, plan: &Arrangement) -> Transitions {
    let mut changes = Transitions::new();
    if plan.is_empty() {
        return changes;
    }
    for (s, name) in plan.cells() {
        let owner = d.rules.primary[s];
        if !d.has(owner) || name >= CURRENT {
            continue;
        }
        let g = d.group(owner);
        let spec = d.spec(owner);
        if g == 0
            || !spec.anchor()
            || spec.multi() && !working_assignments(d, &[owner], plan).is_empty()
        {
            continue;
        }
        if name == owner {
            if !spec.multi() || d.group_resting(g) {
                changes.insert(g, false);
            }
        } else if d.replacements(owner).contains(&name) {
            changes.insert_if_absent(g, true);
        }
    }
    if !d.rules.has_workaholic_group {
        return changes;
    }
    for (&g, &resting) in d.shifts.iter() {
        if !resting || !d.workaholic_group(g) {
            continue;
        }
        let members = d.rules.members[g]
            .iter()
            .copied()
            .filter(|&id| !d.spec(id).multi());
        let returning = members
            .clone()
            .any(|id| !d.spec(id).dorm() && plan.get(d.spec(id).home) == id);
        if returning
            && members.clone().all(|id| {
                let s = d.spec(id).home;
                let target = plan.get(s);
                target == id || matches!(target, NONE | CURRENT) && d.pos(id) == s
            })
        {
            changes.insert(g, false);
        }
    }
    changes
}

/// completeMowerWorkaholicGroupReturn
pub fn complete_return(d: &Data, plan: &mut Arrangement) {
    if !d.rules.has_workaholic_group {
        return;
    }
    let groups: IndexSet<_> = plan
        .cells()
        .filter_map(|(s, id)| {
            if dorm(room(s)) || !d.has(id) || d.spec(id).multi() || d.spec(id).home != s {
                return None;
            }
            let g = d.group(id);
            (g != 0 && d.group_resting(g) && d.workaholic_group(g)).then_some(g)
        })
        .collect();
    for g in groups {
        for &id in &d.rules.members[g] {
            let s = d.spec(id).home;
            if !d.spec(id).multi() && matches!(plan.get(s), NONE | CURRENT) && d.pos(id) != s {
                plan.set(s, id, d.rules.sizes[room(s)]);
            }
        }
    }
}

pub(crate) fn active_bindings<'a>(
    d: &'a Data,
    op: Op,
    changes: &'a Transitions,
) -> impl Iterator<Item = Group> + 'a {
    d.spec(op)
        .bindings
        .iter()
        .map(|b| b.group)
        .filter(move |&g| {
            g != 0
                && changes
                    .get(&g)
                    .copied()
                    .unwrap_or_else(|| d.group_resting(g))
        })
}

/// Short-circuit mowerRestingBindingGroups when only presence matters.
pub fn has_resting_binding(d: &Data, op: Op, changes: &Transitions) -> bool {
    active_bindings(d, op, changes).next().is_some()
}

/// mowerRestingBindingGroups
pub fn resting_bindings(d: &Data, op: Op, changes: &Transitions) -> Vec<Group> {
    active_bindings(d, op, changes).collect()
}

/// mowerSharedReplacements. Keep the first active binding's candidate order.
pub fn replacements(d: &Data, op: Op, groups: &[Group]) -> Vec<Op> {
    replacement_iter(d, op, groups).collect()
}

pub(crate) fn replacement_iter<'a>(
    d: &'a Data,
    op: Op,
    groups: &'a [Group],
) -> impl Iterator<Item = Op> + Clone + 'a {
    let spec = d.spec(op);
    let (first, rest) = match groups.split_first() {
        Some((&g, rest)) => (spec.candidates(g), rest),
        None => (d.replacements(op), &[][..]),
    };
    first
        .iter()
        .copied()
        .filter(move |id| rest.iter().all(|&g| spec.candidates(g).contains(id)))
}

/// mowerSameGroupPrimaryReplacement
pub fn same_primary(d: &Data, owner: Op, cover: Op, group: Option<Group>) -> bool {
    if owner == cover
        || !d.has(owner)
        || !d.has(cover)
        || !d.spec(owner).high()
        || !d.spec(cover).high()
    {
        return false;
    }
    if group.is_none() && d.spec(owner).multi() {
        let changes = Transitions::new();
        let mut bindings = active_bindings(d, owner, &changes).peekable();
        if bindings.peek().is_some() {
            return bindings.any(|g| same_primary(d, owner, cover, Some(g)));
        }
    }
    let g = group.unwrap_or_else(|| d.group(owner));
    g != 0
        && (if d.spec(cover).multi() {
            d.spec(cover).bound(g)
        } else {
            d.group(cover) == g
        })
        && d.spec(owner).candidates(g).contains(&cover)
}

/// mowerWorkingReplacementAssignments
pub fn working_assignments(d: &Data, names: &[Op], plan: &Arrangement) -> IndexMap<Op, Op> {
    if !names.iter().any(|&id| d.rules.primary_covers.contains(id)) {
        return IndexMap::new();
    }
    let departing: OpSet = names.iter().copied().collect();
    let mut sources = SmallVec::<[(Slot, Op); 8]>::new();
    let mut record = |s: Slot, id: Op| {
        let owner = d.rules.primary[s];
        if !d.has(owner) || departing.contains(owner) {
            return;
        }
        if let Some((_, old)) = sources.iter_mut().find(|(p, _)| *p == s) {
            *old = id;
        } else {
            sources.push((s, id));
        }
    };
    for &id in names {
        if !d.has(id) || !d.working(id) {
            continue;
        }
        let s = d.pos(id);
        if matches!(plan.get(s), NONE | CURRENT) || plan.get(s) == id {
            record(s, id);
        }
    }
    for (s, id) in plan.cells() {
        if !dorm(room(s)) && departing.contains(id) {
            record(s, id);
        }
    }
    let mut assignments = IndexMap::new();
    for (s, id) in sources {
        if !d.has(id) || d.spec(id).home == s {
            continue;
        }
        let owner = d.rules.primary[s];
        let eligible = if d.spec(owner).multi() {
            d.spec(owner)
                .bindings
                .iter()
                .any(|b| same_primary(d, owner, id, Some(b.group)))
        } else {
            same_primary(d, owner, id, None)
        };
        if eligible {
            assignments.insert(owner, id);
        }
    }
    assignments
}

/// mowerWorkingReplacementBlocked
pub fn working_blocked(
    d: &Data,
    names: &[Op],
    plan: &Arrangement,
    request: Option<&[Group]>,
) -> bool {
    if d.rules.primary_covers.is_empty() || names.is_empty() {
        return false;
    }
    let groups;
    let request = match request {
        Some(value) => value,
        None => {
            groups = d.request_groups(names);
            &groups
        }
    };
    working_assignments(d, names, plan)
        .into_iter()
        .any(|(owner, id)| {
            !d.spec(id).multi()
                || d.spec(id).anchor() && request.contains(&d.group(id))
                || plan
                    .cells()
                    .any(|(s, x)| x == id && s != d.spec(owner).home)
        })
}

/// normalizeMowerSharedArrangement. Publish the edits only after every
/// unmanaged destination has been excluded and all followers have covers.
pub fn normalize(d: &Data, plan: &mut Arrangement, changes: &Transitions, explicit: u128) -> bool {
    if changes.is_empty() && plan.is_empty() {
        return true;
    }
    if !d.rules.primary_covers.is_empty() && changes.values().any(|&v| v) {
        let groups: SmallVec<[Group; 4]> = changes
            .iter()
            .filter_map(|(&g, &v)| v.then_some(g))
            .collect();
        let shifting: SmallVec<[Op; 16]> = groups
            .iter()
            .flat_map(|&g| d.rules.members[g].iter().copied())
            .collect();
        if working_blocked(d, &shifting, plan, Some(&groups)) {
            return false;
        }
    }
    if d.rules.follower_slots == 0 {
        return true;
    }
    // Current is a managed cell too. Missing cells and explicit overrides are not.
    let mut managed = binding_slots(d, changes) & !explicit;
    let unbound = d.rules.follower_slots & !(managed | explicit);
    if unbound != 0 {
        for (r, row) in plan.rows() {
            let start = slot(r, 0);
            let mut homes = unbound & (((1u128 << row.len().min(WIDTH)) - 1) << start);
            while homes != 0 {
                let s = homes.trailing_zeros() as usize;
                if row[s - start] != NONE {
                    managed |= 1 << s;
                }
                homes &= homes - 1;
            }
        }
    }
    if managed == 0 {
        return true;
    }
    let followers: SmallVec<[Op; 8]> = followers(d, managed).collect();
    let mut reserved = d.claims.reserved;
    for (s, id) in plan.cells() {
        if managed & (1 << s) == 0 {
            reserved.insert(id);
        }
    }
    let departing: OpSet = followers
        .iter()
        .copied()
        .filter(|&id| d.pos(id) == d.spec(id).home && has_resting_binding(d, id, changes))
        .collect();
    let mut edits = SmallVec::<[(Op, Op); 8]>::new();
    let mut rows = SmallVec::<[(Op, SmallVec<[Op; 4]>); 8]>::new();
    for id in followers {
        let spec = d.spec(id);
        let groups: SmallVec<[Group; 4]> = active_bindings(d, id, changes).collect();
        let s = spec.home;
        let target = plan.get(s);
        let actual = d.at(s);
        let changed = spec
            .bindings
            .iter()
            .any(|b| b.group != 0 && changes.contains_key(&b.group));
        let personal = spec.independent()
            && (d.resting(id) || d.bed_index(id).is_some())
            && (changed || target != id);
        if groups.is_empty() && !personal {
            if changed {
                edits.push((id, id));
            }
            continue;
        }
        let covers: SmallVec<[Op; 4]> = replacement_iter(d, id, &groups).collect();
        if covers.is_empty() {
            return false;
        }
        if spec.dorm() && covers.contains(&FREE) {
            let desired = if target != NONE && target != CURRENT && target != id {
                target
            } else if actual != NONE
                && actual != id
                && !plan.cells().any(|(pos, n)| n == actual && pos != s)
            {
                actual
            } else {
                FREE
            };
            if desired >= CURRENT {
                edits.push((id, desired));
            } else {
                if reserved.contains(desired)
                    || d.claims.excluded.contains(desired) && d.has(desired) && d.working(desired)
                {
                    return false;
                }
                rows.push((id, smallvec![desired]));
            }
            continue;
        }
        let mut seen = OpSet::default();
        let allowed = [actual, target]
            .into_iter()
            .chain(covers.iter().copied())
            .filter(|&cover| {
                if !seen.insert(cover)
                    || !covers.contains(&cover)
                    || reserved.contains(cover)
                    || d.claims.excluded.contains(cover)
                    || !d.has(cover)
                {
                    return false;
                }
                let pos = d.pos(cover);
                let released = plan.get(pos);
                actual == cover
                    || pos == NONE
                    || d.resting(cover) && !d.dorm_replacement(cover, pos)
                    || !matches!(released, NONE | CURRENT) && released != cover
                    || (departing.contains(cover) || plan.contains(cover))
                        && groups.iter().any(|&g| same_primary(d, id, cover, Some(g)))
            })
            .collect();
        rows.push((id, allowed));
    }
    // The ordered matcher takes the first unused cover before displacing
    // any earlier assignment. Keep this common path entirely on the stack.
    let fixed = edits.len();
    let mut used = OpSet::default();
    for (owner, options) in &rows {
        if options.is_empty() {
            return false;
        }
        if let Some(&first) = options.iter().find(|&&n| used.insert(n)) {
            edits.push((*owner, first));
        } else {
            let Some(matched) = ordered_match(&rows, false) else {
                return false;
            };
            edits.truncate(fixed);
            edits.extend(matched);
            break;
        }
    }
    for (id, target) in edits {
        let s = d.spec(id).home;
        let value = if d.at(s) == target { CURRENT } else { target };
        if value != CURRENT || plan.has(room(s)) {
            plan.set(s, value, d.rules.sizes[room(s)]);
        }
    }
    plan.strip();
    true
}
