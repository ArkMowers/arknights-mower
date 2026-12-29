//! Corrections refresh observed room assignments without overriding explicit
//! backup positions or recalling workers whose recovery is still in progress.
//! Based on mowerCorrection.ts and mowerBackupDepartureRecovery.ts (MIT).
use super::{
    data::{Data, Transitions},
    derivation, dorm as beds, retained, shared,
    task::{self, T, Task},
};
use crate::{
    arrangement::{Arrangement, OpSet},
    model::*,
};
use indexmap::IndexSet;
use smallvec::SmallVec;
use std::borrow::Cow;

mod departure;
mod prefer;
mod recover;
#[cfg(test)]
mod tests;
pub use departure::{Blocked, covered, departure};
pub use prefer::prefer;
pub use recover::{prepare, refresh, return_recovery};

/// One correction reads an immutable board. Data::at selects the first
/// occupant, but Data::row lets later observations replace earlier ones.
struct Scan {
    first: [Op; SLOTS],
    last: [Op; SLOTS],
    covered: OpSet,
    required: OpSet,
}
impl Scan {
    fn new(d: &Data) -> Self {
        let mut first = [NONE; SLOTS];
        let mut last = [NONE; SLOTS];
        for &op in d.order.iter() {
            let s = d.pos(op);
            if s != NONE {
                if first[s] == NONE {
                    first[s] = op;
                }
                last[s] = op;
            }
        }
        Self {
            first,
            last,
            covered: departure::coverage(d, &first),
            required: retained::off_duty_full(d),
        }
    }
}

pub fn invalid(d: &Data, n: Op) -> bool {
    invalid_with(d, n, || covered(d, n))
}

fn invalid_with(d: &Data, n: Op, has_cover: impl FnOnce() -> bool) -> bool {
    if !d.has(n) || !d.spec(n).high() {
        return false;
    }
    let spec = d.spec(n);
    if d.resting(n)
        && let Some(m) = d.candidate_mood(n)
    {
        if m < spec.upper {
            return false;
        }
        if d.predictive() && d.snapshot.is_some() && !spec.workaholic && !spec.dorm() {
            return m >= spec.upper;
        }
    }
    if has_cover() {
        return false;
    }
    if spec.workaholic {
        return d.pos(n) != spec.home;
    }
    if !spec.dorm() && d.resting(n) {
        return d.obs(n).mood == -1. || d.obs(n).mood == 24.;
    }
    d.needs_refresh(n, 2.5, NONE) || d.pos(n) != spec.home
}

pub fn is_dorm_replacement(d: &Data, id: Op) -> bool {
    d.has(id) && d.resting(id) && d.dorm_replacement(id, d.pos(id))
}

fn pending<'a>(q: &'a [Task], extra: &[Task], current: Option<usize>) -> Cow<'a, [Task]> {
    if extra.is_empty() && current.is_none_or(|id| !q.iter().any(|t| t.id == id)) {
        return Cow::Borrowed(q);
    }
    let mut ids = IndexSet::new();
    Cow::Owned(
        q.iter()
            .chain(extra)
            .filter(|t| Some(t.id) != current && ids.insert(t.id))
            .cloned()
            .collect(),
    )
}

