//! Migration and return operations from mowerAlphaDorm.ts.
use super::{
    Arrangement, Bed, CURRENT, Data, FREE, NONE, Op, OpSet, Slot, Transitions, capacity::resident,
    compare, order, resting_key, room, shared, tier,
};
use crate::{
    model::SLOTS,
    scheduler::task::{T, Task},
};
use indexmap::{IndexMap, IndexSet};
use smallvec::SmallVec;

/// alphaDormResidents
pub fn residents(d: &Data) -> IndexMap<Slot, Op> {
    d.beds
        .iter()
        .filter(|b| !b.group)
        .map(|b| (b.position, resident(d, b)))
        .collect()
}

/// alphaRestoreDisplaced. Reservations accepted by earlier groups override a
/// later Free placeholder. Reconcile only affected future return/release rows.
pub fn restore_displaced(
    d: &mut Data,
    previous: &IndexMap<Slot, Op>,
    plan: &mut Arrangement,
    tasks: &mut Vec<Task>,
    admissions: &IndexMap<Slot, Op>,
) -> OpSet {
    let mut current = residents(d);
    for b in d.beds.iter().filter(|b| !b.group) {
        let s = b.position;
        let id = plan.get(s);
        if id == CURRENT || id == NONE && plan.row(room(s)).len() <= s % super::WIDTH {
            continue;
        }
        if matches!(id, NONE | FREE) && b.name != NONE && previous.get(&s) != Some(&b.name) {
            continue;
        }
        current.insert(s, if id == FREE { NONE } else { id });
    }
    current.extend(admissions.iter().map(|(&s, &id)| (s, id)));
    let retained: OpSet = current.values().copied().collect();
    let mut recall = IndexSet::new();
    for (&s, &id) in previous {
        if !d.has(id) || current.get(&s) == Some(&id) || retained.contains(id) {
            continue;
        }
        let spec = d.spec(id);
        let group = d.group(id);
        if !spec.high()
            || d.rules.sizes[room(spec.home)] == 0
            || spec.multi() && !spec.independent() && spec.shift_group == 0
            || group != 0 && !spec.anchor()
        {
            continue;
        }
        let members = if group != 0 {
            &d.rules.members[group][..]
        } else {
            std::slice::from_ref(&id)
        };
        let complete = group != 0 && d.has_mood(id) && d.mood(id) >= spec.upper;
        if (complete || spec.standby())
            && d.order.iter().copied().any(|other| {
                let anchor = d.spec(other);
                retained.contains(other)
                    && anchor.anchor()
                    && (spec.standby() && tier(d, other) <= 3
                        || !(d.has_mood(other) && d.mood(other) >= anchor.upper))
                    && (group == 0 || members.contains(&other))
            })
        {
            continue;
        }
        recall.extend(
            members
                .iter()
                .copied()
                .filter(|&op| op == id || !d.spec(op).independent()),
        );
    }
    let mut changes = shared::transitions(d, plan);
    for &id in &recall {
        if d.group(id) != 0 && (!d.spec(id).multi() || d.spec(id).shift_group != 0) {
            changes.insert(d.group(id), false);
        }
    }
    let mut recalled = OpSet::default();
    for id in recall {
        if d.spec(id).multi() && shared::has_resting_binding(d, id, &changes) {
            continue;
        }
        let home = d.spec(id).home;
        let dest = plan.get(home);
        if dest < CURRENT && dest != id || plan.cells().any(|(s, n)| n == id && s != home) {
            continue;
        }
        plan.set(home, id, d.rules.sizes[room(home)]);
        recalled.insert(id);
    }
    for bed in d
        .beds
        .iter_mut()
        .filter(|b| !b.group && recalled.contains(b.name))
    {
        let s = bed.position;
        if current.get(&s).is_some_and(|&n| recalled.contains(n)) {
            plan.set(s, FREE, d.rules.sizes[room(s)]);
        }
        bed.reset();
    }
    let changed = d
        .beds
        .iter()
        .filter(|b| !b.group && previous.get(&b.position) != current.get(&b.position))
        .fold(0u128, |mask, b| mask | (1 << b.position));
    tasks.retain_mut(|task| {
        if !matches!(task.kind, T::On | T::Release) {
            return true;
        }
        for (r, row) in &mut task.plan.0 {
            for (i, name) in row.iter_mut().enumerate() {
                if task.kind == T::On && recalled.contains(*name)
                    || task.kind == T::Release && changed & (1 << super::slot(*r, i)) != 0
                {
                    *name = CURRENT;
                }
            }
        }
        task.plan.strip();
        !task.plan.is_empty()
    });
    recalled
}

