//! Native order observations, drones and collection for the income simulator.
//! The adapter supplies stable facility pages and empty clue observations.
//! Each timed operation resumes on the host clock before reading production.
//! Adapted from the pinned Mower scheduling sources (MIT, Copyright 2021 Nano).

use super::{Simulation, observe::Read};
use crate::{
    model::*,
    scheduler::task::{self, T, Task},
};

const ROOM_RETURN: i64 = SECOND / 2;
const ORDER_LEAD: i64 = 3 * MINUTE;

#[cfg(test)]
mod tests;

impl Simulation {
    /// An unpromoted Jaye in an orundum room collects at completion. Keep
    /// retained work and the task currently observing that room intact.
    pub fn sync_collection(&mut self) {
        if self.plan.theoretical {
            return;
        }
        let r = room(self.data.pos(self.plan.jaye));
        let products = &self.production.products;
        let next = (self.plan.jaye_elite0
            && (OUTPUT..ROOMS).contains(&r)
            && products[r] == Product::Orundum)
            .then_some(r);
        if self.runtime.collection != next {
            self.queue.retain(|t| {
                t.kind != T::RunOrder
                    || Some(t.id) == self.runtime.active
                    || t.retains()
                    || t.collect_only == next.is_some_and(|n| t.metadata == ROOM_IDS[n])
            });
            if let Some(old) = self.runtime.collection
                && !self.data.rules.run_rooms.contains(&old)
            {
                self.runtime.run_rooms.retain(|&id| id != old);
            }
        }
        self.runtime
            .run_rooms
            .retain(|&id| Some(id) == next || products[id] != Product::Orundum);
        if let Some(id) = next
            && !self.runtime.run_rooms.contains(&id)
        {
            self.runtime.run_rooms.push(id);
        }
        self.runtime.collection = next;
    }

    /// Room entry and the stable interface check are instantaneous. The order
    /// countdown is read *before* the half-second return to the base.
    fn plan_order(&mut self, r: Room) -> Result<(), String> {
        let name = ROOM_IDS[r];
        if self.runtime.collection == Some(r)
            && self.queue.iter().any(|t| {
                t.metadata == name
                    && (t.kind == T::RunOrder || t.kind == T::Refresh && t.failure.is_some())
            })
            || task::find(&self.queue, |t| {
                t.kind == T::RunOrder && t.metadata.contains(name)
            })
            .is_some()
        {
            return Ok(());
        }
        if self.data.rules.sizes[r] == 0 {
            return Err(format!(
                "Native run-order room is absent from the plan: {name}"
            ));
        }
        self.runtime.detail_room = Some(r);
        let eval = self.eval();
        let seconds = self
            .production
            .remaining_seconds(r, self.physical.frame(&self.data.rules, &eval))?;
        let due = self.data.now + us(seconds / 3600.);
        let start = due - self.order_lead(r);
        self.delay(ROOM_RETURN)?;
        self.runtime.detail_room = None;
        let due = start + self.order_lead(r);
        if due > self.data.now {
            let mut t = Task::new(T::RunOrder, start).meta(name);
            t.order_due = Some(due);
            t.collect_only = self.runtime.collection == Some(r);
            self.queue.push(t);
        }
        Ok(())
    }

    fn order_lead(&self, r: Room) -> i64 {
        if self.runtime.collection == Some(r) {
            0
        } else {
            ORDER_LEAD
        }
    }

    pub fn plan_orders(&mut self) -> Result<(), String> {
        if self.plan.theoretical || self.runtime.run_rooms.is_empty() {
            return Ok(());
        }
        for r in DORM..OUTPUT {
            let n = self.data.rules.sizes[r];
            if n != 0 && (n != WIDTH || self.data.row(r).contains(&NONE)) {
                return Ok(());
            }
        }
        // Native planning snapshots its iteration order before the first I/O.
        for r in self.runtime.run_rooms.clone() {
            self.plan_order(r)?;
        }
        // The trade segment uses the scheduling default. The outer dispatcher
        // passes the plan's configured release interval separately.
        task::schedule_with_interval(&self.data, &mut self.queue, 10.);
        Ok(())
    }

