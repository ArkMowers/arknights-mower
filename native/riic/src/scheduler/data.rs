//! Scheduling evidence. Physical occupants and energy live in the integrator.
//! A speculative arrangement shares immutable rules and unmodified observation
//! pages. Dropping it discards its bed reservations and position changes.
use super::shared;
use crate::{
    arrangement::{Arrangement, OpSet},
    catalog::GameData,
    conditions::Selection,
    model::*,
    plan::{Plan, Rules, Spec},
};
use indexmap::IndexMap;
use std::sync::Arc;
mod beds;
mod positions;
mod storage;
#[cfg(test)]
mod tests;
pub use beds::Beds;
pub use positions::Positions;
pub use storage::{Column, EvidenceMap, ShiftState, Transitions};

pub type Manager = (Op, Slot, u32);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Bed {
    pub position: Slot,
    pub name: Op,
    pub time: Option<i64>,
    pub auto_free: bool,
    pub group: bool,
}
impl Bed {
    pub fn reset(&mut self) {
        self.name = NONE;
        self.time = None
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Observation {
    pub mood: f64,
    pub stamp: Option<i64>,
    pub depletion: f64,
    pub exhaust: Option<i64>,
    pub prediction: bool,
    pub fallback: Room,
    pub release_limit: Option<f64>,
    pub work_sample: bool,
    pub from_train: bool,
    pub idle_check: Option<(f64, f64, Option<i64>)>,
    pub recovery_slot: Slot,
    pub manager: Option<Manager>,
    pub recovery: Option<(Slot, i64, i64)>,
    pub baseline: Option<i64>,
}
impl Default for Observation {
    fn default() -> Self {
        Self {
            mood: 24.,
            stamp: None,
            depletion: 0.,
            exhaust: None,
            prediction: false,
            fallback: NONE,
            release_limit: None,
            work_sample: true,
            from_train: false,
            idle_check: None,
            recovery_slot: NONE,
            manager: None,
            recovery: None,
            baseline: None,
        }
    }
}
impl Observation {
    pub fn clear_recovery(&mut self) {
        self.recovery_slot = NONE;
        self.manager = None;
        self.recovery = None;
    }
    pub fn known(&self) -> bool {
        self.stamp.is_some() && (0.0..=24.).contains(&self.mood)
    }
    #[inline]
    fn extrapolate(&self, now: i64) -> f64 {
        let mood = self
            .stamp
            .map_or(self.mood, |t| self.mood - self.depletion * hours(now - t));
        if (0.0..=24.).contains(&mood) {
            mood
        } else {
            self.mood
        }
    }
}

const PAGE: usize = 8;
type Page = [Observation; PAGE];

/// A projected board generally inherits task claims unchanged.
#[derive(Clone, Default)]
pub struct Claims {
    pub supporters: IndexMap<Op, Vec<Op>>,
    pub waiting: OpSet,
    pub busy: OpSet,
    pub excluded: OpSet,
    /// Prevent same-preview readmission after a backup dorm exclusion ends.
    pub extra_blacklist: OpSet,
    pub reserved: OpSet,
    pub reserved_beds: IndexMap<Slot, Op>,
}
#[derive(Clone)]
pub struct Data {
    pub plan: Arc<Plan>,
    pub rules: Arc<Rules>,
    pub selection: Selection,
    pub order: Arc<[Op]>,
    pub registered: OpSet,
    pub now: i64,
    pub beds: Beds,
    pub positions: Positions,
    // Both masks use the primary's home slot, not the current workplace.
    pub(super) idle_owners: u128,
    pub(super) working_owners: u128,
    pub versions: Column<u32>,
    pub(super) groups: Arc<Vec<Group>>,
    pub(crate) binding_revision: u64,
    observations: Column<Arc<Page>>,
    // Only a card search records its idle peers. Keep this sparse evidence
    // separate so detaching an observation page copies fixed-size records.
    pub(crate) card_peers: EvidenceMap<Vec<(Op, Option<i64>)>>,
    pub snapshot: Option<(i64, Arc<Vec<f64>>)>,
    pub(crate) baseline_version: u32,
    pub forecast_moods: Option<Arc<Vec<f64>>>,
    pub products: [Product; ROOMS],
    pub inventory: Option<[f64; 6]>,
    // Extrapolation follows the last observed roster throughout a chain
    // of speculative arrangements, including moves in nested previews.
    observed_resting: OpSet,
    pub(super) temporary: OpSet,
    projected: bool,
    pub changed: OpSet,
    pub pending: Transitions,
    pub shifts: ShiftState,
    pub full_members: EvidenceMap<Vec<Op>>,
    pub return_times: EvidenceMap<i64>,
    /// Last confirmed dorm-to-home shift per group. Previews only read it.
    pub last_return: EvidenceMap<i64>,
    pub claims: Arc<Claims>,
    pub estimates: EvidenceMap<(f64, i64)>,
    pub idle: Option<i64>,
    pub party: Option<i64>,
    pub recovery_version: u32,
}
impl Data {
    pub fn claims_mut(&mut self) -> &mut Claims {
        Arc::make_mut(&mut self.claims)
    }

    pub fn new(plan: Arc<Plan>) -> Self {
        let rules = plan.initial.clone();
        let n = plan.game.len();
        // Empty observation pages are identical and detach on the first write.
        let empty = Arc::new(std::array::from_fn(|_| Observation::default()));
        let mut data = Self {
            selection: Selection::default(),
            now: 0,
            order: rules.order.clone().into(),
            registered: rules.order.iter().copied().collect(),
            beds: Self::build_beds(&rules, &[]).into(),
            positions: Positions::new(n),
            idle_owners: rules.owner_slots,
            working_owners: 0,
            versions: vec![1; n].into(),
            groups: rules.initial_groups.clone(),
            binding_revision: 0,
            observations: vec![empty; n.div_ceil(PAGE)].into(),
            card_peers: EvidenceMap::default(),
            snapshot: None,
            baseline_version: 0,
            forecast_moods: None,
            products: rules.products,
            inventory: None,
            observed_resting: OpSet::default(),
            temporary: OpSet::default(),
            projected: false,
            changed: OpSet::default(),
            pending: Transitions::new(),
            shifts: ShiftState::default(),
            full_members: EvidenceMap::default(),
            return_times: EvidenceMap::default(),
            last_return: EvidenceMap::default(),
            claims: Arc::new(Claims {
                excluded: rules.excluded,
                ..Default::default()
            }),
            estimates: EvidenceMap::default(),
            idle: None,
            party: None,
            recovery_version: 0,
            plan,
            rules,
        };
        data.initialize(OpSet::default());
        data.beds.settled();
        data
    }
    fn initialize(&mut self, previous: OpSet) {
        for &op in self.order.clone().iter() {
            let filler = self.game().is_filler(op);
            if filler && self.obs(op).stamp.is_none() {
                self.obs_mut(op).stamp = Some(self.now)
            }
            if !previous.contains(op) && op != self.plan.fia {
                let upper = self.spec(op).upper;
                if upper != 24. {
                    self.obs_mut(op).mood = upper;
                }
            }
        }
    }
    fn build_beds(rules: &Rules, old: &[Bed]) -> Vec<Bed> {
        rules
            .beds
            .iter()
            .map(|&s| (s, false))
            .chain(rules.group_beds.iter().map(|&s| (s, true)))
            .map(|(s, group)| {
                let prior = old.iter().find(|b| b.group == group && b.position == s);
                Bed {
                    position: s,
                    group,
                    auto_free: !group && rules.auto_free & (1 << s) != 0,
                    time: prior.and_then(|b| b.time),
                    name: prior.map_or(NONE, |b| b.name),
                }
            })
            .collect()
    }
    pub fn change_rules(&mut self, selection: Selection) -> Result<(), String> {
        self.selection = selection;
        let rules = self.plan.rules(selection.plans)?;
        let old = std::mem::replace(&mut self.rules, rules);
        let previous = self.registered;
        // A preview can select the same compiled rules several times. Its
        // registration order already starts with these primaries and covers,
        // and the bed definitions still match. Reset live bindings and claims
        // even then. The initial and backup rules can share a selection mask.
        let changed = !Arc::ptr_eq(&old, &self.rules);
        if changed {
            let mut present = OpSet::default();
            let mut order = Vec::with_capacity(self.order.len().max(self.rules.order.len()));
            order.extend(
                self.rules
                    .order
                    .iter()
                    .copied()
                    .filter(|&id| !self.game().is_filler(id))
                    .chain(self.order.iter().copied())
                    .chain(self.rules.order.iter().copied())
                    .filter(|&id| present.insert(id)),
            );
            if order.as_slice() != self.order.as_ref() {
                self.positions.reorder(&order);
                self.order = order.into();
            }
            self.registered = present;
            self.idle_owners = 0;
            self.working_owners = 0;
            for &id in &self.rules.clone().owners {
                self.track_owner(id, self.pos(id));
            }
            self.beds = Self::build_beds(&self.rules, &self.beds).into();
        }
        self.groups = self.rules.initial_groups.clone();
        self.binding_revision += 1;
        if !self.claims.busy.is_empty()
            || self.claims.excluded != self.rules.excluded
            || !self.claims.extra_blacklist.is_empty()
        {
            let excluded = self.rules.excluded;
            let claims = self.claims_mut();
            claims.busy = OpSet::default();
            claims.excluded = excluded;
            claims.extra_blacklist = OpSet::default();
        }
        self.pending.clear();
        self.recovery_version = 0;
        self.initialize(previous);
        if changed {
            self.retime_beds(&old);
        }
        self.commit_bindings(&Transitions::new(), self.rules.follower_slots);
        Ok(())
    }
    fn retime_beds(&mut self, old: &Rules) {
        for i in 0..self.rules.beds.len() {
            let bed = self.beds[i];
            let Some(due) = bed.time else { continue };
            let op = bed.name;
            if !self.has(op) {
                continue;
            }
            let (before, upper) = (old.workers[op].upper, self.spec(op).upper);
            if before == upper {
                continue;
            }
            let obs = self.obs(op);
            self.beds[i].time = if self.has_mood(op) && obs.mood >= upper {
                Some(self.now)
            } else if self.has_mood(op)
                && before > obs.mood
                && let Some(t) = obs.stamp
            {
                Some(
                    t + ((due - t) as f64 * (upper - obs.mood) / (before - obs.mood))
                        .round_ties_even() as i64,
                )
            } else {
                self.obs_mut(op).stamp = None;
                None
            };
        }
    }
    #[inline]
    pub fn game(&self) -> &GameData {
        &self.plan.game
    }
    #[inline]
    pub fn has(&self, op: Op) -> bool {
        self.registered.contains(op)
    }
    #[inline]
    pub fn spec(&self, op: Op) -> &Spec {
        &self.rules.workers[op]
    }
    #[inline]
    pub fn obs(&self, op: Op) -> &Observation {
        &self.observations[op / PAGE][op % PAGE]
    }
    #[inline]
    pub fn obs_mut(&mut self, op: Op) -> &mut Observation {
        &mut Arc::make_mut(&mut self.observations[op / PAGE])[op % PAGE]
    }
    #[inline]
    pub fn pos(&self, op: Op) -> Slot {
        self.positions.get(op).copied().map_or(NONE, Position::slot)
    }
    #[inline]
    pub fn resting(&self, op: Op) -> bool {
        dorm(room(self.pos(op)))
    }
    #[inline]
    pub fn working(&self, op: Op) -> bool {
        let s = self.pos(op);
        s != NONE && !dorm(room(s))
    }
    #[inline]
    pub fn group(&self, op: Op) -> Group {
        self.groups.get(op).copied().unwrap_or_default()
    }
    pub fn members(&self, g: Group) -> Vec<Op> {
        // Rules list each binding in registration order. A follower may
        // currently belong to another group, and group zero includes fillers.
        let source: &[Op] = if g == 0 {
            &self.order
        } else {
            self.rules.members.get(g).map_or(&[], Vec::as_slice)
        };
        source
            .iter()
            .copied()
            .filter(|&op| self.group(op) == g)
            .collect()
    }
    pub fn request_groups(&self, names: &[Op]) -> smallvec::SmallVec<[Group; 4]> {
        let mut groups = smallvec::SmallVec::new();
        for &id in names {
            let g = self.group(id);
            if g != 0 && self.spec(id).anchor() && !groups.contains(&g) {
                groups.push(g)
            }
        }
        groups
    }
    pub fn group_resting(&self, g: Group) -> bool {
        self.shifts
            .get(&g)
            .copied()
            .unwrap_or_else(|| self.infer_resting(g))
    }
    fn infer_resting(&self, g: Group) -> bool {
        self.rules.members[g]
            .iter()
            .any(|&id| self.group(id) == g && self.spec(id).anchor() && self.resting(id))
    }
    pub fn commit(&mut self, transitions: &Transitions) {
        self.commit_bindings(transitions, 0);
    }
    fn commit_bindings(&mut self, transitions: &Transitions, mut affected: u128) {
        if !self.shifts.covers(self.rules.group_mask) {
            for &g in &self.rules.groups {
                if self.shifts.get(&g).is_none() {
                    let off = self.infer_resting(g);
                    self.shifts.insert(g, off);
                }
            }
        }
        for (&g, &off) in transitions {
            if self.shifts.insert(g, off) != Some(off) {
                self.full_members.shift_remove(&g);
                self.return_times.shift_remove(&g);
            }
        }
        let mut changed = self.shifts.take_changed();
        if changed == u128::MAX {
            affected |= self.rules.follower_slots;
        } else {
            while changed != 0 {
                let g = changed.trailing_zeros() as usize;
                changed &= changed - 1;
                affected |= self
                    .rules
                    .group_followers
                    .get(g)
                    .copied()
                    .unwrap_or_default();
            }
        }
        while affected != 0 {
            let home = affected.trailing_zeros() as usize;
            affected &= affected - 1;
            self.beds.invalidate(self.rules.bed_indexes[home]);
            let op = self.rules.primary[home];
            let s = self.spec(op);
            // Independent and single-shift followers keep the binding compiled
            // by init_bindings. A shared follower keeps any still-active group.
            if s.independent() || s.shift_group != 0 {
                continue;
            }
            let current = self.group(op);
            if current != 0 && self.group_resting(current) {
                continue;
            }
            if let Some(next) = s
                .bindings
                .iter()
                .map(|b| b.group)
                .find(|&g| g != 0 && self.group_resting(g))
            {
                Arc::make_mut(&mut self.groups)[op] = next;
                self.binding_revision += 1;
            }
        }
    }
    #[inline]
    pub fn at(&self, s: Slot) -> Op {
        self.positions.first().get(s).copied().unwrap_or(NONE)
    }
    pub fn row(&self, r: Room) -> crate::arrangement::Row {
        let len = if r == TRAIN { 2 } else { self.rules.sizes[r] };
        let start = slot(r, 0);
        crate::arrangement::Row::from_slice(&self.positions.last()[start..start + len])
    }
    /// A read can still see workers beyond the new room size after a rule
    /// change. Only overlapping observations need the full registry.
    pub(crate) fn occupants(&self, r: Room) -> impl Iterator<Item = Op> + '_ {
        let slots = slot(r, 0)..slot(r, WIDTH);
        let first = &self.positions.first()[slots.clone()];
        let overlap = first != &self.positions.last()[slots];
        let ids = if overlap { &self.order[..] } else { first };
        ids.iter()
            .copied()
            .filter(move |&n| n != NONE && (!overlap || room(self.pos(n)) == r))
    }
    pub(crate) fn departures(
        &self,
        r: Room,
        recognized: &OpSet,
    ) -> smallvec::SmallVec<[Op; WIDTH]> {
        let mut missing = self.occupants(r).filter(|&n| !recognized.contains(n));
        let Some(id) = missing.next() else {
            return smallvec::SmallVec::new();
        };
        if missing.next().is_none() {
            return smallvec::smallvec![id];
        }
        // Multiple departures can affect the queue in registration order.
        self.order
            .iter()
            .copied()
            .filter(|&n| room(self.pos(n)) == r && !recognized.contains(n))
            .collect()
    }
    fn track_owner(&mut self, id: Op, s: Slot) {
        let home = self.spec(id).home;
        if home == NONE {
            return;
        }
        let bit = 1 << home;
        self.idle_owners &= !bit;
        self.working_owners &= !bit;
        if s == NONE {
            self.idle_owners |= bit;
        } else if !dorm(room(s)) {
            self.working_owners |= bit;
        }
    }
    pub(crate) fn assign_position(&mut self, id: Op, s: Slot) {
        self.track_owner(id, s);
        let old = self.pos(id);
        if old != NONE {
            self.beds.invalidate(self.rules.bed_indexes[old]);
        }
        if s != NONE {
            self.beds.invalidate(self.rules.bed_indexes[s]);
        }
        self.positions.assign(id, s, &self.order, self.has(id))
    }
    pub fn set_position(&mut self, id: Op, s: Slot) {
        let old = self.pos(id);
        if old == s {
            return;
        }
        let diff_room = room(old) != room(s);
        if !self.projected && diff_room {
            if dorm(room(s)) {
                self.observed_resting.insert(id);
            } else {
                self.observed_resting.remove(id);
            }
        }
        self.assign_position(id, s);
        self.versions[id] += u32::from(diff_room) + u32::from(index_changed(old, s));
        if diff_room && !dorm(room(s)) {
            self.temporary.remove(id);
        }
        let obs = self.obs_mut(id);
        obs.clear_recovery();
        if diff_room {
            obs.idle_check = None;
            if s != NONE {
                obs.release_limit = None
            }
            if room(s) != obs.fallback {
                obs.fallback = NONE;
                self.card_peers.shift_remove(&id);
            }
        }
    }
    pub fn clear_recovery(&mut self, id: Op) {
        self.obs_mut(id).clear_recovery()
    }
    pub(crate) fn forecast_into(&self, moods: &mut [f64], rates: &mut crate::skills::Rates) {
        let board = Board {
            products: self.products,
            slots: *self.positions.last(),
        };
        for &id in self.order.iter() {
            moods[id] = self.obs(id).mood;
        }
        self.game()
            .book()
            .forecast_into(self.game(), &self.plan.layout, &board, moods, rates)
    }
    pub fn predictive(&self) -> bool {
        self.plan.advanced.test_mood_calculation
    }
    pub fn update_snapshot(&mut self, morale: &[f64]) {
        if !self.predictive() {
            return;
        }
        let values = self
            .snapshot
            .get_or_insert_with(|| (self.now, Arc::new(vec![-1.; morale.len()])));
        values.0 = self.now;
        let moods = Arc::make_mut(&mut values.1);
        for &id in self.order.iter() {
            let obs = &self.observations[id / PAGE][id % PAGE];
            moods[id] = if obs.baseline.is_some_and(|t| t <= self.now)
                && (0.0..=24.).contains(&morale[id])
            {
                morale[id]
            } else {
                -1.
            };
        }
    }
    #[inline]
    fn calculated(&self, id: Op) -> Option<f64> {
        let (time, values) = self.snapshot.as_ref()?;
        (*time == self.now && room(self.pos(id)) != TRAIN).then(|| values[id])
    }
    #[inline]
    pub fn current_mood(&self, id: Op) -> f64 {
        self.calculated(id)
            .unwrap_or_else(|| self.obs(id).extrapolate(self.now))
    }
    #[inline]
    pub fn has_mood(&self, id: Op) -> bool {
        // Extrapolation falls back to the observed mood whenever it would
        // leave [0, 24]. A current snapshot takes priority even when invalid.
        self.has(id)
            && self
                .calculated(id)
                .map_or_else(|| self.obs(id).known(), |v| (0.0..=24.).contains(&v))
    }
    pub fn observed_full(&self, id: Op) -> bool {
        self.has(id) && self.obs(id).known() && self.obs(id).mood >= self.spec(id).upper
    }
    #[inline]
    pub fn mood(&self, id: Op) -> f64 {
        if let Some(v) = self.calculated(id) {
            v
        } else if self.has(id) && self.obs(id).known() {
            self.obs(id).extrapolate(self.now)
        } else {
            24.
        }
    }
    pub fn actual_mood(&self, id: Op) -> Option<(f64, i64)> {
        let measured = if self.has(id) {
            let obs = self.obs(id);
            let value = self.calculated(id);
            obs.stamp
                .filter(|&t| {
                    !obs.prediction
                        && t <= self.now
                        && (0.0..=24.).contains(&value.unwrap_or(obs.mood))
                })
                .map(|t| (t, obs, value))
        } else {
            None
        };
        if !self.estimates.is_empty()
            && let Some(&(m, t)) = self.estimates.get(&id)
            && (0.0..=24.).contains(&m)
            && (0..HOUR).contains(&(self.now - t))
            && measured.is_none_or(|(stamp, _, _)| t > stamp)
        {
            return Some((m, t));
        }
        let (t, obs, value) = measured?;
        let resting = self.observed_resting.contains(id);
        Some((
            if resting {
                obs.mood
            } else {
                value.unwrap_or_else(|| obs.extrapolate(self.now))
            },
            t,
        ))
    }
    #[inline]
    pub fn scheduled_mood(&self, id: Op) -> Option<(f64, i64)> {
        if self.predictive()
            && let Some((t, m)) = &self.snapshot
        {
            let value = *m.get(id)?;
            return (*t == self.now && (0.0..=24.).contains(&value)).then_some((value, *t));
        }
        self.actual_mood(id)
    }
    #[inline]
    pub fn candidate_mood(&self, id: Op) -> Option<f64> {
        self.scheduled_mood(id).map(|(m, _)| m)
    }
    pub fn predict_exhaust(&self, id: Op) -> i64 {
        let spec = self.spec(id);
        let op = self.obs(id);
        let fallback = self.now + 24 * HOUR;
        if spec.workaholic || spec.exhaust || matches!(room(spec.home), FACTORY | TRAIN) {
            return fallback;
        }
        let remaining = op.mood - spec.lower;
        if let Some(t) = op.stamp
            && op.depletion > 0.
        {
            let predicted = t + us(remaining / op.depletion - 0.5);
            return op.exhaust.map_or(predicted, |x| x.min(predicted));
        }
        if remaining <= 0. { self.now } else { fallback }
    }
    pub fn needs_refresh(&self, id: Op, after: f64, r: Room) -> bool {
        let age = self.game().read_age(id, after);
        self.obs(id).stamp.is_none_or(|t| t + us(age) < self.now)
            || dorm(r) && !self.spec(id).dorm()
    }
    pub fn threshold(&self, id: Op) -> f64 {
        self.spec(id).threshold(&self.plan, self.group(id))
    }
    pub fn rescue(&self, id: Op) -> f64 {
        let s = self.spec(id);
        s.lower + (s.upper - s.lower) * self.threshold(id) * self.plan.advanced.rescue_threshold
    }
    pub fn replacements(&self, id: Op) -> &[Op] {
        self.spec(id).candidates(self.group(id))
    }
    pub fn candidates(&self, id: Op) -> Vec<Op> {
        self.candidate_list(id).into_vec()
    }
    pub fn candidate_list(&self, id: Op) -> smallvec::SmallVec<[Op; 8]> {
        self.rank_candidates(id, self.replacements(id))
    }
    pub fn rank_candidates(&self, id: Op, raw: &[Op]) -> smallvec::SmallVec<[Op; 8]> {
        let s = self.spec(id);
        let mut out: smallvec::SmallVec<[Op; 8]> = raw
            .iter()
            .copied()
            .filter(|&n| {
                n != FREE
                    && !(s.dorm()
                        && self.has_mood(n)
                        && self.spec(n).limit
                        && self.mood(n) >= self.spec(n).upper)
            })
            .collect();
        if id != self.plan.fia {
            if !s.dorm() {
                out.sort_by_key(|&n| self.has_mood(n) && self.current_mood(n) <= self.spec(n).lower)
            } else if self.group(id) != 0 {
                let rank = |n| {
                    if self.has(n) && self.obs(n).known() {
                        self.current_mood(n)
                    } else {
                        25.
                    }
                };
                out.sort_by(|&a, &b| rank(a).total_cmp(&rank(b)))
            }
        }
        out
    }
    pub fn complete(&self, id: Op) -> bool {
        self.has(id)
            && self.spec(id).limit
            && self.candidate_mood(id).is_some_and(|m| {
                m >= self.spec(id).upper
                    || self.pos(id) == NONE
                        && self.obs(id).release_limit == Some(self.spec(id).upper)
            })
    }
    pub fn blacklisted(&self, id: Op) -> bool {
        self.spec(id).blacklisted || self.claims.extra_blacklist.contains(id)
    }
    pub fn free_excluded(&self, id: Op) -> bool {
        self.has(id)
            && self.spec(id).excluded_free
            && !self.spec(id).workaholic
            && !self.blacklisted(id)
    }
    pub fn idle_checked(&self, id: Op) -> bool {
        self.has(id)
            && self.pos(id) == NONE
            && self.obs(id).idle_check.is_some_and(|(upper, m, t)| {
                upper >= self.spec(id).upper && m == self.obs(id).mood && t == self.obs(id).stamp
            })
    }
    pub fn refresh_idle(&mut self, force: bool, names: Option<OpSet>) -> bool {
        if !force && self.idle.is_none_or(|t| self.now - t < HOUR) {
            return false;
        }
        self.idle = None;
        if !self.estimates.is_empty() {
            self.estimates
                .retain(|id, _| names.is_some_and(|s| !s.contains(*id)));
        }
        for &id in self.order.clone().iter() {
            if names.is_some_and(|s| !s.contains(id)) {
                continue;
            }
            let obs = self.obs(id);
            if obs.fallback != NONE || obs.idle_check.is_some() {
                let obs = self.obs_mut(id);
                obs.fallback = NONE;
                obs.idle_check = None
            }
            self.card_peers.shift_remove(&id);
        }
        true
    }
    pub fn skip_release(&self, id: Op) -> bool {
        self.game().is_filler(id)
            || self.free_excluded(id)
            || (self.rules.free_room
                && self.resting(id)
                && self.obs(id).fallback == room(self.pos(id))
                && !self.blacklisted(id)
                && !self.spec(id).workaholic
                && self.has_mood(id)
                && self.mood(id) >= self.spec(id).upper
                && !self.spec(id).limit)
    }
    pub fn project(&self, plans: &[&Arrangement], extra: &Transitions) -> Self {
        let mut trial = self.clone();
        trial.project_in_place(plans, extra);
        trial
    }
    /// A replay that owns its preview can advance it without forking the
    /// observation pages, bed timers and group bindings at each step.
    pub(super) fn project_in_place(&mut self, plans: &[&Arrangement], extra: &Transitions) {
        self.pending.clear();
        self.projected = true;
        for plan in plans {
            self.apply_projection(plan, extra)
        }
    }
    fn move_projected(&mut self, id: Op, s: Slot) {
        let old = self.pos(id);
        if old != s {
            self.changed.insert(id);
            self.assign_position(id, s);
            if index_changed(old, s) {
                self.versions[id] += 1;
                let obs = self.obs(id);
                if obs.recovery_slot != NONE || obs.recovery.is_some() || obs.manager.is_some() {
                    self.clear_recovery(id);
                }
            }
        }
        if s != NONE && self.obs(id).release_limit.is_some() {
            self.obs_mut(id).release_limit = None;
        }
    }
    fn apply_projection(&mut self, plan: &Arrangement, extra: &Transitions) {
        let mut shifts = shared::transitions(self, plan);
        shifts.extend(extra.iter().map(|(&k, &v)| (k, v)));
        // Clear all displaced occupants before any arrival. Moving between
        // two addressed slots must still advance both observation versions.
        for (s, target) in plan.cells() {
            if target == CURRENT {
                continue;
            }
            let first = self.at(s);
            if first != self.positions.last()[s] {
                for &id in self.order.clone().iter() {
                    if self.pos(id) == s && id != target {
                        self.move_projected(id, NONE);
                    }
                }
            } else if first != NONE && first != target {
                self.move_projected(first, NONE);
            }
        }
        for (s, id) in plan.cells() {
            if self.has(id) {
                self.move_projected(id, s)
            }
        }
        self.commit(&shifts);
        for id in self.temporary.ids() {
            if !self.resting(id) {
                self.temporary.remove(id);
            }
        }
        let mut dirty = self.beds.dirty();
        while dirty != 0 {
            let i = dirty.trailing_zeros() as usize;
            dirty &= dirty - 1;
            let b = self.beds[i];
            let id = self.at(b.position);
            let name = if id != NONE && self.recovery_bed(&b, id) {
                id
            } else {
                NONE
            };
            if name != b.name || (name == NONE && b.time.is_some()) {
                let bed = &mut self.beds[i];
                bed.time = None;
                bed.name = name;
            }
        }
        self.beds.settled();
    }
}
fn index_changed(a: Slot, b: Slot) -> bool {
    a == NONE || b == NONE || a % WIDTH != b % WIDTH
}