/// alphaCorrectGroupDorms
pub fn correct_group_dorms(d: &Data, plan: &mut Arrangement, positions: Option<u128>) {
    let mask = d.rules.fixed_dorm_groups & positions.unwrap_or(u128::MAX);
    if mask == 0 {
        return;
    }
    let changes = shared::transitions(d, plan);
    // The first registered owner determines group order, including groups
    // whose first owner works outside the dormitory.
    let mut seen = SmallVec::<[super::Group; 8]>::new();
    for &owner in &d.rules.owners {
        let group = d.group(owner);
        if group == 0 || seen.contains(&group) {
            continue;
        }
        seen.push(group);
        let members = d.rules.members[group]
            .iter()
            .copied()
            .filter(|&id| d.group(id) == group);
        let mut residents = members
            .clone()
            .filter(|&id| mask & (1 << d.spec(id).home) != 0)
            .peekable();
        if residents.peek().is_none() {
            continue;
        }
        let recalling = members.into_iter().any(|id| {
            let s = d.spec(id);
            !s.dorm() && !s.workaholic && plan.get(s.home) == id
        });
        let resting = changes
            .get(&group)
            .copied()
            .unwrap_or_else(|| d.group_resting(group))
            && !recalling;
        let mut edits = SmallVec::<[(Slot, Op); 4]>::new();
        for id in residents {
            let s = d.spec(id).home;
            let actual = d.at(s);
            let mut desired = id;
            if resting {
                if d.replacements(id).contains(&FREE) && id != d.plan.fia {
                    desired = if actual != NONE && actual != id {
                        actual
                    } else {
                        FREE
                    };
                } else {
                    let ordered;
                    let candidates = match d.replacements(id) {
                        [n] if *n == FREE
                            || d.has_mood(*n)
                                && d.spec(*n).limit
                                && d.mood(*n) >= d.spec(*n).upper =>
                        {
                            &[][..]
                        }
                        short if short.len() <= 1 => short,
                        _ => {
                            ordered = d.candidate_list(id);
                            &ordered[..]
                        }
                    };
                    let reserved: OpSet = plan
                        .cells()
                        .filter_map(|(p, n)| (p != s).then_some(n))
                        .chain(edits.iter().map(|&(_, n)| n))
                        .collect();
                    desired = std::iter::once(actual)
                        .filter(|n| candidates.contains(n))
                        .chain(candidates.iter().copied())
                        .find(|&n| {
                            d.has(n)
                                && !d.claims.excluded.contains(n)
                                && !reserved.contains(n)
                                && !d.claims.busy.contains(n)
                                && (!d.spec(n).high() || shared::same_primary(d, id, n, None))
                                && (actual == n
                                    || !d.dorm_replacement(n, d.pos(n))
                                        && (d.pos(n) == NONE || d.resting(n)))
                        })
                        .unwrap_or(id);
                }
            }
            edits.push((s, desired));
        }
        for (s, name) in edits {
            let actual = d.at(s);
            if !plan.has(room(s)) && actual == name {
                continue;
            }
            plan.set(
                s,
                if actual == name { CURRENT } else { name },
                d.rules.sizes[room(s)],
            );
        }
    }
    plan.strip();
}