    /// The original queue entry stays visible while the active task performs
    /// I/O. Dispatch resolves that entry by identity even after a queue sort.
    pub fn dispatch_order(&mut self, t: &mut Task) -> Result<(), String> {
        let r =
            room_id(&t.metadata).ok_or_else(|| format!("Unknown trade room: {}", t.metadata))?;
        if t.kind == T::Refresh {
            self.plan_order(r)?;
            self.runtime.flags.todo = true;
            self.runtime.flags.notification = true;
        } else if t.collect_only {
            self.observe(
                r,
                Some(t),
                Read {
                    indexes: u8::MAX,
                    ..Default::default()
                },
            );
            self.sync_collection();
            if self.runtime.collection == Some(r) {
                self.runtime.detail_room = Some(r);
                self.accept_orders(r)?;
                self.delay(ROOM_RETURN)?;
                self.runtime.detail_room = None;
            }
        } else if self.runtime.collection != Some(r) && !t.wake_only {
            let due = t
                .order_due
                .ok_or("Wake-only order has no observed completion deadline")?;
            t.wake_only = true;
            t.plan = Default::default();
            t.time = due.max(self.data.now + 1);
            if let Some(entry) = self.queue.iter_mut().find(|entry| entry.id == t.id) {
                entry.clone_from(t);
            }
            task::sort(&mut self.queue);
            return Ok(());
        }
        task::consume(&mut self.queue, t.id);
        Ok(())
    }

    /// The headless reader always observes a distinct buff. Seven half-second
    /// probes are possible before a ready order appears. Failed payment hides
    /// the receipt control for the rest of this visit.
    fn accept_orders(&mut self, r: Room) -> Result<bool, String> {
        for _ in 0..7 {
            if self.production.pending_trade_orders(Some(r)) > 0 {
                break;
            }
            self.delay(SECOND / 2)?;
        }
        while self.production.pending_trade_orders(Some(r)) > 0 {
            self.delay(SECOND / 2)?;
            let eval = self.eval();
            let accepted = self
                .production
                .accept_order(r, self.physical.frame(&self.data.rules, &eval))?;
            self.sync_resources();
            if !accepted {
                return Ok(false);
            }
        }
        Ok(true)
    }

    pub fn return_to_main(&mut self) -> Result<(), String> {
        if self.runtime.detail_room.is_some() {
            self.delay(SECOND)?;
            self.runtime.detail_room = None;
        }
        Ok(())
    }

    fn drone(&mut self, r: Room) -> Result<(), String> {
        let kind = self.plan.layout.kinds[r];
        if kind == Kind::Trading && !self.production.trade_drone_available(r) {
            return Ok(());
        }
        let repeat = self.runtime.run_rooms.contains(&r);
        let reserve = self.data.rules.drone_limit;
        self.runtime.detail_room = Some(r);
        self.delay(3 * SECOND)?;
        match kind {
            Kind::Manufacture => {
                if self.production.drone_count() < reserve {
                    // The early return leaves the detail page open.
                    return Ok(());
                }
                self.delay(SECOND)?; // open acceleration panel
                self.delay(SECOND)?; // select maximum
                let mut selected = self.production.manufacture_drone_maximum(r);
                for _ in 0..reserve {
                    self.delay(SECOND / 10)?;
                    selected = selected.saturating_sub(1);
                }
                self.delay(SECOND)?;
                let eval = self.eval();
                self.production.spend_manufacturing_drones(
                    r,
                    selected,
                    self.physical.frame(&self.data.rules, &eval),
                )?;
                self.sync_resources();
            }
            Kind::Trading => {
                while self.production.drone_count() > 0
                    && self.production.trade_required_drones(r) > 0
                {
                    self.delay(SECOND)?; // open acceleration panel
                    self.delay(SECOND)?; // select maximum
                    self.delay(SECOND)?; // confirm against the current order
                    let count = self
                        .production
                        .drone_count()
                        .min(self.production.trade_required_drones(r));
                    if count > 0 {
                        let eval = self.eval();
                        self.production.spend_trade_drones(
                            r,
                            count,
                            self.physical.frame(&self.data.rules, &eval),
                        )?;
                        self.sync_resources();
                    }
                    if !self.accept_orders(r)? || !repeat {
                        break;
                    }
                }
            }
            _ => return Err(format!("无人机目标不是制造站或贸易站：{}", ROOM_IDS[r])),
        }
        self.runtime.detail_room = None;
        Ok(())
    }

