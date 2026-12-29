//! A merged release validates all mandatory residents before editing the
//! first bed. A later observation may split one resident into its own task.
use super::{Simulation, T, Task, observe::Read};
use crate::{
    arrangement::Arrangement,
    model::*,
    scheduler::{data::Data, recovery, task::ReleaseTargets},
};
use indexmap::IndexMap;

#[cfg(test)]
mod tests;

/// A projected return may move a resting operator. When recovery postpones
/// that return, a new plan can repeatedly release the future bed while
/// nobody has moved. Reconcile only a repeated, due, ordinary release whose
/// operator and bed still match the same recovery observation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct Unmoved {
    name: Op,
    planned: Slot,
    actual: Slot,
    recovered: i64,
}

impl Simulation {
    fn reconcile_release(&mut self, t: &mut Task) {
        let previous = std::mem::take(&mut self.runtime.unmoved);
        let d = &self.data;
        if !d.rules.free_room
            || t.strict
            || t.locked
            || t.retains()
            || t.started
            || t.backup_active
            || t.time > d.now
        {
            return;
        }
        let mut targets = t.targets(d.game());
        let mut changed = false;
        for (id, planned) in targets.clone() {
            let actual = d.pos(id);
            if actual == planned
                || !d.has(id)
                || !d.resting(id)
                || d.spec(id).high()
                || d.spec(id).limit
                || d.skip_release(id)
                || !matches!(t.plan.get(actual), NONE | CURRENT)
            {
                continue;
            }
            let Some(bed) = d.bed_index(id).map(|i| &d.beds[i]) else {
                continue;
            };
            let Some(recovered) = bed.time.filter(|&due| due <= d.now) else {
                continue;
            };
            if bed.name != id
                || bed.group
                || !d.effective_free(bed, &[], &[])
                || !self.queue.iter().any(|r| {
                    r.kind == T::On
                        && !r.retains()
                        && !r.locked
                        && !r.started
                        && !r.backup_active
                        && r.time > d.now
                        && r.plan.get(planned) == id
                })
            {
                continue;
            }
            let entry = Unmoved {
                name: id,
                planned,
                actual,
                recovered,
            };
            if !previous.contains(&entry) {
                self.runtime.unmoved.push(entry);
                continue;
            }
            t.plan.set(planned, CURRENT, 0);
            t.plan.set(actual, FREE, d.rules.sizes[room(actual)]);
            targets.insert(id, actual);
            changed = true;
        }
        if changed {
            t.plan.strip();
            if t.release_targets.is_some() {
                t.set_targets(d.game(), targets);
            }
        }
    }
}

fn mandatory(d: &mut Data, t: &Task) -> Vec<Op> {
    if t.strict || !d.rules.free_room {
        return Vec::new();
    }
    let mut result = vec![];
    for (n, s) in t.targets(d.game()) {
        if !d.has(n) || d.pos(n) != s || d.skip_release(n) {
            continue;
        }
        if d.spec(n).rest_full {
            result.push(n);
            continue;
        }
        if d.spec(n).multi() {
            continue;
        }
        let groups: Vec<_> = d
            .full_members
            .iter()
            .filter_map(|(&g, ids)| ids.contains(&n).then_some(g))
            .collect();
        if groups
            .into_iter()
            .any(|g| recovery::deadline(d, g).required.contains(&n))
        {
            result.push(n)
        }
    }
    result
}
impl Simulation {
    pub(super) fn prepare_release(&mut self, t: &mut Task) -> Result<bool, String> {
        self.reconcile_release(t);
        if !t.strict && !self.data.rules.free_room {
            t.plan = Arrangement::default();
            t.release_targets = Some(Default::default());
            return Ok(false);
        }
        let mut rooms = IndexMap::<Room, u8>::new();
        for n in mandatory(&mut self.data, t) {
            let s = self.data.pos(n);
            if let Some(index) = self.data.bed_index(n) {
                self.data.beds[index].time = None
            }
            *rooms.entry(room(s)).or_default() |= 1 << (s % WIDTH);
        }
        for (r, indexes) in rooms {
            self.observe(
                r,
                Some(t),
                Read {
                    indexes,
                    ..Read::default()
                },
            );
        }
        let d = &mut self.data;
        for id in mandatory(d, t) {
            if !recovery::ready(d, id)
                && d.bed_index(id)
                    .and_then(|i| d.beds[i].time)
                    .is_none_or(|time| time <= d.now)
            {
                return Err(format!(
                    "组员尚未确认回满心情，保留释放任务并等待有效恢复观察：{}",
                    d.game().name(id)
                ));
            }
        }
        let mut valid = ReleaseTargets::default();
        let mut plan = Arrangement::default();
        for (n, s) in t.targets(d.game()) {
            if !d.has(n)
                || d.pos(n) != s
                || d.free_excluded(n)
                || (if t.strict {
                    !d.spec(n).limit || t.limit.is_some_and(|m| m != d.spec(n).upper)
                } else {
                    d.skip_release(n)
                })
            {
                continue;
            }
            let index = d.bed_index(n);
            let due = index.and_then(|i| d.beds[i].time);
            if !t.strict && !recovery::mood_complete(d, n) {
                let Some(time) = due else { continue };
                if time > d.now {
                    let mut pending = Task::new(T::Release, time).meta(d.game().id(n));
                    pending.plan.set(s, FREE, d.rules.sizes[room(s)]);
                    pending.limit = t.limit;
                    self.queue.push(pending);
                    continue;
                }
            }
            if d.spec(n).high()
                && d.obs(n).mood > 0.
                && let Some(index) = index
            {
                let marker = format!("dorm{index}");
                if let Some(old) = self.queue.iter_mut().find(|task| {
                    task.failure.is_none() && task.kind == T::On && task.metadata.contains(&marker)
                }) {
                    old.metadata = old
                        .metadata
                        .split(',')
                        .filter(|&label| label != marker)
                        .collect::<Vec<_>>()
                        .join(",");
                    if !t.strict {
                        let upper = d.spec(n).upper;
                        let op = d.obs_mut(n);
                        op.mood = upper;
                        op.stamp = due;
                        op.prediction = true;
                    }
                }
            }
            valid.insert(n, s);
            plan.set(s, FREE, d.rules.sizes[room(s)]);
        }
        if t.release_targets.is_some() {
            t.set_targets(d.game(), valid)
        }
        let active = !plan.is_empty();
        if !active || t.release_targets.is_some() {
            t.plan = plan
        }
        Ok(active)
    }
}