fn native_return(d: &Data, plan: &mut Arrangement, names: &[Op]) {
    for &id in names {
        if !d.has(id) {
            continue;
        }
        let s = d.spec(id).home;
        if s == NONE || d.rules.sizes[room(s)] == 0 {
            continue;
        }
        let row = plan.entry(room(s), d.rules.sizes[room(s)]);
        if let Some(x) = row.get_mut(s % super::WIDTH)
            && (*x == CURRENT || *x == id)
        {
            *x = id;
        }
    }
}

const BEDS: usize = 4 * super::WIDTH;

struct Assignments<'a> {
    by_slot: [Option<&'a Bed>; SLOTS],
    dropped: SmallVec<[Op; 4]>,
    protected: OpSet,
}

impl Assignments<'_> {
    // A trial that recalls another group must not invalidate recovery evidence.
    fn clear_moved(&self, d: &mut Data) {
        for id in self.protected.ids() {
            if self.by_slot[d.pos(id)].is_none_or(|b| b.name != id) {
                d.clear_recovery(id);
            }
        }
    }
}

/// alphaRecoveryAssignments
fn assignments<'a>(
    d: &Data,
    beds: &[Slot],
    candidates: &'a [Bed],
    preserve: bool,
) -> Assignments<'a> {
    let protected: OpSet = candidates
        .iter()
        .filter_map(|b| {
            let s = d.obs(b.name).recovery_slot;
            (s != NONE && s == d.pos(b.name)).then_some(b.name)
        })
        .collect();
    let mut kept: SmallVec<[usize; BEDS]> = (0..candidates.len().min(beds.len())).collect();
    for (i, b) in candidates.iter().enumerate().skip(beds.len()) {
        if protected.contains(b.name)
            && let Some(j) = kept.iter_mut().rev().find(|j| {
                let op = candidates[**j].name;
                !protected.contains(op) && tier(d, b.name) <= tier(d, op)
            })
        {
            *j = i;
        }
    }
    kept.sort_unstable();
    let mut available = SmallVec::<[Slot; BEDS]>::from_slice(beds);
    let mut by_slot = [None; SLOTS];
    let mut done = OpSet::default();
    for stage in (if preserve { 0 } else { 2 })..=2 {
        for &i in &kept {
            let b = &candidates[i];
            if done.contains(b.name) {
                continue;
            }
            let dest = match stage {
                0 if protected.contains(b.name) => {
                    let s = d.pos(b.name);
                    available
                        .iter()
                        .position(|&p| p == s)
                        .or_else(|| available.iter().position(|&p| room(p) == room(s)))
                }
                1 => available.iter().position(|&s| s == b.position),
                2 => (!available.is_empty()).then_some(0),
                _ => None,
            };
            if let Some(j) = dest {
                by_slot[available.remove(j)] = Some(b);
                done.insert(b.name);
            }
        }
    }
    let dropped = candidates
        .iter()
        .map(|b| b.name)
        .filter(|&id| !done.contains(id))
        .collect();
    Assignments {
        by_slot,
        dropped,
        protected,
    }
}