fn initial(d: &Data, scan: &Scan) -> Arrangement {
    let mut plan = Arrangement::default();
    let mut set = |s: Slot, n: Op| plan.set(s, n, d.rules.sizes[room(s)]);
    for r in 0..ROOMS {
        for i in 0..d.rules.sizes[r] {
            let s = slot(r, i);
            let actual = scan.last[s];
            let n = d.rules.primary[s];
            if d.claims.waiting.contains(n) || dorm(r) && n == FREE {
                continue;
            }
            if actual == NONE
                || n != FREE
                    && actual != n
                    && !(d.has(n)
                        && d.replacements(n).contains(&actual)
                        && !d.claims.excluded.contains(actual))
            {
                set(s, n)
            }
        }
    }
    let mut groups = SmallVec::<[Group; 16]>::new();
    let mut expanded = SmallVec::<[Group; 8]>::new();
    for &n in &d.rules.owners {
        let spec = d.spec(n);
        let g = d.group(n);
        if g != 0 && !groups.contains(&g) {
            groups.push(g);
        }
        if d.claims.waiting.contains(n)
            || spec.multi()
            || g != 0 && spec.dorm()
            || d.claims.busy.contains(n)
            || !invalid_with(d, n, || scan.covered.contains(n))
            || d.is_standby(n)
        {
            continue;
        }
        if g != 0
            && d.group_resting(g)
            && (spec.workaholic
                || d.complete(n)
                || d.obs(n).stamp.is_some()
                    && (d.current_mood(n) >= spec.upper || d.obs(n).mood >= spec.upper))
        {
            continue;
        }
        // All writes here restore the primary of that slot. An additional
        // displaced anchor cannot change the group's earlier assignments.
        if g != 0 && d.pos(n) != spec.home && spec.anchor() && !expanded.contains(&g) {
            expanded.push(g);
            for &peer in &d.rules.members[g] {
                if d.group(peer) != g {
                    continue;
                }
                let other = d.spec(peer);
                if !d.claims.waiting.contains(peer)
                    && !scan.covered.contains(peer)
                    && !other.dorm()
                    && d.pos(peer) != other.home
                {
                    set(other.home, peer)
                }
            }
        }
        set(spec.home, n);
        let s = d.pos(n);
        if s != NONE && s != spec.home {
            set(s, d.rules.primary[s])
        }
    }
    for g in groups {
        let peers = d.rules.members[g]
            .iter()
            .copied()
            .filter(|&id| d.group(id) == g);
        if peers.clone().any(|id| scan.covered.contains(id)) {
            continue;
        }
        let peers = peers.filter(|&n| {
            !d.claims.waiting.contains(n)
                && !d.spec(n).dorm()
                && !d.spec(n).multi()
                && !d.spec(n).workaholic
                && !d.spec(n).standby()
        });
        if peers.clone().any(|n| d.working(n)) {
            for n in peers {
                if !d.working(n) {
                    set(d.spec(n).home, n)
                }
            }
        }
    }
    plan
}

fn reserve_explicit(d: &Data, scan: &Scan, plan: &mut Arrangement, explicit: u128) {
    if explicit == 0 {
        return;
    }
    let mut keep = Vec::new();
    let mut names = OpSet::default();
    for r in 0..ROOMS {
        for i in 0..d.rules.sizes[r] {
            let s = slot(r, i);
            if explicit & (1 << s) == 0 {
                continue;
            }
            let n = scan.first[s];
            keep.push((s, if n == NONE { FREE } else { n }));
            names.insert(n);
        }
    }
    for (_, row) in &mut plan.0 {
        for n in row {
            if names.contains(*n) {
                *n = CURRENT
            }
        }
    }
    for (s, id) in keep {
        plan.set(s, id, d.rules.sizes[room(s)])
    }
}

fn repair(d: &Data, scan: &Scan, plan: &mut Arrangement, pending: &[Task], explicit: u128) {
    let may_displace = plan.rows().any(|(r, _)| dorm(r));
    if scan.required.is_empty() && scan.covered.is_empty() && !may_displace {
        return;
    }
    let mut displaced = SmallVec::<[Op; 4]>::new();
    let mut departed = SmallVec::<[Op; 16]>::new();
    let mut seen = OpSet::default();
    let mut add = |n| {
        if seen.insert(n) {
            departed.push(n);
        }
    };
    // Keep the original admission priority within each roster-ordered pass.
    if !scan.required.is_empty() {
        for &n in &d.rules.owners {
            if scan.required.contains(n) && !d.claims.busy.contains(n) {
                add(n);
            }
        }
    }
    for &n in &d.rules.owners {
        if d.claims.busy.contains(n) {
            continue;
        }
        if scan.covered.contains(n) {
            add(n);
        }
        let spec = d.spec(n);
        if may_displace && spec.high() && d.resting(n) && !spec.dorm() && !spec.workaholic {
            let target = plan.get(d.pos(n));
            if !matches!(target, NONE | CURRENT)
                && target != n
                && d.bed_index(n).is_none()
                && d.candidate_mood(n).is_some_and(|m| m < spec.upper)
            {
                displaced.push(n)
            }
        }
    }
    for &n in &displaced {
        add(n);
    }
    if departed.is_empty() {
        return;
    }
    for (r, row) in &mut plan.0 {
        if !dorm(*r) {
            for id in row {
                if seen.contains(*id) {
                    *id = CURRENT
                }
            }
        }
    }
    // complete() publishes only fully assigned beds.
    if !recover::complete(d, plan, &departed, pending, explicit) {
        for n in displaced {
            plan.set(d.pos(n), CURRENT, d.rules.sizes[room(d.pos(n))])
        }
    }
}

