//! Failed tasks retain their source identity. A bed can be released for
//! independent recovery only when no unfinished explicit action owns it.
use super::{
    coordination,
    data::Data,
    ordinary, recovery, requests,
    task::{T, Task},
};
use crate::{
    arrangement::{Arrangement, OpSet},
    model::*,
    plan::Mode,
};

fn unstarted(t: &Task) -> bool {
    t.failure.is_some()
        && !t.backup_active
        && !t.started
        && !t.locked
        && t.recovery_restore.is_empty()
}

pub fn remaining(d: &Data, t: &Task) -> Vec<Op> {
    if t.requests.is_empty() && t.kind == T::Exhaust {
        t.metadata
            .split(',')
            .filter_map(|name| d.game().resolve(name))
            .filter(|n| !t.completed.contains(n))
            .collect()
    } else {
        t.requests
            .iter()
            .copied()
            .filter(|n| !t.completed.contains(n))
            .collect()
    }
}

pub fn progress(d: &Data, tasks: &mut [Task]) {
    for t in tasks {
        if !t.coordination
            || t.exhaust_support
            || t.started
            || t.backup_active
            || t.locked
            || t.explicit != 0
            || t.request.is_some()
            || !t.recovery_restore.is_empty()
        {
            continue;
        }
        for n in remaining(d, t) {
            if !t.completed.contains(&n) && coordination::fulfilled(d, &[n], true) {
                t.completed.push(n);
            }
        }
    }
}

pub fn completed(d: &Data, t: &Task) -> bool {
    if !unstarted(t)
        || !t.coordination
        || t.exhaust_support
        || t.explicit != 0
        || t.request.is_some()
        || !matches!(t.kind, T::Off | T::Exhaust)
        || t.requests.is_empty()
    {
        return false;
    }
    let names = remaining(d, t);
    if names.is_empty() {
        return true;
    }
    if names.iter().any(|&n| !d.has(n)) {
        return false;
    }
    let required = coordination::recovery_members(d, &names, true);
    !required.is_empty()
        && required
            .iter()
            .all(|&n| d.resting(n) && d.at(d.pos(n)) == n)
}

/// An ordinary handoff can require another resting group to reclaim its
/// own slots. Its failed preview must not block that exact group return.
/// Keep the original request, deadline and all other reservations.
fn matches_return(d: &Data, t: &Task, g: Group, next: &Task) -> bool {
    if next.kind != T::On
        || next.request.is_some()
        || next.explicit != 0
        || !ordinary::ordinary_handoff(t)
        || !t.failure.as_ref().is_some_and(|f| f.resource)
        || t.strict
        || t.preferred_restore
        || !t.urgent_names.is_empty()
        || t.urgent_slots != 0
        || !d.group_resting(g)
    {
        return false;
    }
    let members = &d.rules.members[g];
    !members.contains(&t.requests[0])
        && members
            .iter()
            .copied()
            .filter(|&id| d.spec(id).anchor())
            .all(|id| {
                let home = d.spec(id).home;
                t.plan.get(home) == id && next.plan.get(home) == id
            })
}

pub fn may_return(d: &Data, t: &Task, g: Group, candidate: Option<&Task>) -> bool {
    if !unstarted(t) {
        return false;
    }
    let members = &d.rules.members[g];
    let handoff = candidate.filter(|next| matches_return(d, t, g, next));
    for (s, n) in t.intent.as_ref().unwrap_or(&t.plan).cells() {
        if matches!(n, CURRENT | NONE) {
            continue;
        }
        let owner = d.rules.primary[s];
        let explicit = t.explicit & (1 << s) != 0;
        if handoff.is_some_and(|next| next.plan.get(s) == n)
            && owner == n
            && members.contains(&n)
            && d.spec(n).home == s
        {
            continue;
        }
        if members.contains(&owner) && (!dorm(room(s)) || d.spec(owner).home == s)
            || members.contains(&n) && (!dorm(room(s)) || explicit)
            || explicit && members.contains(&d.at(s))
        {
            return false;
        }
    }
    true
}

pub fn bed_allows(d: &Data, t: &Task, id: Op) -> bool {
    if !unstarted(t) || !d.has(id) {
        return false;
    }
    let spec = d.spec(id);
    if !spec.high()
        || d.group(id) != 0
        || spec.dorm()
        || !d.resting(id)
        || spec.multi()
            && spec
                .bindings
                .iter()
                .any(|b| b.group != 0 && d.group_resting(b.group))
        || t.targets(d.game()).contains_key(&id)
    {
        return false;
    }
    let target = t.plan.get(d.pos(id));
    d.bed_index(id).is_some()
        && d.has(target)
        && target != id
        && std::iter::once(&t.plan)
            .chain(t.intent.iter())
            .all(|plan| !plan.contains(id) && matches!(plan.get(spec.home), NONE | CURRENT))
}

