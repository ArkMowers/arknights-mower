//! Translate a symbolic room edit into actual residents. A temporary
//! single-target recovery arrangement is observed before the final one.
use super::{
    Simulation,
    observe::{Read, refresh_order},
};
use crate::{
    arrangement::{Arrangement, OpSet, Row},
    model::*,
    scheduler::{
        data::Data,
        dorm,
        task::{T, Task},
    },
};
use serde_json::json;

/// An empty card pool waits for availability, not a confirmation reading.
pub(super) enum RoomError {
    EmptyFreePool(Slot),
    Confirmation(String),
}

impl RoomError {
    pub(super) fn message(&self) -> String {
        match self {
            Self::EmptyFreePool(s) => format!(
                "Mower Free selection needs an owned idle operator: {}",
                slot_name(*s)
            ),
            Self::Confirmation(reason) => reason.clone(),
        }
    }
}
impl From<&str> for RoomError {
    fn from(reason: &str) -> Self {
        Self::Confirmation(reason.to_owned())
    }
}

fn prepare(d: &Data, names: &mut [Op], r: Room, preserve: bool, task: &Task) {
    if task.kind == T::Fia {
        return;
    }
    let mut seen = OpSet::default();
    for (i, id) in names.iter_mut().enumerate() {
        let s = slot(r, i);
        let current = d.at(s);
        if let Some(&expected) = task.empty_slots.get(&s)
            && current != NONE
            && (current != expected || d.free_excluded(current) || d.spec(current).high())
            && (*id == NONE || current == *id)
        {
            *id = current;
            continue;
        }
        if task.simple_fill && current == *id {
            seen.insert(*id);
            continue;
        }
        if *id < CURRENT && !seen.insert(*id) {
            *id = FREE
        }
        if !dorm(r) || !d.has(*id) || !d.dynamic_dorm(s, *id) {
            continue;
        }
        if d.complete(*id) && !d.free_excluded(*id) || !preserve && dorm::tier(d, *id) == 7 {
            *id = FREE
        }
    }
    if dorm(r) && !preserve {
        let moving: OpSet = task
            .plan
            .cells()
            .filter_map(|(s, n)| (d.has(n) && d.pos(n) != s).then_some(n))
            .collect();
        for i in 0..names.len() {
            let s = slot(r, i);
            let current = d.at(s);
            if current != NONE
                && d.free_excluded(current)
                && d.dynamic_dorm(s, current)
                && !names.contains(&current)
                && !moving.contains(current)
            {
                names[i] = current;
            }
        }
    }
}
fn normalize_fillers(d: &Data, r: Room, names: &mut [Op]) {
    if !dorm(r) {
        return;
    }
    for (i, id) in names.iter_mut().enumerate() {
        if d.game().is_filler(*id) {
            *id = d.game().filler(slot(r, i))
        }
    }
}
impl Simulation {
    /// Only vacant Current positions survive resolution. A newly arrived
    /// occupant can now satisfy one, otherwise the remaining row needs
    /// enough eligible idle cards for the entire selection.
    pub(super) fn free_selection_ready(&self, task: &Task, r: Room) -> bool {
        let row = task.plan.row(r);
        let mut needed = 0;
        for (index, &name) in row.iter().enumerate() {
            if name == CURRENT {
                let occupant = self.data.at(slot(r, index));
                if occupant != NONE && !row.contains(&occupant) {
                    continue;
                }
            }
            needed += usize::from(matches!(name, CURRENT | FREE));
        }
        needed == 0 || self.free_candidates(r, row, task).len() >= needed
    }

