use super::{Simulation, T, Task};
use crate::{
    model::*,
    scheduler::{coordination, correction, data::Data, ordinary, retained, urgent},
};
use smallvec::SmallVec;
use std::cell::RefCell;

/// Both ordinary planning and the pre-dispatch vacancy check can defer a
/// shift. Resolve its key against the physical roster, never a preview.
#[derive(Default)]
pub(super) struct Blocked(RefCell<SmallVec<[Op; 4]>>);

impl Blocked {
    pub(super) fn capture(&self, names: &[Op]) {
        if let Some(&first) = names.first() {
            self.0.borrow_mut().push(first)
        }
    }
    pub(super) fn apply(self, sim: &mut Simulation) {
        for n in self.0.into_inner() {
            let key = super::record::DeferralKey::new(sim.data.group(n), sim.data.spec(n).home);
            if !sim.record.deferred.contains(&key) {
                sim.record.deferred.push(key)
            }
        }
    }
}

pub(super) fn triggers(d: &Data, t: &Task) -> Option<Vec<Op>> {
    if !t.requests.is_empty() || t.kind == T::Exhaust {
        Some(if t.coordination {
            retained::remaining(d, t)
        } else if !t.requests.is_empty() {
            t.requests.clone()
        } else {
            t.metadata
                .split(',')
                .filter_map(|s| d.game().resolve(s))
                .collect()
        })
    } else if t.kind == T::Off && !t.urgent_requests.is_empty() {
        Some(t.urgent_requests.clone())
    } else {
        None
    }
}

impl Simulation {
    pub(super) fn update_task(&mut self, t: &Task) {
        if let Some(queued) = self.queue.iter_mut().find(|other| other.id == t.id) {
            queued.clone_from(t)
        }
    }
    pub(super) fn progress(&mut self) {
        retained::progress(&self.data, &mut self.queue);
        for w in &mut self.runtime.waiting {
            retained::progress(&self.data, std::slice::from_mut(&mut w.task))
        }
    }
    /// Task claims are frozen for a preview. The active parent is excluded
    /// from its own conflict checks. Parked owners still reserve their beds.
    pub(super) fn with_options<R>(
        &mut self,
        t: Option<&Task>,
        run: impl FnOnce(&mut Data, &mut Vec<Task>, &ordinary::Options) -> R,
    ) -> R {
        self.sync_forecast();
        let d = &mut self.data;
        let active = t.map(|task| task.id);
        let queued = self.queue.iter().filter(|task| Some(task.id) != active);
        let (names, slots) = coordination::reserved_by(d, queued.clone(), t);
        let pending = ordinary::Pending::capture(
            queued,
            self.runtime
                .waiting
                .iter()
                .filter(|w| Some(w.task.id) != active)
                .map(|w| &w.task),
        );
        let req = t.and_then(|t| triggers(d, t));
        let blocked = Blocked::default();
        let capture = |names: &[Op]| blocked.capture(names);
        let o = ordinary::Options {
            names,
            slots,
            tasks: pending.tasks(),
            retained: Some(pending.queued()),
            request_names: req.as_deref(),
            urgent: t
                .is_some_and(|t| !t.coordination && (t.kind == T::Exhaust || t.exhaust_support)),
            pending_supporters: urgent::pending_supporters(&self.queue),
            on_blocked: Some(&capture),
            ..Default::default()
        };
        let result = run(d, &mut self.queue, &o);
        blocked.apply(self);
        result
    }
    pub(super) fn read_moods(&mut self) {
        let d = &self.data;
        let mut rooms = SmallVec::<[Room; ROOMS]>::new();
        for &n in &d.rules.owners {
            let r = room(d.spec(n).home);
            if d.needs_refresh(n, 2., NONE) && !rooms.contains(&r) {
                rooms.push(r)
            }
        }
        if d.rules.sizes[TRAIN] != 0 && !rooms.contains(&TRAIN) {
            rooms.push(TRAIN)
        }
        for r in rooms {
            let d = &self.data;
            let current = || d.order.iter().copied().filter(|&n| room(d.pos(n)) == r);
            if r == TRAIN && self.runtime.last_train.is_some_and(|t| d.now - t < us(2.5)) {
                let mut indexes = 0;
                for n in current() {
                    if d.pos(n) == d.spec(n).home
                        && !d.claims.busy.contains(n)
                        && !d.claims.waiting.contains(n)
                        && correction::invalid(d, n)
                    {
                        indexes |= 1 << (d.pos(n) % WIDTH)
                    }
                }
                if indexes != 0 {
                    self.read_room(r, indexes)
                }
                continue;
            }
            let mut occupants = current().peekable();
            if occupants.peek().is_some()
                && occupants.all(|n| {
                    let age = d.game().read_age(n, 2.5);
                    d.obs(n).stamp.is_some_and(|t| t > d.now - us(age))
                })
            {
                continue;
            }
            if r == TRAIN {
                self.runtime.last_train = Some(d.now)
            }
            self.read_room(r, if r == CENTRAL { u8::MAX } else { 0 })
        }
    }
    pub(super) fn corrections(
        &mut self,
        force: bool,
        current: Option<usize>,
        skip_dorm: bool,
    ) -> Option<usize> {
        let extra = self
            .runtime
            .waiting
            .iter()
            .map(|w| w.task.clone())
            .collect::<Vec<_>>();
        let (id, skip) = correction::schedule(
            &self.data,
            &mut self.queue,
            force,
            current,
            skip_dorm,
            &extra,
        );
        if skip {
            self.runtime.flags.skip()
        }
        id
    }
}
