//! Alpha dormitory beds combine physical occupancy, group capacity and
//! same-round reservations. Index masks refer to beds, slot masks to positions.
use super::{
    data::{Bed, Data, Transitions},
    shared,
};
use crate::{
    arrangement::{Arrangement, OpSet},
    model::{CURRENT, FREE, Group, NONE, Op, Room, Slot, TRAIN, WIDTH, dorm, room, slot},
    plan::Priority,
};
use smallvec::SmallVec;
use std::cmp::Ordering;
mod assignment;
mod candidates;
mod capacity;
mod fill;
mod isolation;
mod migration;
mod planning;
mod priority;
#[cfg(test)]
mod tests;
pub use assignment::{
    active_high, assign_group, available_free, average_mood, find_slot, standby_candidates,
};
pub(crate) use candidates::card_peers;
pub use candidates::{Candidates, candidates};
pub use capacity::{capacity_allows, slot_takable};
pub use fill::{fill_plan, plan_fill, prepare_fill, protect_dispatch, waiting_reservations};
pub use isolation::{isolate, isolation_cost, roommates};
pub use migration::{
    closes_beds, correct_group_dorms, rebalance, rebalance_closing, residents, restore_displaced,
};
pub use planning::{fill_empty, reservations, reservations_iter};
pub use priority::prioritize;

impl Data {
    /// autoFreeDormSlot
    pub fn auto_free(&self, s: Slot) -> bool {
        if !dorm(room(s)) {
            return false;
        }
        let owner = self.rules.primary[s];
        self.has(owner)
            && self.group(owner) != 0
            && self.spec(owner).dorm()
            && owner != self.plan.fia
            && self.binding_free(owner, &self.pending)
    }

    fn binding_free(&self, id: Op, changes: &Transitions) -> bool {
        if self.spec(id).multi() {
            let mut groups = shared::active_bindings(self, id, changes).peekable();
            if groups.peek().is_some() {
                return groups.all(|g| self.spec(id).candidates(g).contains(&FREE));
            }
        }
        self.replacements(id).contains(&FREE)
    }

    /// dynamicDormPosition. NONE represents an unspecified requester.
    pub fn dynamic_dorm(&self, s: Slot, id: Op) -> bool {
        let Some(&owner) = self.rules.primary.get(s) else {
            return false;
        };
        owner == FREE || self.auto_free(s) && (id == NONE || id != owner && id != CURRENT)
    }

    /// dormReplacementForSlot
    pub fn dorm_replacement(&self, id: Op, s: Slot) -> bool {
        if !dorm(room(s)) {
            return false;
        }
        let owner = self.rules.primary[s];
        self.has(owner)
            && self.group(owner) != 0
            && owner != self.plan.fia
            && !self.auto_free(s)
            && (self.replacements(owner).contains(&id)
                || self
                    .spec(owner)
                    .bindings
                    .iter()
                    .any(|b| b.candidates.contains(&id)))
    }

    /// isStandby
    pub fn is_standby(&self, id: Op) -> bool {
        if !self.has(id) || !self.spec(id).standby() || self.pos(id) != NONE {
            return false;
        }
        let cover = self.at(self.spec(id).home);
        if !self.has(cover)
            || !self.replacements(id).contains(&cover)
            || self.claims.excluded.contains(cover)
        {
            return false;
        }
        let group = self.group(id);
        let members: &[Op] = if group == 0 {
            &self.rules.owners
        } else {
            &self.rules.members[group]
        };
        members.iter().copied().any(|other| {
            let spec = self.spec(other);
            (group == 0 || self.group(other) == group)
                && spec.high()
                && !spec.standby()
                && !spec.dorm()
                && !spec.workaholic
                && self.resting(other)
                && self.bed_index(other).is_some()
        })
    }

    /// isWorkaholicGroup
    pub fn workaholic_group(&self, g: Group) -> bool {
        g > 0 && g < self.rules.members.len() && self.rules.zero_group(g)
    }

    /// effectiveFreeSlot. A closed binding can block an automatic bed even
    /// if its native owner has not yet returned.
    pub fn effective_free(&self, bed: &Bed, inactive: &[Group], active: &[Group]) -> bool {
        let s = bed.position;
        if s % WIDTH >= self.rules.sizes[room(s)] {
            return false;
        }
        let owner = self.rules.primary[s];
        if owner == FREE {
            return true;
        }
        if !bed.auto_free || !self.has(owner) {
            return false;
        }
        let spec = self.spec(owner);
        if !spec.multi() {
            let g = self.group(owner);
            // A single-column automatic bed always includes Free.
            return g != 0
                && !inactive.contains(&g)
                && (bed.name != NONE && bed.name != owner
                    || active.contains(&g)
                    || self
                        .pending
                        .get(&g)
                        .copied()
                        .unwrap_or_else(|| self.group_resting(g)));
        }
        let mut resting = false;
        let mut closing = false;
        for binding in spec.bindings.iter() {
            let g = binding.group;
            if inactive.contains(&g) {
                closing = true;
                continue;
            }
            if g != 0
                && (active.contains(&g)
                    || self
                        .pending
                        .get(&g)
                        .copied()
                        .unwrap_or_else(|| self.group_resting(g)))
            {
                if !binding.candidates.contains(&FREE) {
                    return false;
                }
                resting = true;
            }
        }
        resting
            || self.group(owner) != 0
                && self.replacements(owner).contains(&FREE)
                && !closing
                && bed.name != NONE
                && bed.name != owner
    }

