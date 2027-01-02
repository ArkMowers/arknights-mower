//! Fiammetta exchanges and the associated return obligations.
use super::{Simulation, T, Task};
use crate::{
    arrangement::Arrangement,
    model::*,
    scheduler::{
        coordination, data::Data, dorm as beds, exhaust, ordinary, recovery, shared, task,
    },
};

fn full(d: &Data) -> bool {
    !d.rules.fia_targets.is_empty()
        && d.rules
            .fia_targets
            .iter()
            .all(|&n| d.candidate_mood(n) == Some(24.))
}
fn select(d: &Data) -> Option<Op> {
    let mut fallback = None;
    let mut min = 24.;
    let targets = &d.rules.fia_targets;
    for &n in targets {
        let spec = d.spec(n);
        let m = d.current_mood(n);
        if spec.rest_full && spec.exhaust && !d.resting(n) {
            continue;
        }
        if m < min {
            min = m;
            fallback = Some(n)
        }
        if m >= 24. || m > d.plan.fia_threshold() {
            continue;
        }
        let g = d.group(n);
        if g != 0
            && d.members(g).iter().any(|&peer| {
                let other = d.spec(peer);
                peer != n
                    && !other.multi()
                    && !other.dorm()
                    && (!other.workaholic || targets.contains(&peer))
                    && d.current_mood(peer) - other.lower < m - spec.lower
            })
        {
            continue;
        }
        return Some(n);
    }
    if d.plan.advanced.fia_fool {
        None
    } else {
        fallback
    }
}
impl Simulation {
    fn schedule_fia(&mut self) {
        let id = self.plan.fia;
        if !self.data.rules.fia_active
            || !self.data.spec(id).dorm()
            || self.queue.iter().any(|t| t.kind == T::Fia)
        {
            return;
        }
        let now = self.data.now;
        let op = self.data.obs(id);
        let ready = if op.mood == 24. {
            now
        } else if let Some(time) = op.stamp.filter(|&t| t > now) {
            time
        } else {
            let home = self.data.spec(id).home;
            let current = self.data.pos(id);
            let index = if current == NONE { home } else { current } % WIDTH;
            self.read_room(room(home), 1 << index);
            now + us(((24. - self.physical.mood[id]) / 2.).max(0.))
        };
        if ready > now || !full(&self.data) {
            self.queue.push(Task::new(T::Fia, ready))
        }
    }

    pub(super) fn plan_special(&mut self) {
        self.schedule_fia();
        let order = self.data.order.clone();
        for &id in order.iter() {
            let d = &self.data;
            let spec = d.spec(id);
            if !spec.exhaust
                || !spec.high()
                || !d.working(id)
                || d.rules.sizes[room(d.pos(id))] == 0
                || d.current_mood(id) > spec.lower + 2.
                || coordination::forced_work(d, d.group(id))
            {
                continue;
            }
            let g = d.group(id);
            let members = if g != 0 {
                d.rules.members[g].as_slice()
            } else {
                std::slice::from_ref(&id)
            };
            let pending = self.pending_recovery();
            if exhaust::pending(d, &pending, id).is_some()
                || ordinary::pending_departure(d, &pending, members, &[id])
            {
                continue;
            }
            let s = d.pos(id);
            drop(pending);
            self.read_room(room(s), 1 << (s % WIDTH));
            let rate = -self.rate(id, room(s));
            let mood = self.physical.mood[id];
            let d = &self.data;
            let actual = d.current_mood(id);
            let lower = d.spec(id).lower;
            let depletion = d.obs(id).depletion;
            let full = d.spec(id).rest_full
                || g != 0
                    && d.rules.members[g].iter().any(|&peer| {
                        let spec = d.spec(peer);
                        spec.rest_full
                            && if spec.multi() {
                                spec.shift_group == g
                            } else {
                                !spec.dorm()
                            }
                    });
            let margin = if full { 10. / 60. } else { 0.5 };
            let offset = if rate > 0. && mood > 0. {
                us((mood - lower).max(0.) / rate - margin)
            } else if actual > lower + 0.25 && depletion != 0. {
                us((actual - lower - 0.25) / depletion - margin)
            } else {
                0
            };
            let due = d.now + offset.max(0);
            let mut shared = false;
            if g != 0 {
                for peer in d.members(g) {
                    if !d.spec(peer).exhaust {
                        continue;
                    }
                    let found = exhaust::pending(d, &self.pending_recovery(), peer).map(|t| t.id);
                    if let Some(old) = found {
                        shared = true;
                        if let Some(t) = self.queue.iter_mut().find(|t| t.id == old && !t.retains())
                        {
                            t.time = t.time.min(due);
                            if !t.metadata.split(',').any(|name| name == d.game().id(id)) {
                                t.metadata.push(',');
                                t.metadata.push_str(d.game().id(id));
                            }
                        }
                    }
                }
            }
            if !shared {
                self.queue
                    .push(Task::new(T::Exhaust, due).meta(d.game().id(id)))
            }
            if offset < 0 {
                break;
            }
        }
    }

