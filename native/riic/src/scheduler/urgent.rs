//! Recovery ownership after a confirmed handoff (mowerUrgentRecovery.ts).
use super::{
    data::Data,
    task::{T, Task},
};
use crate::{arrangement::OpSet, model::*};
use std::borrow::Cow;

pub(super) fn origins<'a>(d: &Data, t: &'a Task) -> Cow<'a, [Op]> {
    if !t.requests.is_empty() {
        Cow::Borrowed(&t.requests)
    } else if t.kind == T::Exhaust {
        Cow::Owned(
            t.metadata
                .split(',')
                .filter_map(|s| d.game().resolve(s))
                .collect(),
        )
    } else {
        Cow::Borrowed(&t.urgent_requests)
    }
}
pub fn matches(d: &Data, request: &Task, support: &Task) -> bool {
    if request.id == support.id || request.coordination != support.coordination {
        return false;
    }
    let names = origins(d, request);
    match request.kind {
        T::Exhaust => names.iter().any(|n| support.requests.contains(n)),
        T::Off => !names.is_empty() && names.iter().all(|n| support.requests.contains(n)),
        _ => false,
    }
}
fn reservation_origins(d: &Data, t: &Task) -> OpSet {
    origins(d, t)
        .iter()
        .copied()
        .filter(|name| !t.coordination || !t.completed.contains(name))
        .collect()
}
fn same(left: &[Op], right: &[Op]) -> bool {
    left.iter().all(|n| right.contains(n)) && right.iter().all(|n| left.contains(n))
}

/// A copy can borrow only its own resources. Ambiguous parentage keeps
/// every reservation in force.
pub(super) fn owners<'a>(
    d: &Data,
    current: Option<&Task>,
    pending: impl Iterator<Item = &'a Task>,
) -> Vec<usize> {
    let Some(t) = current else {
        return Vec::new();
    };
    let own = &t.urgent_requests;
    if own.is_empty() && (t.coordination || !t.exhaust_support) {
        return Vec::new();
    }
    let names = reservation_origins(d, t);
    if names.is_empty() {
        return Vec::new();
    }
    let copy = t.kind == T::Off
        && t.requests.is_empty()
        && (!t.urgent_names.is_empty() || t.urgent_slots != 0);
    let mut ids: Vec<_> = pending
        .filter(|other| {
            if other.id == t.id
                || other.urgent_requests.is_empty()
                || other.coordination != t.coordination
            {
                return false;
            }
            if own.is_empty() {
                return matches!(other.kind, T::Exhaust | T::Off)
                    && reservation_origins(d, other) == names;
            }
            same(own, &other.urgent_requests)
                && if copy {
                    same(&other.urgent_names, &t.urgent_names)
                        && other.urgent_slots == t.urgent_slots
                } else {
                    reservation_origins(d, other) == names
                }
        })
        .map(|task| task.id)
        .collect();
    if (own.is_empty() || copy) && ids.len() != 1 {
        ids.clear();
    }
    ids
}

pub fn active(d: &Data) -> OpSet {
    d.claims
        .supporters
        .keys()
        .copied()
        .filter(|&id| {
            d.has(id)
                && (d.obs(id).prediction
                    || !(d.observed_full(id)
                        || d.pos(id) == NONE && d.complete(id)
                        || d.pos(id) == d.spec(id).home))
        })
        .collect()
}

pub fn reconcile(d: &mut Data) {
    if d.claims.supporters.is_empty() {
        return;
    }
    let keep = active(d);
    d.claims_mut().supporters.retain(|&id, _| keep.contains(id));
}

pub fn urgent_blocked(d: &Data, candidates: &[Op], pending: OpSet) -> bool {
    candidates.iter().any(|&id| {
        pending.contains(id)
            || d.claims
                .supporters
                .values()
                .any(|names| names.contains(&id))
    })
}

pub fn pending_supporters(tasks: &[Task]) -> OpSet {
    tasks
        .iter()
        .flat_map(|t| t.urgent_support.iter().copied())
        .collect()
}

pub fn blocked(d: &Data, candidates: &[Op], tasks: &[Task]) -> bool {
    urgent_blocked(d, candidates, pending_supporters(tasks))
}

pub fn record_support(d: &Data, t: &mut Task, pending: &mut [Task], positions: &[Position]) {
    if !t.exhaust_support || t.requests.is_empty() {
        return;
    }
    let previous = |id: Op| positions.get(id).copied().map_or(NONE, Position::slot);
    let supporters: Vec<_> = d
        .order
        .iter()
        .copied()
        .filter(|&id| {
            let op = d.spec(id);
            (op.anchor() || op.independent() && !op.standby())
                && !op.dorm()
                && dorm(room(previous(id)))
                && d.pos(id) == op.home
        })
        .collect();
    if supporters.is_empty() {
        return;
    }
    let requested: OpSet = t.requests.iter().copied().collect();
    let mut parents = pending.iter_mut().filter(|n| {
        n.id != t.id
            && n.coordination == t.coordination
            && matches!(n.kind, T::Exhaust | T::Off)
            && reservation_origins(d, n) == requested
    });
    let parent = parents.next();
    if parents.next().is_some() || parent.is_none() && !t.coordination {
        return;
    }
    let requests = t.requests.clone();
    let groups = d.request_groups(&requests);
    let mut explicit = OpSet::default();
    if parent.is_none() {
        explicit = requested;
    }
    let owner = parent.unwrap_or(&mut *t);
    explicit.extend(
        owner
            .metadata
            .split(',')
            .filter_map(|n| d.game().resolve(n)),
    );
    explicit.extend(owner.urgent_requests.iter().copied());
    let mut targets = Vec::new();
    for &id in &requests {
        if !d.has(id) {
            continue;
        }
        if d.group(id) != 0 {
            targets.extend_from_slice(&d.rules.members[d.group(id)]);
        } else {
            targets.push(id);
        }
    }
    let mut seen = OpSet::default();
    targets.retain(|&id| {
        seen.insert(id)
            && (d.spec(id).anchor() && (d.group(id) == 0 || groups.contains(&d.group(id)))
                || d.spec(id).independent() && explicit.contains(id))
    });
    owner.urgent_requests = targets.clone();
    for &n in &supporters {
        if !owner.urgent_support.contains(&n) {
            owner.urgent_support.push(n);
        }
        owner.urgent_slots |= 1 << previous(n);
    }
    for &id in d.order.iter() {
        let pos = previous(id);
        if pos != NONE
            && !dorm(room(pos))
            && supporters.iter().any(|&n| pos == d.spec(n).home)
            && !d.working(id)
            && !owner.urgent_names.contains(&id)
        {
            owner.urgent_names.push(id);
        }
    }
    t.urgent_requests = targets;
}

pub fn record_recovery(d: &mut Data, t: &Task, pending: &[Task]) {
    for owner in std::iter::once(t).chain(pending) {
        if owner.urgent_support.is_empty() {
            continue;
        }
        for &id in &owner.urgent_requests {
            if d.has(id)
                && !d.obs(id).prediction
                && d.resting(id)
                && (d.spec(id).anchor() || d.spec(id).independent())
                && !d.spec(id).dorm()
            {
                d.claims_mut()
                    .supporters
                    .insert(id, owner.urgent_support.clone());
            }
        }
    }
}

pub fn inherit(target: &mut Task, source: &Task) {
    target.urgent_requests = source.urgent_requests.clone();
    target.urgent_support = source.urgent_support.clone();
    target.urgent_names = source.urgent_names.clone();
    target.urgent_slots = source.urgent_slots;
}