pub fn plan(
    d: &Data,
    skip_dorm: bool,
    explicit: u128,
    tasks: &[Task],
    current: Option<usize>,
) -> Arrangement {
    let scan = Scan::new(d);
    let mut edit = initial(d, &scan);
    if skip_dorm {
        edit.0
            .retain(|(r, row)| !dorm(*r) || row.iter().any(|&id| !matches!(id, FREE | CURRENT)))
    }
    if d.claims
        .busy
        .ids()
        .any(|n| d.has(n) && room(d.spec(n).home) == TRAIN)
    {
        edit.remove(TRAIN);
    }
    for (r, row) in &mut edit.0 {
        for (i, n) in row.iter_mut().enumerate() {
            if explicit & (1 << slot(*r, i)) != 0 {
                *n = CURRENT
            }
        }
    }
    prefer::with_scan(d, &scan, &mut edit);
    beds::correct_group_dorms(d, &mut edit, None);
    edit.0.retain_mut(|(r, row)| {
        if !dorm(*r) {
            return true;
        }
        for (i, n) in row.iter_mut().enumerate() {
            if scan.first[slot(*r, i)] != *n && d.complete(*n) && !d.free_excluded(*n) {
                *n = CURRENT
            }
        }
        row.iter().any(|&n| n != CURRENT)
    });
    reserve_explicit(d, &scan, &mut edit, explicit);
    let mut moving = edit.clone();
    for (r, row) in &mut moving.0 {
        for (i, n) in row.iter_mut().enumerate() {
            if *n < CURRENT && scan.first[slot(*r, i)] == *n {
                *n = CURRENT
            }
        }
    }
    let changes = shared::transitions(d, &moving);
    if !shared::normalize(d, &mut edit, &changes, explicit) {
        return Arrangement::default();
    }
    edit.strip();
    let pending = pending(tasks, &[], current);
    repair(d, &scan, &mut edit, &pending, explicit);
    if !pending.iter().any(|t| t.retains()) {
        return edit;
    }
    derivation::admit(
        d,
        &pending,
        vec![Task::new(T::Correction, d.now).with_plan(edit)],
        false,
    )
    .pop()
    .map(|t| t.plan)
    .unwrap_or_default()
}

/// The boolean identifies the source scheduler's onSkip callback, distinct
/// from a correction that legitimately has no room to change.
pub fn schedule(
    d: &Data,
    q: &mut Vec<Task>,
    force: bool,
    current: Option<usize>,
    skip_dorm: bool,
    extra: &[Task],
) -> (Option<usize>, bool) {
    if q.iter().any(|t| t.backup_active && t.failure.is_none()) {
        return (None, false);
    }
    let edit = plan(d, skip_dorm, 0, &pending(q, extra, current), None);
    if edit.is_empty() {
        return (None, false);
    }
    let next = task::find(q, |t| !t.kind.run());
    let off = task::find(q, |t| t.kind == T::Off);
    if !force && next.is_some_and(|t| edit.len() as i64 * 45 * SECOND > t.time - d.now)
        || off.is_some_and(|t| !(force && Some(t.id) == current))
    {
        return (None, true);
    }
    if let Some(t) = q
        .iter()
        .find(|t| Some(t.id) != current && t.kind == T::Correction && t.plan.equivalent(&edit))
    {
        return (Some(t.id), false);
    }
    let mut t = Task::new(T::Correction, d.now).with_plan(edit);
    t.derived = true;
    t.skip_dorm = skip_dorm;
    let id = t.id;
    q.push(t);
    (Some(id), false)
}