    pub(super) fn charge_task(&mut self, t: &Task) {
        let d = &self.data;
        if d.rules.fia_active {
            if let Some(target) = select(d) {
                let mut charge = Task::new(T::Fia, t.time).meta(d.game().id(target));
                let fia = self.plan.fia;
                charge.plan.insert(room(d.spec(fia).home), [target, fia]);
                let existing = self
                    .queue
                    .iter_mut()
                    .find(|old| old.kind == T::On && old.plan.contains(target));
                if existing.is_some()
                    || d.spec(target).high() && !d.spec(target).dorm() && (!d.working(target))
                {
                    charge.fia_target = Some(target);
                    charge.fia_return = Some(t.time + SECOND)
                }
                if let Some(old) = existing {
                    old.time = t.time + SECOND;
                    self.queue.push(charge);
                    task::sort(&mut self.queue)
                } else {
                    self.queue.push(charge)
                }
            } else if !full(d) {
                self.queue.push(Task::new(
                    T::Fia,
                    t.time + us((24. - self.plan.fia_threshold()) / 2.),
                ))
            }
        }
        task::consume(&mut self.queue, t.id)
    }

    pub(super) fn queue_fia_return(&mut self, t: &mut Task) {
        let (Some(target), Some(due)) = (t.fia_target, t.fia_return) else {
            return;
        };
        let d = &self.data;
        if !d.has(target) || !t.fia_confirmed || t.fia_queued {
            return;
        }
        let g = d.group(target);
        let members = if g != 0 {
            d.rules.members[g].as_slice()
        } else {
            std::slice::from_ref(&target)
        };
        let mut plan = Arrangement::default();
        let mut projected = d.project(&[], &Default::default());
        for &n in members {
            let home = d.spec(n).home;
            if home != NONE && d.rules.sizes[room(home)] != 0 {
                plan.set(home, n, d.rules.sizes[room(home)])
            }
        }
        let changes = shared::transitions(&projected, &plan);
        if !shared::normalize(&projected, &mut plan, &changes, 0) {
            return;
        }
        projected.commit(&shared::transitions(&projected, &plan));
        beds::rebalance_closing(&mut projected, &mut plan, members, false);
        if plan.is_empty() {
            return;
        }
        let mut task = Task::new(T::On, due).with_plan(plan);
        task.fia_target = Some(target);
        task.fia_return = Some(due);
        task.retained = true;
        self.queue.push(task);
        t.fia_queued = true
    }

    pub(super) fn prepare_fia_return(&mut self, t: &mut Task) -> Result<(), String> {
        let (Some(target), Some(due)) = (t.fia_target, t.fia_return) else {
            return Ok(());
        };
        let d = &mut self.data;
        if t.started || !d.has(target) || t.kind != T::On {
            return Ok(());
        }
        let g = d.group(target);
        let recovery = if g != 0 {
            recovery::deadline(d, g)
        } else {
            recovery::Deadline {
                time: None,
                required: if d.spec(target).rest_full {
                    vec![target]
                } else {
                    vec![]
                },
            }
        };
        let capped = g != 0
            && d.return_times.contains_key(&g)
            && self.plan.advanced.group_mood_gap_max_extra_wait_hours > 0.;
        let unknown = recovery
            .required
            .iter()
            .filter(|&&id| {
                !recovery::mood_complete(d, id)
                    && recovery::observed(d, id).is_none()
                    && (d.spec(id).rest_full || !capped)
            })
            .map(|&n| d.game().id(n))
            .collect::<Vec<_>>();
        if !unknown.is_empty() {
            return Err(format!("肥鸭回班等待有效恢复观测：{}", unknown.join("、")));
        }
        t.time = due.max(recovery.time.filter(|&time| time > d.now).unwrap_or(due));
        Ok(())
    }
}