pub fn reconcile(d: &Data, t: &mut Task, previous_resting: OpSet) {
    if t.failure.is_none() {
        return;
    }
    let returned = |n: Op| d.pos(n) == d.spec(n).home && !d.obs(n).prediction;
    let mut names = OpSet::default();
    for n in previous_resting.ids() {
        let g = d.group(n);
        if g == 0 || !d.spec(n).anchor() || !returned(n) || !may_return(d, t, g, None) {
            continue;
        }
        let members = &d.rules.members[g];
        if members.iter().all(|&m| !d.spec(m).anchor() || returned(m)) {
            names.extend(
                members
                    .iter()
                    .copied()
                    .filter(|&m| !d.spec(m).dorm() && returned(m)),
            );
        }
    }
    if names.is_empty() {
        return;
    }
    let prune = |plan: &mut Arrangement| {
        plan.0.retain_mut(|(r, row)| {
            if !dorm(*r) {
                return true;
            }
            for id in row.iter_mut() {
                if names.contains(*id) {
                    *id = CURRENT
                }
            }
            row.iter().any(|&id| !matches!(id, NONE | CURRENT))
        })
    };
    prune(&mut t.plan);
    if let Some(intent) = t.intent.as_mut() {
        prune(intent)
    }
    prune(&mut t.fill_plan);
}

pub fn off_duty_full(d: &Data) -> OpSet {
    let mut required = OpSet::default();
    for &g in d.full_members.keys() {
        if d.shifts.get(&g) != Some(&false) && !requests::forced(d, g) {
            required.extend(recovery::forecast(d, g).required);
        }
    }
    let owners = if required.is_empty() {
        &d.rules.full_rest_owners
    } else {
        &d.rules.owners
    };
    owners
        .iter()
        .copied()
        .filter(|&id| {
            let s = d.spec(id);
            s.high()
                && (s.rest_full || required.contains(id))
                && !s.workaholic
                && !s.dorm()
                && !d.working(id)
                && !d.complete(id)
                && d.candidate_mood(id).is_some_and(|m| m < s.upper)
        })
        .collect()
}

pub fn pending_allows(d: &Data, t: &Task, id: Op, recovering: OpSet) -> bool {
    if !recovering.contains(id) || t.kind != T::On || !d.has(id) {
        return false;
    }
    if let Some(request) = t.request {
        if request.off
            || request.mode != Mode::Once
            || !d.rules.members[request.group].contains(&id)
        {
            return false;
        }
        if !t.metadata.is_empty()
            && !d
                .game()
                .resolve(&t.metadata)
                .is_some_and(|n| d.has(n) && d.group(n) == request.group && d.spec(n).anchor())
        {
            return false;
        }
    } else if !t.metadata.is_empty() {
        return false;
    }
    if t.started
        || t.backup_active
        || t.locked
        || t.strict
        || t.exhaust_support
        || t.coordination
        || t.preferred_restore
        || t.advance_swap
        || t.fia_target.is_some()
        || t.explicit != 0
        || !t.lock_names.is_empty()
        || t.lock_slots != 0
        || !t.recovery_restore.is_empty()
        || t.retry_room.is_some()
        || t.retry_due.is_some()
        || t.retry_count != 0
        || !t.urgent_requests.is_empty()
        || !t.urgent_support.is_empty()
        || !t.urgent_names.is_empty()
        || t.urgent_slots != 0
        || !t.requests.is_empty()
        || t.admission_plan.is_some()
    {
        return false;
    }
    let g = d.group(id);
    if d.claims.reserved.contains(id) || g != 0 && requests::forced(d, g) {
        return false;
    }
    if std::iter::once(&t.plan)
        .chain(t.intent.iter())
        .any(|plan| plan.cells().any(|(s, n)| n == id && s != d.spec(id).home))
    {
        return false;
    }
    let required = g != 0 && recovery::worker_ids(d, g).any(|n| n == id);
    t.plan.cells().any(|(s, n)| {
        !dorm(room(s))
            && d.has(n)
            && d.spec(n).home == s
            && (n == id || required && d.group(n) == g && d.spec(n).anchor())
    })
}

pub fn pending_slots(d: &Data, t: &Task, id: Op, recovering: OpSet) -> u128 {
    if !pending_allows(d, t, id, recovering) {
        return 0;
    }
    d.beds
        .iter()
        .filter(|b| {
            !b.group
                && b.name == NONE
                && d.effective_free(b, &[], &[])
                && t.plan.get(b.position) == FREE
                && {
                    let current = d.at(b.position);
                    current == NONE || d.game().is_filler(current)
                }
        })
        .fold(0, |slots, b| slots | (1 << b.position))
}
