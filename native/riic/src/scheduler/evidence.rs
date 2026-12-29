//! Only room reads may add work-rate samples or establish a predictive
//! baseline. Card estimates and projected placements cannot do either.
use super::{
    data::{Data, Manager},
    dorm,
    task::{T, Task},
};
use crate::{arrangement::OpSet, model::*, plan::Priority};

impl Data {
    pub fn update_detail(
        &mut self,
        id: Op,
        mood: f64,
        s: Slot,
        read: bool,
        central: bool,
        charge: bool,
    ) -> bool {
        let r = room(s);
        let changed = self.pos(id) != s;
        let working = self.working(id);
        let resting = self.resting(id);
        let now = self.now;
        if read || changed {
            self.estimates.shift_remove(&id);
        }
        if changed
            && resting
            && let Some(i) = self.bed_index(id)
            && self.beds[i].name == id
        {
            self.beds[i].reset()
        }
        let upper = self.spec(id).upper;
        let predictive = self.predictive();
        // A same-clock first measurement admits a new entry to the snapshot.
        // Refreshing an existing baseline does not change the physical mood.
        if read && predictive && (0.0..=24.).contains(&mood) && self.obs(id).baseline.is_none() {
            self.baseline_version += 1;
        }
        // Position changes clear the old recovery lock and idle checks.
        // The work sample below still refers to the previous assignment.
        self.set_position(id, s);
        let obs = self.obs_mut(id);
        if read {
            if predictive && (0.0..=24.).contains(&mood) && obs.baseline.is_none_or(|t| now >= t) {
                obs.baseline = Some(now)
            }
            if working
                && !changed
                && obs.work_sample
                && !obs.prediction
                && mood > 0.
                && obs.mood < 24.
                && !charge
                && let Some(t) = obs.stamp
                && obs.mood - mood > EPS
                && now - t > 29 * MINUTE
            {
                obs.depletion = (obs.mood - mood) / hours(now - t);
            }
            obs.stamp = Some(now);
            obs.work_sample = !charge && mood > 0. && mood < 24.;
            obs.prediction = false;
            obs.idle_check = None
        } else if changed {
            obs.work_sample = false
        }
        if !charge && !dorm(r) && (resting || changed) {
            obs.depletion = 0.
        }
        if !central || read || changed {
            obs.exhaust = None
        }
        obs.mood = mood;
        if s == slot(TRAIN, 0) {
            obs.from_train = true
        } else if !dorm(r) || mood >= 24. {
            obs.from_train = false
        }
        if mood >= 24. {
            obs.clear_recovery()
        }
        if changed && s == self.spec(id).home && !dorm(r) && !self.full_members.is_empty() {
            for names in self.full_members.values_mut() {
                names.retain(|&n| n != id)
            }
        }
        if read {
            if let Some(peers) = self.card_peers.shift_remove(&id)
                && r == self.obs(id).fallback
                && (0.0..=24.).contains(&mood)
            {
                for (name, stamp) in peers {
                    if self.has(name)
                        && self.pos(name) == NONE
                        && self.obs(name).stamp == stamp
                        && mood >= self.spec(name).upper
                    {
                        self.obs_mut(name).idle_check =
                            Some((self.spec(name).upper, self.obs(name).mood, stamp));
                    }
                }
            }
            if mood >= 0. && mood < upper {
                self.obs_mut(id).fallback = NONE
            }
        }
        if dorm(r)
            && let Some(i) = self.bed_index(id)
        {
            // An unchanged occupant keeps the exact observed deadline.
            if changed || self.beds[i].name != id {
                let bed = &mut self.beds[i];
                bed.name = id;
                bed.time = None;
            }
            if self.pending.is_empty() && self.at(s) == id {
                self.beds.confirm(i);
            }
            if self.beds[i].time.is_none() {
                return read;
            }
        }
        read && id == self.plan.fia && self.obs(id).stamp.is_none_or(|t| t < now)
    }
    pub fn invalidate_dorm(&mut self, r: Room) {
        for i in 0..self.beds.len() {
            if room(self.beds[i].position) == r && self.beds[i].time.is_some() {
                self.beds[i].time = None
            }
        }
        let occupants: smallvec::SmallVec<[_; WIDTH]> = self.occupants(r).collect();
        for id in occupants {
            if self.obs(id).recovery.is_some() {
                self.obs_mut(id).recovery = None
            }
        }
    }
    pub fn refresh_timer(&mut self, id: Op, s: Slot, due: i64, central: bool) {
        if !self.has(id) {
            return;
        }
        let obs = self.obs(id);
        let mood = obs.mood;
        let stamp = obs.stamp;
        if dorm(room(s)) && self.pos(id) == s && obs.known() && !obs.prediction {
            self.obs_mut(id).recovery = stamp.map(|t| (s, t, due));
        }
        if let Some(i) = self.recovery_index(s, id) {
            if self.beds[i].name == id && self.beds[i].time.is_some() {
                return;
            }
            let time = if mood != 24.
                && let Some(t) = stamp
            {
                t + ((self.spec(id).upper - mood) * (due - t) as f64 / (24. - mood))
                    .round_ties_even() as i64
            } else {
                due
            };
            let bed = &mut self.beds[i];
            bed.name = id;
            bed.time = Some(time);
            if self.pending.is_empty() && self.at(s) == id {
                self.beds.confirm(i);
            }
        }
        if central {
            let lower = self.spec(id).lower;
            let t = if mood > 0. && lower > 0. {
                self.now
                    + ((due - self.now) as f64 * (mood - lower) / mood).round_ties_even() as i64
            } else {
                due
            };
            self.obs_mut(id).exhaust = Some(self.now.max(t))
        }
    }
    pub fn correct_dorm(&mut self) {
        for i in 0..self.beds.len() {
            let b = self.beds[i];
            let id = b.name;
            if !self.has(id) {
                continue;
            }
            if !self.recovery_bed(&b, id) || self.pos(id) != b.position {
                self.beds[i].reset()
            } else if b.time.is_some_and(|t| t < self.now) {
                let upper = self.spec(id).upper;
                let o = self.obs_mut(id);
                o.depletion = 0.;
                if o.stamp.is_some() && o.mood >= upper {
                    continue;
                }
                o.mood = upper;
                o.stamp = b.time;
                o.prediction = true;
            }
        }
    }
    /// Fill the single-target locks without allocating a map per room.
    pub fn confirmed_targets(&self, out: &mut [Op]) {
        out.fill(NONE);
        if self.recovery_version == 0
            && !self
                .order
                .iter()
                .any(|&n| self.obs(n).recovery_slot != NONE)
        {
            return;
        }
        for &n in self.order.iter() {
            let o = self.obs(n);
            if o.recovery_slot == NONE
                || self.pos(n) != o.recovery_slot
                || self.game().ops[n].single_recovery
            {
                continue;
            }
            if let Some((m, s, v)) = o.manager
                && self.pos(m) == s
                && self.versions[m] == v
                && out[m] == NONE
            {
                out[m] = n;
            }
        }
    }
    fn manager(&self, r: Room, names: &[Op]) -> Option<Manager> {
        if names.len() != self.rules.sizes[r] {
            return None;
        }
        let (i, &id) = names
            .iter()
            .enumerate()
            .find(|&(_, &id)| self.has(id) && self.game().ops[id].single_recovery)?;
        Some((id, slot(r, i), self.versions[id]))
    }
    fn padding(&self, r: Room, exclude: OpSet) -> Vec<Op> {
        let support = self.at(slot(TRAIN, 0));
        let resident: OpSet = self.row(r).into_iter().collect();
        let tier = |id: Op| -> u8 {
            let spec = self.spec(id);
            if self.blacklisted(id) || spec.workaholic || dorm::trade_blocked(self, id, None) {
                return 7;
            }
            if spec.primary_priority != NONE {
                return 0;
            }
            if spec.home == slot(TRAIN, 0) || self.pos(id) == slot(TRAIN, 0) {
                return 5;
            }
            if spec.high() {
                return match spec.priority {
                    Priority::High => 1,
                    Priority::Low => 2,
                    Priority::Standby => 4,
                };
            }
            if self.obs(id).from_train
                || self
                    .rules
                    .owners
                    .iter()
                    .any(|&n| n != self.plan.fia && self.replacements(n).contains(&id))
            {
                5
            } else {
                6
            }
        };
        let mut result: Vec<_> = self
            .order
            .iter()
            .copied()
            .filter(|&id| {
                !exclude.contains(id)
                    && !self.claims.busy.contains(id)
                    && id != support
                    && !self.spec(id).high()
                    && (self.pos(id) == NONE || resident.contains(id) && self.resting(id))
                    && !self.spec(id).limit
                    && self.has_mood(id)
                    && self.mood(id) >= 24.
                    && tier(id) != 7
            })
            .collect();
        result.sort_by_key(|&id| tier(id));
        result
    }

