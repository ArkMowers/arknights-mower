//! The income simulator manages ideal orders outside the ordinary roster clock.
use super::{MINUTE, Simulation, T, Task};

const STALE: i64 = 15 * MINUTE;

fn preserved(t: &Task) -> bool {
    t.retains()
        || matches!(
            t.kind,
            T::Upgrade | T::Support | T::Refresh | T::SwitchProduct | T::Fia
        )
}

impl Simulation {
    pub fn prepare_run_entry(&mut self) {
        let now = self.data.now;
        if !self
            .queue
            .iter()
            .any(|t| t.failure.is_none() && (t.kind == T::Upgrade || !t.kind.run() && t.time < now))
        {
            self.queue.push(Task::new(T::Empty, now))
        }
        if self
            .queue
            .iter()
            .any(|t| !preserved(t) && !t.kind.run() && t.time < now - STALE)
        {
            self.queue.retain(|t| {
                preserved(t)
                    || t.time > now
                        && matches!(
                            t.kind,
                            T::RunOrder | T::Furniture | T::Depot | T::Clue | T::Workshop
                        )
            });
            self.queue.push(Task::new(T::Empty, now));
        }
    }

    /// Only a real queued deadline or a stale rebuild can advance a blocked run.
    pub fn next_run_recovery(&self) -> i64 {
        let now = self.data.now;
        let mut next = i64::MAX;
        for t in &self.queue {
            if t.failure.is_some() || t.kind.run() {
                continue;
            }
            if t.time > now {
                next = next.min(t.time);
            }
            if !preserved(t) {
                next = next.min(t.time.saturating_add(STALE + 1));
            }
        }
        next.max(now + 1)
    }
}