    /// recoveryDorm. A group bed can be a fixed worker's recovery position
    /// without ever being available to the ordinary dormitory allocator.
    pub fn recovery_bed(&self, bed: &Bed, id: Op) -> bool {
        if self.game().is_filler(id) {
            return false;
        }
        let owner = self.rules.primary[bed.position];
        if bed.group {
            if !self.has(owner) || !self.has(id) || self.spec(id).dorm() {
                return false;
            }
            let mut groups: SmallVec<[Group; 4]> = if self.spec(owner).multi() {
                shared::active_bindings(self, owner, &self.pending).collect()
            } else {
                SmallVec::new()
            };
            if groups.is_empty() {
                groups.push(self.group(owner));
            }
            return !groups
                .iter()
                .all(|&g| self.spec(owner).candidates(g).contains(&FREE))
                && groups
                    .iter()
                    .any(|&g| shared::same_primary(self, owner, id, Some(g)));
        }
        owner == FREE
            || bed.auto_free
                && id != owner
                && (!self.has(owner)
                    || !self.spec(owner).multi()
                    || self.effective_free(bed, &[], &[]))
    }

    /// getDormByName
    pub fn bed_index(&self, id: Op) -> Option<usize> {
        if !self.has(id) {
            return None;
        }
        self.recovery_index(self.pos(id), id)
    }

    pub(super) fn recovery_index(&self, s: Slot, id: Op) -> Option<usize> {
        let mut indexes = *self.rules.bed_indexes.get(s)?;
        while indexes != 0 {
            let i = indexes.trailing_zeros() as usize;
            if self.recovery_bed(&self.beds[i], id) {
                return Some(i);
            }
            indexes &= indexes - 1;
        }
        None
    }

    /// replacementExhausted. A single ordinary cover keeps its exemption.
    pub fn replacement_exhausted(&self, id: Op, owner: Op) -> bool {
        if !self.has(id) || self.spec(id).workaholic {
            return false;
        }
        if self.has(owner) {
            if self.spec(owner).dorm() {
                return false;
            }
            let groups: SmallVec<[Group; 4]> = if self.spec(owner).multi() {
                shared::active_bindings(self, owner, &Transitions::new()).collect()
            } else {
                SmallVec::new()
            };
            let mut ordinary = shared::replacement_iter(self, owner, &groups)
                .filter(|&v| v != FREE && !self.game().is_runner(v));
            if ordinary.next() == Some(id) && ordinary.all(|v| v == id) {
                return false;
            }
        }
        self.has_mood(id) && self.mood(id) <= self.spec(id).lower
    }
}

/// alphaTradeDormEntryBlocked
pub fn trade_blocked(d: &Data, id: Op, card: Option<f64>) -> bool {
    if !d.game().is_runner(id) || d.has(id) && d.resting(id) {
        return false;
    }
    let upper = if d.has(id) { d.spec(id).upper } else { 24. };
    card.or_else(|| d.candidate_mood(id))
        .is_some_and(|m| m >= upper * 80. / 100.)
}

/// alphaFullDynamicCandidate
pub fn full_dynamic(d: &Data, id: Op) -> bool {
    d.has(id)
        && !d.spec(id).dorm()
        && !d.spec(id).excluded_free
        && d.candidate_mood(id).is_some_and(|m| m >= d.spec(id).upper)
}

fn full_at(d: &Data, id: Op, mood: Option<f64>) -> bool {
    mood.is_some_and(|m| {
        d.has(id) && !d.spec(id).dorm() && !d.spec(id).excluded_free && m >= d.spec(id).upper
    })
}

/// alphaRestingTier
pub fn tier(d: &Data, id: Op) -> u8 {
    tier_with(d, id, None, full_dynamic(d, id))
}

fn tier_with(d: &Data, id: Op, referenced: Option<&OpSet>, full: bool) -> u8 {
    // Unregistered candidates can still appear in explicit priority lists.
    let Some(spec) = d.rules.workers.get(id) else {
        return 6;
    };
    if d.blacklisted(id)
        || spec.workaholic
        || (d.game().is_runner(id) && trade_blocked(d, id, None))
    {
        return 7;
    }
    if full {
        return 6;
    }
    if spec.primary_priority != NONE {
        return 0;
    }
    if spec.standby_list {
        return 4;
    }
    if spec.low {
        return 2;
    }
    let replacement = if spec.preferred { 3 } else { 5 };
    if d.has(id) && (spec.home == slot(TRAIN, 0) || d.pos(id) == slot(TRAIN, 0)) {
        return replacement;
    }
    if d.has(id) && spec.high() {
        return match spec.priority {
            Priority::High => 1,
            Priority::Low => 2,
            Priority::Standby => 4,
        };
    }
    if d.has(id) && d.obs(id).from_train
        || referenced.map(|set| set.contains(id)).unwrap_or_else(|| {
            d.rules.fixed_replacements.contains(id)
                || d.rules.variable_replacements.contains(id)
                    && d.rules
                        .followers
                        .iter()
                        .copied()
                        .any(|owner| owner != d.plan.fia && d.replacements(owner).contains(&id))
        })
    {
        replacement
    } else {
        6
    }
}

