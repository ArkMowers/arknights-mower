//! A valid preview must keep the source departures. Temporary dorm moves do
//! not by themselves complete a canceled work shift.
use super::*;

#[derive(Default)]
pub(super) struct Required {
    pub names: IndexSet<Op>,
    pub ordinary: IndexSet<Op>,
    pub groups: IndexSet<(Group, Op)>,
    explicit: IndexSet<(Slot, Op)>,
}

fn key(d: &Data, n: Op) -> (Group, Op) {
    let g = d.group(n);
    (g, if g == 0 { n } else { NONE })
}

impl Required {
    pub fn collect(&mut self, d: &Data, t: &Task) {
        self.remember(&t.plan, t.explicit);
        self.names.extend(intent::required(d, t));
        if t.coordination {
            self.ordinary.extend(retained::remaining(d, t));
        } else if matches!(t.kind, T::Off | T::Exhaust) {
            for (s, n) in t.plan.cells() {
                if dorm(room(s)) && d.has(n) && !d.resting(n) {
                    self.groups.insert(key(d, n));
                }
            }
        }
    }
    pub fn contains(&self, d: &Data, n: Op) -> bool {
        self.groups.contains(&key(d, n))
    }
    pub fn remember(&mut self, plan: &Arrangement, explicit: u128) {
        if explicit == 0 {
            return;
        }
        self.explicit.extend(
            plan.cells()
                .filter(|&(s, n)| !dorm(room(s)) && n < CURRENT && explicit & (1 << s) != 0),
        );
    }
    /// Rebuild the work destinations from the final active entries. A move
    /// requested only during a transient backup selection has no authority.
    fn destinations(&self, d: &Data) -> Arrangement {
        let mut result = Arrangement::default();
        let declared = d
            .plan
            .layers
            .iter()
            .fold(0, |mask, l| mask | l.task.addressed());
        for &(s, n) in &self.explicit {
            if declared & (1 << s) == 0 {
                result.set(s, n, d.rules.sizes[room(s)]);
            }
        }
        for (i, l) in d.plan.layers.iter().enumerate() {
            if d.selection.plans & (1 << i) != 0 {
                rules::merge(&mut result, &l.task, d);
            }
        }
        result
    }
    pub fn verify(&self, d: &Data, sim: &Data) -> Result<(), Preview> {
        if self.ordinary.is_empty() && self.names.is_empty() {
            return Ok(());
        }
        let explicit = self.destinations(sim);
        let exhausted = ordinary::exhaust_groups(sim);
        let ordinary: Vec<_> = self
            .ordinary
            .iter()
            .copied()
            .filter(|&id| {
                d.working(id)
                    && sim.has(id)
                    && !sim.spec(id).exhaust
                    && !exhausted.contains(&sim.group(id))
            })
            .collect();
        const REASON: &str = "原下班目标未完成，保留原任务并等待岗位释放";
        if unfinished(sim, &ordinary, &explicit) {
            return Err(Preview::Resource(
                REASON.into(),
                d.plan.conditions.observation_names.clone(),
            ));
        }
        if unfinished(
            sim,
            &self.names.iter().copied().collect::<Vec<_>>(),
            &explicit,
        ) {
            return Err(Preview::Blocked(REASON.into()));
        }
        Ok(())
    }
}

fn unfinished(d: &Data, names: &[Op], explicit: &Arrangement) -> bool {
    if names.is_empty() {
        return false;
    }
    let standby = beds::standby_candidates(d, names);
    names.iter().copied().any(|id| {
        if !d.has(id) || d.spec(id).workaholic || d.claims.busy.contains(id) || d.resting(id) {
            return false;
        }
        let s = d.pos(id);
        if s == NONE {
            return !standby.contains(id)
                && !d.candidate_mood(id).is_some_and(|m| m >= d.spec(id).upper);
        }
        if explicit.get(s) == id {
            return false;
        }
        let owner = d.rules.primary[s];
        !d.has(owner) || !shared::same_primary(d, owner, id, None)
    })
}

pub(super) fn cancelled(
    d: &Data,
    sim: &Data,
    t: &Task,
    intent: &Arrangement,
    coalesced: &[&Task],
    plan: &Arrangement,
) -> bool {
    if !matches!(t.kind, T::Off | T::Exhaust)
        || d.selection.plans != sim.selection.plans
        || coalesced.iter().any(|q| q.kind != T::Fill)
        || plan.contains(FREE)
        || plan.contains(NONE)
    {
        return false;
    }
    let projected = d.project(&[intent], &Transitions::new());
    let mut moved = false;
    let mut departure = false;
    for &n in d
        .order
        .iter()
        .chain(sim.order.iter().filter(|&&n| !d.has(n)))
    {
        if d.has(n)
            && d.spec(n).high()
            && !d.spec(n).dorm()
            && d.working(n)
            && projected.has(n)
            && !projected.working(n)
        {
            if !sim.has(n) || sim.pos(n) != d.pos(n) {
                return false;
            }
            departure = true;
        }
        if d.pos(n) == sim.pos(n) {
            continue;
        }
        moved = true;
        if !d.has(n)
            || !sim.has(n)
            || d.spec(n).high()
            || sim.spec(n).high()
            || !d.resting(n)
            || !sim.resting(n)
            || !sim.temporary.contains(n)
        {
            return false;
        }
    }
    departure && moved
}
