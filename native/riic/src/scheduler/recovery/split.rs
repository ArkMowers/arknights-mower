use super::{Data, OpSet, Task};
use crate::{
    arrangement::Arrangement,
    model::*,
    scheduler::{retained, shared, task::T},
};
use indexmap::IndexMap;

#[derive(Default)]
struct Resources {
    names: OpSet,
    groups: Vec<Group>,
}
impl Resources {
    fn remember(&mut self, d: &Data, n: Op, by_slot: bool) {
        if !d.has(n) || !self.names.insert(n) {
            return;
        }
        let spec = d.spec(n);
        let mut add = |g| {
            if g != 0 && !self.groups.contains(&g) {
                self.groups.push(g)
            }
        };
        if by_slot && spec.high() && !spec.dorm() {
            if spec.anchor() {
                add(d.group(n))
            }
        } else if spec.multi() {
            for b in spec.bindings.iter() {
                add(b.group)
            }
        } else {
            add(d.group(n))
        }
    }
    fn overlaps(&self, other: &Self) -> bool {
        self.names.intersects(other.names) || self.groups.iter().any(|g| other.groups.contains(g))
    }
    fn merge(&mut self, other: &Self) {
        self.names = self.names.union(other.names);
        for &g in &other.groups {
            if !self.groups.contains(&g) {
                self.groups.push(g)
            }
        }
    }
}

/// Keep the transitive component of unfinished workers on the original task.
/// The sibling is a new task at the same timestamp, with no inherited failure.
pub fn split(d: &Data, t: &mut Task, pending: &mut Vec<Task>, unfinished: OpSet, by_slot: bool) {
    if unfinished.is_empty()
        || !matches!(t.kind, T::On | T::Correction | T::Reorder)
        || !t.metadata.is_empty()
        || t.started
        || t.backup_active
        || t.explicit != 0
        || !t.refresh_rules.is_empty()
        || t.locked
        || t.exhaust_support
        || t.coordination
        || t.preferred_restore
        || !t.recovery_restore.is_empty()
        || t.retry_room.is_some()
        || t.intent.is_some()
        || t.conditions.is_some()
    {
        return;
    }
    let key = |s| if by_slot { s } else { room(s) };
    let mut related = Resources::default();
    let mut recovery_slots = 0;
    let recovering = if t.plan.contains(FREE) {
        retained::off_duty_full(d)
    } else {
        OpSet::default()
    };
    for n in unfinished.ids() {
        related.remember(d, n, by_slot);
        recovery_slots |= retained::pending_slots(d, t, n, recovering);
    }
    let mut involved = IndexMap::<usize, Resources>::new();
    let mut blocked = 0u128;
    for (s, n) in t.plan.cells() {
        if n == CURRENT {
            continue;
        }
        let resources = involved.entry(key(s)).or_default();
        if n == FREE && recovery_slots & (1 << s) != 0 {
            blocked |= 1 << key(s)
        }
        for actor in [n, d.at(s), d.rules.primary[s]] {
            resources.remember(d, actor, by_slot)
        }
        if d.has(n) && d.working(n) {
            resources.remember(d, d.rules.primary[d.pos(n)], by_slot)
        }
    }
    for (&k, r) in &involved {
        if blocked & (1 << k) != 0 {
            related.merge(r)
        }
    }
    loop {
        let before = blocked;
        for (&k, r) in &involved {
            if blocked & (1 << k) == 0 && r.overlaps(&related) {
                blocked |= 1 << k;
                related.merge(r);
            }
        }
        if before == blocked {
            break;
        }
    }
    if blocked == 0 {
        return;
    }
    let part = |waiting: bool| {
        let mut result = Arrangement::default();
        for (s, n) in t.plan.cells() {
            if n != CURRENT && (blocked & (1 << key(s)) != 0) == waiting {
                result.set(s, n, t.plan.row(room(s)).len())
            }
        }
        result
    };
    let independent = part(false);
    if independent.is_empty() {
        return;
    }
    let mut sibling = Task::new(t.kind, t.time).with_plan(independent);
    sibling.derived = t.derived;
    if t.skip_dorm {
        sibling.skip_dorm = true
    }
    t.plan = part(true);
    t.shifts = shared::transitions(d, &t.plan);
    pending.push(sibling);
}
