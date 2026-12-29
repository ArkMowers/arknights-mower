use crate::scheduler::backup::{admission, merge_refresh};
// Reading a physical room is separate from confirming an arrangement.
// A failed preview cannot make a speculative cooldown look like a reading.
use super::Simulation;
use crate::{
    arrangement::OpSet,
    model::*,
    scheduler::{
        data::Data,
        task::{self, T, Task},
    },
};

#[derive(Default)]
pub(super) struct Read<'a> {
    pub indexes: u8,
    pub departing: Option<&'a [Op]>,
    pub confirmed: Option<&'a [Op]>,
    pub measured: OpSet,
}

impl Simulation {
    pub fn observe_initial(&mut self) {
        for r in 0..ROOMS {
            if self.data.rules.sizes[r] != 0 {
                self.read_room(r, if r == CENTRAL { u8::MAX } else { 0 });
            }
        }
        self.sync_clock();
        self.runtime.read_initial = true;
        self.runtime.initial_pending = true;
    }
    pub fn read_room(&mut self, r: Room, indexes: u8) {
        self.observe(
            r,
            None,
            Read {
                indexes,
                ..Read::default()
            },
        );
    }
    pub(super) fn observe(
        &mut self,
        r: Room,
        mut task: Option<&mut Task>,
        request: Read<'_>,
    ) -> OpSet {
        self.sync_clock();
        let n = self.data.rules.sizes[r];
        let mut names = [NONE; WIDTH];
        names[..n].copy_from_slice(self.physical.occupants(r, n));
        let names = &names[..n];
        let recognized: OpSet = names.iter().copied().collect();
        let fia = task.as_ref().is_some_and(|t| t.kind == T::Fia);
        let now = self.data.now;
        let mut indexes = request.indexes;
        if dorm(r) && !fia {
            for i in 0..n {
                let id = self.data.rules.primary[slot(r, i)];
                if id == FREE || id == self.plan.fia {
                    indexes |= 1 << i
                }
            }
        }
        let mut measured = OpSet::default();
        for (i, &id) in names.iter().enumerate() {
            if !self.data.has(id) {
                continue;
            }
            let s = slot(r, i);
            let was = self.data.pos(id);
            let working = self.data.working(id);
            let departing = request
                .departing
                .is_some_and(|p| i < p.len() && p[i] != CURRENT && !p.contains(&id));
            let requested = indexes & (1 << i) != 0;
            let read = if fia && dorm(r) {
                requested
                    && (id == self.plan.fia
                        || task
                            .as_ref()
                            .is_some_and(|t| t.metadata == self.plan.game.id(id)))
            } else {
                departing && !fia
                    || was != s
                    || self.data.needs_refresh(id, 2., r)
                    || requested
                    || task::find(&self.queue, |t| !t.kind.run()).is_some_and(|t| t.kind == T::On)
            };
            let real = self.physical.mood[id];
            let display = if read {
                real
            } else {
                self.data.current_mood(id)
            };
            let charge = fia
                && task.as_ref().is_some_and(|t| !t.plan.is_empty())
                && (dorm(r) || self.data.resting(id));
            let mood = if read { real } else { self.data.obs(id).mood };
            let missing = self
                .data
                .update_detail(id, mood, s, read, r == CENTRAL, charge);
            if room(was) != r {
                self.room_changed(id, !working && !dorm(r), task.as_deref());
            }
            if read && departing && !dorm(r) {
                measured.insert(id);
            }
            if let Some(t) = task.as_deref_mut() {
                admission(&mut self.data, t, id, was);
                if read
                    && t.idle_names
                        .get(&r)
                        .is_some_and(|names| names.contains(&id))
                {
                    t.idle_names.get_mut(&r).unwrap().retain(|&n| n != id);
                    if real >= self.data.spec(id).upper {
                        self.data.idle.get_or_insert(now);
                    }
                }
            }
            if missing || requested {
                let rate = self.rate(id, r);
                let remaining = if dorm(r) { 24. - real } else { real };
                let op = self.data.spec(id);
                let full_timer = op.exhaust && real <= op.lower + 2. && !dorm(r) && r != TRAIN;
                if r == CENTRAL && (display == 24. && !full_timer || real > 0. && rate >= 0.) {
                    self.data.obs_mut(id).exhaust = None;
                    continue;
                }
                let due = if display == 24. && !full_timer
                    || matches!(r, MEETING | FACTORY) && !read
                    || rate == 0.
                {
                    now
                } else {
                    now + us((remaining / rate.abs()).max(0.))
                };
                self.data.refresh_timer(id, s, due, r == CENTRAL);
            }
        }
        for &id in self.data.order.clone().iter() {
            if room(self.data.pos(id)) != r || recognized.contains(id) {
                continue;
            }
            let obs = self.data.obs(id);
            let strict = task
                .as_ref()
                .is_some_and(|t| t.strict && t.metadata == self.plan.game.id(id));
            let dorm_departure = dorm(r)
                && task.as_ref().is_some_and(|t| {
                    t.plan.has(r)
                        && request.confirmed.unwrap_or_else(|| t.plan.row(r)) == names
                        && self.data.has_mood(id)
                        && !obs.prediction
                        && (obs.mood >= self.data.spec(id).upper
                            || strict
                                && self.data.spec(id).limit
                                && t.limit
                                    .is_none_or(|limit| limit == self.data.spec(id).upper))
                });
            let measured_departure = dorm_departure
                || !dorm(r)
                    && request.measured.contains(id)
                    && obs.stamp == Some(now)
                    && !obs.prediction;
            if let Some(i) = self.data.bed_index(id)
                && self.data.beds[i].name == id
            {
                self.data.beds[i].reset()
            }
            if measured_departure {
                self.data.obs_mut(id).depletion = 0.
            }
            self.data.set_position(id, NONE);
            self.room_changed(id, false, task.as_deref());
            if !measured_departure {
                let mood = self.physical.mood[id];
                let op = self.data.spec(id);
                if !self.data.predictive()
                    && dorm(r)
                    && op.high()
                    && op.rest_full
                    && !op.workaholic
                    && !op.dorm()
                    && mood >= 0.
                    && mood < op.upper
                {
                    let obs = self.data.obs_mut(id);
                    obs.mood = mood;
                    obs.stamp = Some(now);
                    obs.prediction = false;
                    obs.depletion = 0.
                } else {
                    self.data.obs_mut(id).stamp = None
                }
            }
            if dorm(r) && strict {
                self.data.obs_mut(id).release_limit = Some(self.data.spec(id).upper)
            }
            if self.data.rules.free_room
                && let Some(t) = task.as_ref()
                && t.kind != T::Off
                && let Some(i) = self.queue.iter().position(|x| {
                    x.failure.is_none()
                        && x.kind == T::Release
                        && x.metadata.contains(self.plan.game.id(id))
                })
                && self.queue[i].id != t.id
            {
                self.queue[i].remove_release(&self.plan.game, id);
                if self.queue[i].plan.is_empty() {
                    self.queue.remove(i);
                }
            }
        }
        if let Some(t) = task
            && !t.idle_groups.is_empty()
        {
            t.idle_groups.retain(|_, members| {
                if !members.iter().all(|&n| self.data.resting(n)) {
                    return true;
                }
                self.data
                    .refresh_idle(true, Some(members.iter().copied().collect()));
                false
            })
        }
        measured
    }
    fn room_changed(&mut self, id: Op, started: bool, active: Option<&Task>) {
        self.sync_clock();
        if !self.runtime.changed_rules {
            return;
        }
        if started {
            self.queue.retain_mut(|t| {
                if t.kind != T::On
                    || self.runtime.active == Some(t.id)
                    || !t.plan.contains(id) && !t.intent.as_ref().is_some_and(|a| a.contains(id))
                {
                    return true;
                }
                if !t.backup_active
                    && let Some(intent) = t.intent.take()
                {
                    t.plan = intent;
                    t.conditions = None;
                    t.backup_group = None
                }
                t.plan.clear_name(id);
                t.plan.names().next().is_some()
            });
        }
        let spec = self.data.spec(id);
        let mut flags = (
            spec.refresh_drained,
            spec.refresh_trading,
            spec.refresh_rooms,
        );
        if let Some(&old) = active.and_then(|t| t.refresh_rules.get(&id)) {
            flags = merge_refresh(old, flags)
        }
        if !self.plan.theoretical && flags.1 {
            if flags.2 == 0 {
                for &r in &self.runtime.run_rooms {
                    refresh_order(&mut self.queue, self.data.now, r)
                }
            } else {
                for r in OUTPUT..ROOMS {
                    if flags.2 & (1 << r) != 0 {
                        refresh_order(&mut self.queue, self.data.now, r)
                    }
                }
            }
        }
        if !flags.0 {
            return;
        }
        let mut solved = OpSet::default();
        for &worker in self.data.order.clone().iter() {
            if !self.data.spec(worker).exhaust || solved.contains(worker) {
                continue;
            }
            if let Some(i) = self.queue.iter().position(|t| {
                t.kind == T::Exhaust
                    && t.failure.is_none()
                    && t.time > self.data.now + MINUTE
                    && t.metadata.contains(self.plan.game.id(worker))
            }) {
                let task = self.queue.remove(i);
                for id in task
                    .metadata
                    .split(',')
                    .filter_map(|s| self.plan.game.resolve(s))
                {
                    solved.insert(id);
                    if self.data.has(id) {
                        invalidate_exhaust(&mut self.data, id)
                    }
                }
            } else {
                invalidate_exhaust(&mut self.data, worker)
            }
        }
        if !solved.is_empty() {
            self.queue.push(Task::new(T::Empty, self.data.now))
        }
    }
}
fn invalidate_exhaust(d: &mut Data, id: Op) {
    if (d.resting(id) || d.pos(id) == NONE && d.obs(id).depletion == 0.)
        && d.observed_full(id)
        && !d.obs(id).prediction
    {
        return;
    }
    d.obs_mut(id).stamp = None
}
pub fn refresh_order(q: &mut Vec<Task>, now: i64, r: Room) {
    let limit = now + 15 * MINUTE;
    let matches =
        |t: &Task| t.failure.is_none() && t.kind == T::RunOrder && t.metadata.contains(ROOM_IDS[r]);
    if let Some(task) = q.iter().find(|t| matches(t) && t.time > limit) {
        let index = q.iter().position(|t| t.equals(task)).unwrap();
        q.remove(index);
    }
    if let Some(task) = q.iter().find(|t| matches(t) && t.time < limit)
        && task.time > now
    {
        let time = q
            .first()
            .filter(|t| t.kind != T::Fia)
            .map_or(now, |t| t.time - SECOND);
        let index = q.iter().position(|t| t.equals(task)).unwrap();
        q.remove(index);
        q.push(Task::new(T::Refresh, time).meta(ROOM_IDS[r]));
    }
}