/// alphaRebalanceDorms. A changed bed order invalidates a moved resident's
/// completion time. The same slot retains the observed deadline.
pub fn rebalance(
    d: &mut Data,
    previous: &[Bed],
    reserved: OpSet,
    slots: u128,
    reorder: bool,
) -> Result<Arrangement, String> {
    let mut plan = Arrangement::default();
    let mut locked = slots;
    for b in &d.beds {
        if b.group {
            let actual = d.at(b.position);
            if reorder || actual != NONE && d.recovery_bed(b, actual) {
                locked |= 1 << b.position;
            }
        } else if reorder && reserved.contains(b.name) {
            locked |= 1 << b.position;
        }
    }
    if reorder {
        for &s in d.claims.reserved_beds.keys() {
            locked |= 1 << s;
        }
    }
    let mut seen = reserved;
    let mut mask = locked;
    while mask != 0 {
        seen.insert(d.at(mask.trailing_zeros() as usize));
        mask &= mask - 1;
    }
    let mut candidates: SmallVec<[Bed; BEDS]> = previous
        .iter()
        .copied()
        .filter(|b| d.has(b.name) && seen.insert(b.name))
        .collect();
    if candidates.is_empty() {
        return Ok(plan);
    }
    candidates.sort_by(|a, b| compare(resting_key(d, a.name), resting_key(d, b.name)));
    let mut ordered = if reorder {
        order(d, &[])
    } else {
        (0..d.beds.len()).collect()
    };
    ordered.retain(|&i| {
        let b = &d.beds[i];
        !b.group && d.effective_free(b, &[], &[]) && locked & (1 << b.position) == 0
    });
    let beds: SmallVec<[Slot; BEDS]> = ordered.iter().map(|&i| d.beds[i].position).collect();
    let assigned = assignments(d, &beds, &candidates, !reorder);
    assigned.clear_moved(d);
    for &name in &assigned.dropped {
        if !d.spec(name).high() {
            continue;
        }
        let group = d.group(name);
        let recalling = if group != 0 {
            d.members(group)
        } else {
            vec![name]
        };
        if recalling.iter().any(|&id| {
            reserved.contains(id) || d.spec(id).home != NONE && slots & (1 << d.spec(id).home) != 0
        }) {
            return Err("宿舍迁移召回与已确认换人冲突，暂缓切表".into());
        }
        native_return(d, &mut plan, &recalling);
    }
    for i in ordered {
        let s = d.beds[i].position;
        if let Some(b) = assigned.by_slot[s] {
            if d.at(s) != b.name {
                plan.set(s, b.name, d.rules.sizes[room(s)]);
            }
            d.beds[i].name = b.name;
            d.beds[i].time = if reorder && s != b.position {
                None
            } else {
                b.time
            };
        }
    }
    for b in &candidates {
        let s = b.position;
        if assigned.by_slot[s].is_none()
            && locked & (1 << s) == 0
            && s % super::WIDTH < d.rules.sizes[room(s)]
        {
            plan.set(
                s,
                if beds.contains(&s) {
                    FREE
                } else {
                    d.rules.primary[s]
                },
                d.rules.sizes[room(s)],
            );
        }
    }
    for b in &mut d.beds {
        if !b.group && assigned.by_slot[b.position].is_none() && locked & (1 << b.position) == 0 {
            b.reset();
        }
    }
    plan.strip();
    Ok(plan)
}

fn closing_beds<'a>(d: &'a Data, plan: &'a Arrangement) -> impl Iterator<Item = Slot> + 'a {
    let mask = d.rules.auto_free;
    plan.cells().filter_map(move |(s, id)| {
        (mask & (1 << s) != 0 && id < CURRENT && d.rules.primary[s] == id).then_some(s)
    })
}

/// A native return closes a temporary bed only at its owner's position.
pub fn closes_beds(d: &Data, plan: &Arrangement) -> bool {
    d.rules.auto_free != 0 && closing_beds(d, plan).next().is_some()
}