    fn no_pending(&self, minutes: i64) -> bool {
        task::find(&self.queue, |t| t.time < self.data.now + minutes * MINUTE).is_none()
    }

    pub fn todo(&mut self) -> Result<(), String> {
        if self.plan.theoretical {
            self.runtime.flags.todo = true;
            self.runtime.flags.notification = true;
            return Ok(());
        }
        self.return_to_main()?;
        if self.runtime.flags.todo {
            return Ok(());
        }
        // The income adapter disables clue exchange. It allows a configured
        // trade facility to receive drones even if it also has ideal runners.
        let r = self.data.rules.drone_room;
        if r != NONE
            && self
                .runtime
                .drone_time
                .is_none_or(|last| last < self.data.now - us(self.plan.advanced.drone_interval))
            && self.no_pending(2)
        {
            self.drone(r)?;
            self.runtime.drone_time = Some(self.data.now);
        }
        // The configured reload list is empty. Its timestamp is still set at
        // the end of the procedure, using the clock after drone operations.
        if self.no_pending(2)
            && self
                .runtime
                .reload_time
                .is_none_or(|last| last < self.data.now - 3 * HOUR)
        {
            self.runtime.reload_time = Some(self.data.now);
        }
        self.runtime.flags.todo = true;
        Ok(())
    }

    fn notification_visible(&self) -> bool {
        self.production.pending_trade_orders(None) > 0
            || self.production.pending_manufacturing_items() > 0
            || self.production.pending_recycle_items() > 0
    }

    pub fn notifications(&mut self) -> Result<(), String> {
        if self.runtime.flags.notification || self.plan.theoretical {
            return Ok(());
        }
        self.return_to_main()?;
        if self.no_pending(1) {
            if !self.notification_visible() {
                self.delay(SECOND)?;
            }
            if self.notification_visible() {
                self.delay(SECOND)?;
                self.runtime.flags.notification = true;
                self.collect_list()?;
            }
        }
        self.runtime.flags.notification = true;
        Ok(())
    }

    fn collect_list(&mut self) -> Result<(), String> {
        let recycle =
            self.plan.layout.kinds[RECYCLE] == Kind::Recycle || self.data.rules.sizes[RECYCLE] > 0;
        let cutoff = self.data.now - 15 * MINUTE;
        if self
            .runtime
            .last_todo
            .is_none_or(|last| last < cutoff || recycle && last == cutoff)
        {
            // Each button is detected once in this order. A material shortage
            // at the bill tap can only be resolved on a later visit.
            if self.production.pending_trade_orders(None) > 0 {
                self.delay(SECOND)?;
                let eval = self.eval();
                self.production
                    .collect_trade_orders(self.physical.frame(&self.data.rules, &eval))?;
                self.sync_resources();
            }
            if self.production.pending_manufacturing_items() > 0 {
                self.delay(SECOND)?;
                let eval = self.eval();
                self.production
                    .collect_manufacturing_items(self.physical.frame(&self.data.rules, &eval))?;
                self.sync_resources();
            }
            if recycle && self.production.pending_recycle_items() > 0 {
                self.delay(SECOND)?;
                let eval = self.eval();
                self.production
                    .collect_recycle_items(self.physical.frame(&self.data.rules, &eval))?;
                self.sync_resources();
            }
            self.runtime.last_todo = Some(self.data.now);
        }
        // No trust badge in the headless input. A second visit after a tap
        // sees the fresh cooldown, so closing always takes exactly one tap.
        self.delay(SECOND)?;
        self.runtime.flags.todo = true;
        Ok(())
    }
}