/// alphaFullDormFiller
pub fn full_filler(d: &Data, id: Op) -> bool {
    confirmed_filler(d, id, full_dynamic(d, id))
}

fn confirmed_filler(d: &Data, id: Op, full: bool) -> bool {
    // A full dynamic resident has tier 6 unless blacklisted. A trade
    // runner already in a dorm is exempt from the entry restriction.
    if !full || !d.resting(id) || d.blacklisted(id) || d.spec(id).workaholic || !d.has_mood(id) {
        return false;
    }
    let obs = d.obs(id);
    d.predictive() && d.snapshot.is_some()
        || obs.stamp.is_some_and(|t| t <= d.now) && !obs.prediction && obs.mood >= d.spec(id).upper
}

/// alphaBedTakeoverAllowed
pub fn takeover(d: &Data, incoming: Op, resident: Op) -> bool {
    Resident::read(d, resident).admits(d, incoming)
}

/// All challengers for the same bed see the same resident until the next
/// observation or position change. An estimate alone cannot confirm a filler.
#[derive(Clone, Copy, Default)]
struct Resident {
    tier: u8,
    filler: bool,
}

impl Resident {
    fn read(d: &Data, id: Op) -> Self {
        let full = full_dynamic(d, id);
        Self {
            tier: tier_with(d, id, None, full),
            filler: confirmed_filler(d, id, full),
        }
    }

    fn admits(self, d: &Data, incoming: Op) -> bool {
        if self.tier <= 2 || self.tier == 7 {
            return false;
        }
        let mood = d.candidate_mood(incoming);
        if full_at(d, incoming, mood) {
            return false;
        }
        let a = tier_with(d, incoming, None, false);
        if a == 7 {
            return false;
        }
        let qualified = |fraction: f64| {
            d.has(incoming)
                && mood.is_some_and(|m| {
                    d.free_excluded(incoming)
                        || if fraction == 1. {
                            m < d.spec(incoming).upper
                        } else {
                            m <= d.spec(incoming).upper * fraction
                        }
                })
        };
        if self.filler {
            return qualified(1.);
        }
        a < self.tier && (a <= 3 || qualified(0.8))
    }
}

/// alphaRestingKey
pub fn resting_key(d: &Data, id: Op) -> (u8, usize, f64) {
    if !d.has(id) {
        return (tier(d, id), 0, 0.);
    }
    let mood = d.candidate_mood(id);
    key(
        d,
        id,
        tier_with(d, id, None, full_at(d, id, mood)),
        mood.unwrap_or(24.),
    )
}
fn key(d: &Data, id: Op, level: u8, mood: f64) -> (u8, usize, f64) {
    (
        level,
        if level == 0 {
            d.spec(id).primary_priority
        } else {
            0
        },
        mood - d.spec(id).upper,
    )
}
fn compare<A: PartialOrd>(a: A, b: A) -> Ordering {
    a.partial_cmp(&b).unwrap_or(Ordering::Equal)
}

fn effective(d: &Data, b: &Bed, active: &[Group]) -> bool {
    if d.effective_free(b, &[], &[]) {
        return true;
    }
    let owner = d.rules.primary[b.position];
    if !b.auto_free || !d.has(owner) {
        return false;
    }
    if !d.spec(owner).multi() {
        return active.contains(&d.group(owner));
    }
    let mut available = false;
    for b in d.spec(owner).bindings.iter() {
        if b.group != 0 && (active.contains(&b.group) || d.group_resting(b.group)) {
            if !b.candidates.contains(&FREE) {
                return false;
            }
            available = true;
        }
    }
    available
}

/// orderMowerAlphaDormIndices
pub fn order(d: &Data, active: &[Group]) -> Vec<usize> {
    let mut first = [NONE; crate::model::ROOMS];
    let mut usable = 0u128;
    let mut indices = Vec::with_capacity(d.beds.len());
    for (i, b) in d.beds.iter().enumerate().filter(|(_, b)| !b.group) {
        if effective(d, b, active) {
            let r = room(b.position);
            first[r] = first[r].min(b.position);
            usable |= 1 << i;
        }
        indices.push(i);
    }
    indices.sort_by_key(|&i| {
        let s = d.beds[i].position;
        let r = room(s);
        let low = usize::from(s != first[r]);
        let rank = if d.rules.dorm_order.is_empty() {
            r + low * 4
        } else {
            d.rules.dorm_rank[r][low]
        };
        (usable & (1 << i) == 0, rank, s % WIDTH)
    });
    indices
}