    fn free_candidates(&self, r: Room, selected: &[Op], task: &Task) -> Vec<Op> {
        let d = &self.data;
        let mut forbidden: OpSet = task
            .released
            .iter()
            .copied()
            .chain(selected.iter().copied())
            .chain(task.plan.names())
            .collect();
        forbidden.insert(d.at(slot(TRAIN, 0)));
        let mut ordinary = false;
        let mut free: Vec<_> = d
            .order
            .iter()
            .copied()
            .filter(|&id| {
                if d.pos(id) != NONE || forbidden.contains(id) {
                    return false;
                }
                let op = d.spec(id);
                if op.workaholic
                    || d.blacklisted(id)
                    || op.high() && !d.is_standby(id)
                    || d.complete(id)
                {
                    return false;
                }
                if d.game().is_filler(id) {
                    if !dorm(r) {
                        return false;
                    }
                } else if !d.free_excluded(id)
                    && (d.claims.excluded.contains(id)
                        || d.candidate_mood(id).unwrap_or(d.obs(id).mood) >= op.upper)
                {
                    return false;
                }
                if !op.workshop && d.current_mood(id) <= 22. {
                    ordinary = true
                }
                true
            })
            .collect();
        free.retain(|&id| {
            !(ordinary && d.spec(id).workshop
                || dorm(r)
                    && d.game().is_runner(id)
                    && dorm::trade_blocked(
                        d,
                        id,
                        Some(d.candidate_mood(id).unwrap_or(self.physical.mood[id])),
                    ))
        });
        free.sort_by(|&x, &y| self.physical.mood[x].total_cmp(&self.physical.mood[y]));
        free
    }
    fn card(&mut self, task: &mut Task, r: Room, id: Op) {
        if !dorm(r) {
            return;
        }
        let d = &mut self.data;
        let peers = dorm::card_peers(d, id);
        d.obs_mut(id).fallback = r;
        if peers.is_empty() {
            d.card_peers.shift_remove(&id);
        } else {
            d.card_peers.insert(id, peers);
        }
        task.idle_names.entry(r).or_default().push(id)
    }
    fn choose(
        &mut self,
        r: Room,
        names: &mut [Op],
        t: &mut Task,
        record: bool,
    ) -> Result<(), RoomError> {
        if names.contains(&FREE) {
            let mut free = self.free_candidates(r, names, t);
            free.retain(|&n| !self.plan.game.is_filler(n));
            let mut free = free.into_iter();
            for (i, id) in names.iter_mut().enumerate() {
                if *id != FREE {
                    continue;
                }
                *id = if let Some(n) = free.next() {
                    n
                } else if dorm(r) {
                    self.plan.game.filler(slot(r, i))
                } else {
                    return Err(RoomError::EmptyFreePool(slot(r, i)));
                };
                if record {
                    self.card(t, r, *id)
                }
            }
        }
        if !record {
            normalize_fillers(&self.data, r, names)
        }
        Ok(())
    }
    fn order_recovery(&mut self, r: Room, names: &[Op], t: &mut Task) -> Result<bool, RoomError> {
        if !dorm(r) || t.kind == T::Fia {
            return Ok(false);
        }
        let pending = t.recovery_restore.contains(&r);
        let Some((mut kept, target)) = self.data.recovery_order(t, &self.queue, r, names) else {
            return Ok(pending);
        };
        if !pending {
            t.recovery_restore.push(r)
        }
        let mut expected = kept.clone();
        expected.resize(names.len(), NONE);
        if expected.as_slice() != self.data.row(r).as_slice() {
            prepare(&self.data, &mut kept, r, true, t);
            self.choose(r, &mut kept, t, false)?;
            expected.clone_from(&kept);
            expected.resize(names.len(), NONE);
            self.observe(
                r,
                Some(t),
                Read {
                    departing: Some(&expected),
                    ..Default::default()
                },
            );
            self.physical.confirm(&self.data, r, &mut kept);
            self.observe(
                r,
                Some(t),
                Read {
                    confirmed: Some(&expected),
                    ..Default::default()
                },
            );
            if expected.as_slice() != self.data.row(r).as_slice() {
                return Err(RoomError::Confirmation(format!(
                    "Mower dorm recovery ordering observation failed {}",
                    ROOM_IDS[r]
                )));
            }
        }
        self.data.mark_recovery(r, names, target, &kept);
        Ok(true)
    }
    fn refresh_beds(&mut self, r: Room, names: &[Op]) -> u8 {
        self.data.invalidate_dorm(r);
        self.data
            .beds
            .iter()
            .filter(|b| room(b.position) == r)
            .fold(0, |mask, b| {
                let i = b.position % WIDTH;
                if names
                    .get(i)
                    .is_some_and(|&n| n != NONE && self.data.recovery_bed(b, n))
                {
                    mask | 1 << i
                } else {
                    mask
                }
            })
    }
    fn prefer_workshop(&self, r: Room, row: &mut [Op], t: &Task) {
        let d = &self.data;
        if !dorm(r)
            || !row.iter().enumerate().any(|(i, &target)| {
                let id = d.at(slot(r, i));
                target == FREE && d.has(id) && d.spec(id).workshop
            })
        {
            return;
        }
        let mut ordinary: Vec<_> = self
            .free_candidates(r, row, t)
            .into_iter()
            .filter(|&id| !d.spec(id).workshop && d.current_mood(id) <= 22.)
            .collect();
        ordinary.sort_by(|&a, &b| d.current_mood(a).total_cmp(&d.current_mood(b)));
        let mut choices = ordinary.into_iter();
        for i in 0..row.len() {
            if row[i] != FREE {
                continue;
            }
            let id = d.at(slot(r, i));
            if d.has(id)
                && d.spec(id).workshop
                && !t.released.contains(&id)
                && d.current_mood(id) < d.spec(id).upper
                && !row.contains(&id)
            {
                row[i] = choices.next().unwrap_or(id);
            }
        }
    }
    fn resolve(&mut self, r: Room, t: &mut Task) -> (Row, Row, u8) {
        let mut row = Row::from_slice(t.plan.row(r));
        normalize_fillers(&self.data, r, &mut row);
        t.plan.insert(r, row.iter().copied());
        let mut current = self.data.row(r);
        if row.iter().enumerate().any(|(i, &n)| {
            n == CURRENT && current.get(i) == Some(&NONE)
                || n == NONE && t.empty_slots.contains_key(&slot(r, i))
        }) {
            self.observe(r, Some(t), Read::default());
            current = self.data.row(r);
        }
        let explicit: OpSet = row.iter().copied().collect();
        let mut seen = OpSet::default();
        let mut vacant = 0;
        for (i, id) in row.iter_mut().enumerate() {
            let s = slot(r, i);
            let actual = current.get(i).copied().unwrap_or(NONE);
            if *id == CURRENT {
                if actual == NONE {
                    vacant |= 1 << i;
                }
                *id = if actual == NONE || explicit.contains(actual) {
                    FREE
                } else {
                    actual
                }
            } else if *id == NONE
                && let Some(&old) = t.empty_slots.get(&s)
                && (actual != old || self.data.free_excluded(old) || self.data.spec(old).high())
            {
                *id = actual
            }
            if *id < CURRENT && !seen.insert(*id) {
                *id = FREE
            }
        }
        t.plan.insert(r, row.iter().copied());
        (row, current, vacant)
    }