    /// A single recovery skill can be directed by admitting one resident
    /// first. Pending room changes must keep this slot for at least a second.
    pub fn recovery_order(
        &self,
        task: &Task,
        tasks: &[Task],
        r: Room,
        names: &[Op],
    ) -> Option<(Vec<Op>, Op)> {
        if !dorm(r) || task.kind == T::Fia {
            return None;
        }
        let manager = self.manager(r, names)?;
        let (index, &target) = names
            .iter()
            .enumerate()
            .find(|&(i, &id)| id != manager.0 && self.dynamic_dorm(slot(r, i), NONE))?;
        if !self.has(target)
            || self.game().ops[target].single_recovery
            || self.obs(target).mood >= 24.
            || self.spec(target).dorm()
            || self.spec(target).excluded_free
            || dorm::tier(self, target) > 3
        {
            return None;
        }
        let s = slot(r, index);
        let o = self.obs(target);
        if o.recovery_slot == s
            && self.pos(target) == s
            && o.manager == Some(manager)
            && self.pos(manager.0) == manager.1
        {
            return None;
        }
        if tasks.iter().any(|t| {
            t.id != task.id && (task.time..=task.time + SECOND).contains(&t.time) && {
                let n = t.plan.get(s);
                n < CURRENT && n != target
            }
        }) {
            return None;
        }
        let mut kept = Vec::with_capacity(names.len());
        for (i, &id) in names.iter().enumerate() {
            let at = slot(r, i);
            if id == target || id == manager.0 {
                kept.push(id)
            } else if self.dynamic_dorm(at, NONE)
                || self.dorm_replacement(id, at)
                    && (!self.has(id) || self.obs(id).stamp.is_none() || self.obs(id).mood < 24.)
            {
                kept.push(NONE)
            } else if id >= CURRENT {
                return None;
            } else {
                kept.push(id)
            }
        }
        while kept.last() == Some(&NONE) {
            kept.pop();
        }
        if kept.contains(&NONE) {
            let mut reserved: OpSet = names.iter().copied().collect();
            for t in tasks {
                for (s, n) in t.plan.cells() {
                    if t.id != task.id || room(s) != r {
                        reserved.insert(n);
                    }
                }
            }
            let mut padding = self.padding(r, reserved).into_iter();
            for n in &mut kept {
                if *n == NONE {
                    *n = padding.next()?
                }
            }
        }
        Some((kept, target))
    }
    pub fn mark_recovery(&mut self, r: Room, names: &[Op], target: Op, kept: &[Op]) {
        let current = self.row(r);
        if names != current.as_slice()
            && let Some(i) = self.bed_index(target)
            && self.beds[i].name == target
        {
            self.beds[i].time = None;
        }
        if kept
            .iter()
            .any(|&id| !names.contains(&id) && self.obs(id).mood < 24.)
            || self.obs(target).mood >= 24.
        {
            self.clear_recovery(target)
        } else {
            let marker = self.manager(r, names);
            let o = self.obs_mut(target);
            o.recovery_slot = slot(
                r,
                names
                    .iter()
                    .position(|&n| n == target)
                    .expect("recovery target"),
            );
            o.manager = marker;
        }
        self.recovery_version += 1;
    }
}
