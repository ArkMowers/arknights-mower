use super::*;
use crate::scheduler::urgent;
pub use urgent::{pending_supporters, urgent_blocked};

pub fn forced_covers(d: &Data) -> (OpSet, u128) {
    let mut names = OpSet::default();
    let mut slots = 0u128;
    for r in d.plan.requests(d.selection.plans) {
        if !r.off || r.mode != crate::plan::Mode::Forced || !d.group_resting(r.group) {
            continue;
        }
        for &id in &d.rules.members[r.group] {
            let s = d.spec(id).home;
            let cover = d.at(s);
            if cover != NONE && cover != id {
                names.insert(cover);
                slots |= 1 << s;
            }
        }
    }
    (names, slots)
}

pub fn reservations(d: &Data, tasks: &[Task], current: Option<&Task>) -> (OpSet, u128) {
    reserved_by(d, tasks.iter(), current)
}

pub(crate) fn reserved_by<'a>(
    d: &Data,
    pending: impl Iterator<Item = &'a Task> + Clone,
    current: Option<&Task>,
) -> (OpSet, u128) {
    let mut names = d.claims.busy.union(d.claims.reserved);
    let mut slots = d
        .claims
        .reserved_beds
        .keys()
        .fold(0u128, |mask, &s| mask | (1 << s));
    let owners = urgent::owners(d, current, pending.clone());
    for t in pending {
        if current.is_none_or(|v| v.id != t.id) && !owners.contains(&t.id) {
            names.extend(t.urgent_names.iter().copied());
            slots |= t.urgent_slots;
        }
        if t.locked {
            names = names.union(t.lock_names);
            slots |= t.lock_slots;
        }
        if t.backup_active || !t.recovery_restore.is_empty() {
            names.extend(t.recovery_restore.iter().copied());
            for (s, id) in t.plan.cells() {
                if id == CURRENT {
                    continue;
                }
                slots |= 1 << s;
                if d.has(id) {
                    names.insert(id);
                }
            }
        }
        if t.backup_active {
            slots |= t.explicit;
        }
    }
    (names, slots)
}