    pub(super) fn arrange_room(
        &mut self,
        r: Room,
        t: &mut Task,
        get_time: bool,
        attempt: usize,
        restoration: &mut Arrangement,
    ) -> Result<(), RoomError> {
        self.sync_clock();
        if attempt > 0 {
            self.observe(r, Some(t), Read::default());
            let actual = self.data.row(r);
            if actual.len() == t.plan.row(r).len()
                && actual
                    .iter()
                    .zip(t.plan.row(r))
                    .all(|(&a, &n)| a == n || n == FREE)
            {
                return Ok(());
            }
        }
        let (mut row, current, vacant) = self.resolve(r, t);
        let fia = self.plan.fia;
        let charge = t.kind == T::Fia
            && !t.metadata.is_empty()
            && self.data.rules.fia_active
            && row.len() == 2
            && row[1] == fia;
        if charge {
            let target = row[0];
            if !self.data.has(target) {
                return Err("菲亚梅塔充能目标未登记".into());
            }
            let s = self.data.pos(target);
            if s != NONE {
                self.observe(
                    room(s),
                    Some(t),
                    Read {
                        indexes: 1 << (s % WIDTH),
                        ..Default::default()
                    },
                );
            } else {
                self.data
                    .estimates
                    .insert(target, (self.physical.mood[target], self.data.now));
            }
            if self.data.candidate_mood(target) == Some(24.) {
                return Ok(());
            }
        }
        if self.runtime.run_rooms.contains(&r) && t.kind != T::RunOrder && row != current {
            refresh_order(&mut self.queue, self.data.now, r);
        }
        let mut restore = Arrangement::default();
        if charge && attempt == 0 {
            restore.insert(r, current);
            let source = room(self.data.spec(row[0]).home);
            if source != NONE {
                restore.insert(source, self.data.row(source))
            }
        }
        let fia_arrangement = t.kind == T::Fia && self.data.rules.fia_active && row.contains(&fia);
        if dorm(r) {
            if !charge {
                prepare(&self.data, &mut row, r, false, t)
            }
            t.plan.insert(r, row.iter().copied());
        }
        let resume = t.recovery_restore.contains(&r);
        self.order_recovery(r, &row, t)?;
        if row == self.data.row(r) {
            if dorm(r) && !fia_arrangement && get_time {
                let indexes = self.refresh_beds(r, &row);
                self.observe(
                    r,
                    Some(t),
                    Read {
                        indexes,
                        ..Default::default()
                    },
                );
            }
            for (r, names) in restore.0 {
                restoration.insert(r, names)
            }
            return Ok(());
        }
        let measured = if !matches!(t.kind, T::RunOrder | T::Fia) && r != TRAIN {
            self.observe(
                r,
                Some(t),
                Read {
                    departing: Some(&row),
                    ..Default::default()
                },
            )
        } else {
            OpSet::default()
        };
        let mut indexes = 0;
        if fia_arrangement {
            for (i, &n) in row.iter().enumerate() {
                if n == fia || n < CURRENT && self.plan.game.id(n) == t.metadata {
                    indexes |= 1 << i
                }
            }
        }
        self.prefer_workshop(r, &mut row, t);
        if !charge {
            prepare(&self.data, &mut row, r, t.recovery_restore.contains(&r), t)
        }
        t.plan.insert(r, row.iter().copied());
        if let Err(error) = self.choose(r, &mut row, t, true) {
            // A charge restoration can refill a vacant Current slot before
            // the retry. Preserve explicit Free and occupied-slot moves.
            if !dorm(r) && vacant != 0 && matches!(error, RoomError::EmptyFreePool(_)) {
                for (i, id) in t.plan.entry(r, 0).iter_mut().enumerate() {
                    if *id == FREE && vacant & (1 << i) != 0 {
                        *id = CURRENT;
                    }
                }
            }
            return Err(error);
        }
        t.plan.insert(r, row.iter().copied());
        if !resume && dorm(r) {
            while self.order_recovery(r, &row, t)? {
                let mut prepared = row.clone();
                prepare(&self.data, &mut prepared, r, true, t);
                if prepared == row {
                    break;
                }
                let mut selected = prepared.clone();
                prepare(&self.data, &mut selected, r, true, t);
                self.choose(r, &mut selected, t, false)?;
                for (i, &n) in prepared.iter().enumerate() {
                    if n == FREE {
                        self.card(t, r, selected[i])
                    }
                }
                if row == selected {
                    return Err("宿舍排序无法确认已恢复的干员".into());
                }
                row = selected;
                t.plan.insert(r, row.iter().copied());
            }
        }
        if charge {
            let target = row[0];
            let old = self.physical.mood[target];
            self.data.estimates.insert(target, (old, self.data.now));
            if self.data.candidate_mood(target) == Some(24.) {
                return Ok(());
            }
            for (r, names) in restore.0 {
                restoration.insert(r, names)
            }
            self.physical.mood[target] = 24.;
            self.physical.mood[fia] = old;
            self.invalidate_energy_targets();
            self.physical.changed.insert(target);
            self.record.event(
                &self.physical,
                &self.plan,
                "fiammetta",
                &[fia, target],
                json!({"moraleBefore":[24,old],"moraleAfter":[old,24]}),
            );
            self.data.obs_mut(fia).stamp = None;
            self.data.obs_mut(target).stamp = None;
        }
        self.physical.confirm(&self.data, r, &mut row);
        t.plan.insert(r, row.iter().copied());
        if dorm(r) && !fia_arrangement {
            indexes = self.refresh_beds(r, &row)
        }
        self.observe(
            r,
            Some(t),
            Read {
                indexes,
                measured,
                ..Default::default()
            },
        );
        if charge
            && self
                .plan
                .game
                .resolve(&t.metadata)
                .is_some_and(|n| self.data.obs(n).mood == 24.)
        {
            t.fia_confirmed = true;
        }
        Ok(())
    }
}