/// alphaRebalanceClosingDorms. Recompute available beds until recalling a
/// displaced group no longer closes another temporary bed.
pub fn rebalance_closing(
    d: &mut Data,
    plan: &mut Arrangement,
    initial: &[Op],
    preview: bool,
) -> Vec<Op> {
    let mut closing = closing_beds(d, plan).fold(0u128, |m, s| m | (1 << s));
    if closing == 0 {
        let mut seen = OpSet::default();
        return initial
            .iter()
            .copied()
            .filter(|&id| seen.insert(id))
            .collect();
    }
    let mut recalled = Vec::with_capacity(initial.len());
    for &id in initial {
        if !recalled.contains(&id) {
            recalled.push(id);
        }
    }
    let mut projection;
    let d = if preview {
        projection = d.project(&[], &Transitions::new());
        &mut projection
    } else {
        d
    };
    let mut inactive: SmallVec<[super::Group; 8]> = recalled
        .iter()
        .map(|&id| d.group(id))
        .filter(|&g| g != 0)
        .collect();
    // During a recall cascade the observations and resting keys stay fixed.
    // An additional inactive group only removes candidates from this order.
    let mut seen = OpSet::default();
    let mut candidates: SmallVec<[Bed; BEDS]> = d
        .beds
        .iter()
        .copied()
        .filter(|b| {
            !b.group
                && d.has(b.name)
                && !recalled.contains(&b.name)
                && !inactive.contains(&d.group(b.name))
                && seen.insert(b.name)
        })
        .collect();
    candidates.sort_by(|a, b| compare(resting_key(d, a.name), resting_key(d, b.name)));
    let assigned = loop {
        let beds: SmallVec<[Slot; BEDS]> = d
            .beds
            .iter()
            .filter(|b| {
                !b.group && closing & (1 << b.position) == 0 && d.effective_free(b, &inactive, &[])
            })
            .map(|b| b.position)
            .collect();
        let trial = assignments(d, &beds, &candidates, true);
        let before = inactive.len();
        for &name in &trial.dropped {
            let g = d.group(name);
            if !d.spec(name).high() || g == 0 || inactive.contains(&g) {
                continue;
            }
            let members = d.members(g);
            inactive.push(g);
            native_return(d, plan, &members);
            for id in members {
                if !recalled.contains(&id) {
                    recalled.push(id);
                }
                let s = d.spec(id).home;
                if s != NONE && d.rules.auto_free & (1 << s) != 0 {
                    closing |= 1 << s;
                }
            }
        }
        if inactive.len() == before {
            break trial;
        }
        candidates.retain(|b| !inactive.contains(&d.group(b.name)));
    };
    if !preview {
        assigned.clear_moved(d);
    }
    for i in 0..d.beds.len() {
        let bed = d.beds[i];
        if bed.group {
            continue;
        }
        let s = bed.position;
        if closing & (1 << s) != 0 {
            if !preview {
                d.beds[i].reset();
            }
            continue;
        }
        let next = assigned.by_slot[s];
        let desired = next.map_or(NONE, |b| b.name);
        if bed.name != desired {
            plan.set(
                s,
                if desired == NONE { FREE } else { desired },
                d.rules.sizes[room(s)],
            );
        }
        if !preview {
            d.beds[i].name = desired;
            d.beds[i].time = next.and_then(|b| b.time);
        }
    }
    recalled
}

#[cfg(test)]
#[test]
fn closing_preview_keeps_recovery_evidence_until_the_move_is_committed() {
    let mut d = Data::new(std::sync::Arc::new(
        crate::plan::tests::fixture("21trade-3proviso").unwrap(),
    ));
    let s = d
        .beds
        .iter()
        .find(|b| !b.group && b.auto_free)
        .unwrap()
        .position;
    let owner = d.rules.primary[s];
    let id = d
        .order
        .iter()
        .copied()
        .find(|&id| d.spec(id).anchor() && d.group(id) != d.group(owner))
        .unwrap();
    d.set_position(id, s);
    d.obs_mut(id).recovery_slot = s;
    let bed = d.beds.iter_mut().find(|b| b.position == s).unwrap();
    bed.name = id;
    bed.time = Some(42);
    let original = d.beds.clone();
    let mut plan = Arrangement::default();
    plan.set(s, owner, d.rules.sizes[room(s)]);
    let mut preview = plan.clone();
    assert_eq!(
        rebalance_closing(&mut d, &mut preview, &[owner, owner], true),
        [owner]
    );
    assert_eq!(d.beds, original);
    assert_eq!(d.obs(id).recovery_slot, s);
    assert_eq!(
        rebalance_closing(&mut d, &mut plan, &[owner, owner], false),
        [owner]
    );
    assert_eq!(plan, preview);
    let moved = d.beds.iter().find(|b| b.name == id).unwrap();
    assert_ne!(moved.position, s);
    assert_eq!(moved.time, Some(42));
    assert_eq!(d.obs(id).recovery_slot, NONE);
}
